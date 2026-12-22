"""HTTP layer: one page, one snapshot endpoint, one event stream."""

from __future__ import annotations

import asyncio
import json
import math
import os
import re
import secrets
import shutil
import time
from urllib.parse import parse_qsl, quote, urlencode, urlparse

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import (
    FileResponse,
    JSONResponse,
    PlainTextResponse,
    RedirectResponse,
    Response,
    StreamingResponse,
)
from starlette.middleware.gzip import GZipMiddleware
from fastapi.staticfiles import StaticFiles
from typing import Any

from pydantic import BaseModel

from . import config, media, profiles, settings, updater
from .aria2 import Aria2, summary
from .qbittorrent import QB_PREFIX, QbError, Qbittorrent

IDLE_SECONDS = config.IDLE_SECONDS

app = FastAPI(title="Shelf", docs_url=None, redoc_url=None)
class SelectiveGZip(GZipMiddleware):
    """Compress JSON payloads and the UI's text files; media bytes stay untouched."""

    async def __call__(self, scope, receive, send):
        path = scope.get("path", "") if scope.get("type") == "http" else ""
        if not (path.startswith(("/api/library", "/api/show/", "/api/media/", "/api/state"))
                or path.endswith((".js", ".css", ".html", ".svg", ".webmanifest"))
                or path in ("/", "/theater", "/downloads", "/settings")):
            await self.app(scope, receive, send)
            return
        await super().__call__(scope, receive, send)


app.add_middleware(SelectiveGZip, minimum_size=800)
aria2 = Aria2()
qb = Qbittorrent()

state = {"last_seen": time.time(), "streams": 0, "auto_task": None}


class AddBody(BaseModel):
    url: str
    engine: str = "aria2"


class ActionBody(BaseModel):
    gid: str
    action: str


class SettingsBody(BaseModel):
    downloadDir: str | None = None
    maxConcurrent: int | None = None
    maxDownloadLimit: str | None = None
    player: str | None = None
    serverUrl: str | None = None
    autoUpdate: Any | None = None


class ProfileBody(BaseModel):
    name: str = ""
    avatar: str | None = None


class ProgressBody(BaseModel):
    position: float = 0.0
    duration: float = 0.0


class PlayerBody(BaseModel):
    id: str
    audio: int = 0
    start: float = 0.0


CSP = (
    "default-src 'self'; img-src 'self' data: blob:; media-src 'self' blob:; "
    "style-src 'self' 'unsafe-inline'; script-src 'self'; worker-src 'self' blob:; "
    "connect-src 'self'; frame-ancestors 'none'; base-uri 'self'; form-action 'self'; object-src 'none'"
)


@app.middleware("http")
async def security(request: Request, call_next):
    """Headers, CSRF origin guard, and no media sniffing."""
    if request.method in ("POST", "PUT", "PATCH", "DELETE"):
        origin = request.headers.get("origin")
        if origin and urlparse(origin).netloc != request.headers.get("host", ""):
            return JSONResponse({"detail": "Cross-origin request blocked"}, status_code=403)
    response = await call_next(request)
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("Referrer-Policy", "no-referrer")
    response.headers.setdefault("X-Frame-Options", "DENY")
    response.headers.setdefault("Permissions-Policy", "camera=(), geolocation=()")
    response.headers.setdefault("Content-Security-Policy", CSP)
    if (
        request.url.scheme == "https"
        or request.headers.get("x-forwarded-proto", "").startswith("https")
    ):
        response.headers.setdefault("Strict-Transport-Security", "max-age=31536000; includeSubDomains")
    return response


@app.middleware("http")
async def track_and_cache(request, call_next):
    """Cache the shell, and note activity so the idle watchdog knows."""
    state["last_seen"] = time.time()
    response = await call_next(request)
    path = request.url.path
    if path.startswith(("/api/art", "/api/thumb", "/api/avatar")):
        pass
    elif path.startswith("/api/stream/"):
        response.headers.setdefault("Cache-Control", "private, max-age=3600")
    elif path.startswith("/api/") or path.startswith("/hls/"):
        response.headers["Cache-Control"] = "no-store"
    elif path in ("/", "/index.html", "/theater", "/downloads", "/settings"):
        response.headers["Cache-Control"] = "no-cache"
    else:
        response.headers["Cache-Control"] = "public, max-age=604800"
    return response


@app.middleware("http")
async def require_token(request: Request, call_next):
    """Gate every request behind SHELF_TOKEN when one is configured."""
    token = config.TOKEN
    if not token:
        return await call_next(request)
    query = request.query_params.get("token")
    supplied = query or request.headers.get("x-shelf-token") or request.cookies.get("shelf_token")
    if supplied and secrets.compare_digest(supplied, token):
        if query:
            # players like VLC cannot follow the cookie redirect on a media URL
            if request.url.path.startswith(("/api/stream/", "/api/playlist/")):
                return await call_next(request)
            response = RedirectResponse(_strip_token(request), status_code=307)
            secure = (
                request.url.scheme == "https"
                or request.headers.get("x-forwarded-proto", "").startswith("https")
            )
            response.set_cookie(
                "shelf_token",
                token,
                max_age=31536000,
                httponly=True,
                secure=secure,
                samesite="lax",
                path="/",
            )
            return response
        return await call_next(request)
    if request.url.path.startswith("/api/"):
        return JSONResponse({"detail": "Missing or invalid token"}, status_code=401)
    return PlainTextResponse("Unauthorized", status_code=401)


def _strip_token(request: Request) -> str:
    """The same URL with the token query parameter removed."""
    pairs = [(k, v) for k, v in parse_qsl(request.url.query, keep_blank_values=True) if k != "token"]
    query = urlencode(pairs)
    return request.url.path + (f"?{query}" if query else "")


ADD_LIMIT = 10
ADD_WINDOW = 60.0
_add_hits: dict[str, list[float]] = {}


def _add_wait(ip: str) -> float:
    """Seconds before this client may add again; 0 when allowed."""
    now = time.monotonic()
    hits = [t for t in _add_hits.get(ip, []) if now - t < ADD_WINDOW]
    if hits:
        _add_hits[ip] = hits
    else:
        _add_hits.pop(ip, None)
    if len(hits) < ADD_LIMIT:
        return 0.0
    return ADD_WINDOW - (now - hits[0])


def _record_add(ip: str) -> None:
    _add_hits.setdefault(ip, []).append(time.monotonic())


def disk() -> dict:
    """Free and total space on the configured download volume."""
    path = settings.current()["downloadDir"]
    try:
        usage = shutil.disk_usage(path)
    except OSError:
        return {"free": 0, "total": 0, "path": path}
    return {"free": usage.free, "total": usage.total, "path": path}


def _torrent_link(link: str) -> bool:
    """True for a magnet or a URL whose path ends in .torrent."""
    return link.lower().startswith("magnet:") or urlparse(link).path.lower().endswith(".torrent")


def _safe_link(link: str) -> bool:
    """Only remote schemes: no file://, ftp:// or local paths into aria2."""
    if not link or len(link) > 8192 or any(ord(ch) < 32 for ch in link):
        return False
    if link.lower().startswith("magnet:?"):
        return True
    parsed = urlparse(link)
    return parsed.scheme.lower() in ("http", "https") and bool(parsed.netloc)


async def watchdog() -> None:
    """Exit when nobody is looking. systemd wakes us on the next request."""
    while True:
        await asyncio.sleep(30)
        if IDLE_SECONDS <= 0:
            continue
        idle = time.time() - state["last_seen"]
        if state["streams"] == 0 and media.active_streams() == 0 and idle > IDLE_SECONDS:
            print("shelf: idle, going to sleep", flush=True)
            raise SystemExit(0)


@app.on_event("startup")
async def start_watchdog() -> None:
    asyncio.create_task(watchdog())
    state["auto_task"] = asyncio.create_task(updater.auto_update_loop())
    await media.startup()


@app.on_event("shutdown")
async def stop_theater() -> None:
    task = state.get("auto_task")
    if task is not None:
        task.cancel()
    await media.shutdown()


async def snapshot() -> dict:
    """One queue from both daemons; aria2 always renders, even when qB is down."""
    body = await aria2.collect()
    items = list(body.get("items") or [])
    if qb.enabled:
        bridge = await qb.collect()
        items.extend(bridge["items"])
        body["speed"] = int(body.get("speed") or 0) + bridge["speed"]
        body["qbt"] = {"ok": not bridge["error"], "error": bridge["error"]}
    body["items"] = items
    body["summary"] = summary(items)
    body["disk"] = disk()
    return body


@app.get("/api/state")
async def get_state() -> dict:
    return await snapshot()


@app.get("/api/events")
async def events() -> StreamingResponse:
    async def stream():
        state["streams"] += 1
        try:
            while True:
                state["last_seen"] = time.time()
                yield f"data: {json.dumps(await snapshot())}\n\n"
                await asyncio.sleep(1)
        finally:
            state["streams"] -= 1

    return StreamingResponse(
        stream(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@app.post("/api/add")
async def add(body: AddBody, request: Request) -> dict:
    raw = body.url.strip()
    if not raw:
        raise HTTPException(400, "Empty link")
    if body.engine not in ("aria2", "qbittorrent"):
        raise HTTPException(400, "Unknown engine")
    ip = request.client.host if request.client else ""
    wait = _add_wait(ip)
    if wait > 0:
        raise HTTPException(
            429,
            "Too many links, try again later",
            headers={"Retry-After": str(max(1, math.ceil(wait)))},
        )
    # a pasted list is fine: every link starts its own transfer
    links = [x for x in re.split(r"\s+", raw) if x]
    if len(links) > 50:
        raise HTTPException(400, "Too many links at once")
    if not all(_safe_link(link) for link in links):
        raise HTTPException(400, "Only magnet, http and https links are accepted")
    if body.engine == "qbittorrent":
        if not qb.enabled:
            raise HTTPException(400, "qBittorrent is not configured")
        if not all(_torrent_link(link) for link in links):
            raise HTTPException(400, "qBittorrent only accepts magnets and torrent files")
        try:
            await qb.add(links)
        except QbError as exc:
            raise HTTPException(400, str(exc)) from exc
        _record_add(ip)
        return {"added": links}

    added: list[str] = []
    for link in links:
        result = await aria2.call("aria2.addUri", [[link], {"pause": "false"}])
        if isinstance(result, str):
            added.append(result)
        else:
            raise HTTPException(400, (result or {}).get("message", "aria2 rejected the link"))
    _record_add(ip)
    return {"added": added}


async def qb_action(torrent_hash: str, action: str) -> dict:
    if not qb.enabled:
        raise HTTPException(400, "qBittorrent Is Not Configured")
    if action == "retry":
        try:
            await qb.recheck(torrent_hash)
            await qb.resume(torrent_hash)
        except QbError as exc:
            raise HTTPException(400, str(exc)) from exc
        return {"ok": True}
    handler = {
        "pause": qb.pause,
        "resume": qb.resume,
        "cancel": qb.delete,  # stop the transfer and remove its files
        "delete": qb.delete,
        "remove": qb.remove,  # clear the entry, keep the files
    }.get(action)
    if not handler:
        raise HTTPException(400, "Unknown action")
    try:
        await handler(torrent_hash)
    except QbError as exc:
        raise HTTPException(400, str(exc)) from exc
    return {"ok": True}


@app.post("/api/action")
async def action(body: ActionBody) -> dict:
    if body.gid.startswith(QB_PREFIX):
        return await qb_action(body.gid[len(QB_PREFIX):], body.action)

    if body.action == "retry":
        status = await aria2.call("aria2.tellStatus", [body.gid, ["files", "status"]])
        uri = ""
        if isinstance(status, dict):
            for item in status.get("files") or []:
                uri = next((u.get("uri", "") for u in item.get("uris") or [] if u.get("uri")), "")
                if uri:
                    break
        if not uri:
            raise HTTPException(400, "No link to retry")
        result = await aria2.call("aria2.addUri", [[uri], {"pause": "false"}])
        if not isinstance(result, str):
            raise HTTPException(400, (result or {}).get("message", "aria2 rejected the link"))
        await aria2.call("aria2.removeDownloadResult", [body.gid])
        return {"ok": True, "gid": result}

    if body.action in ("cancel", "delete"):
        await aria2.purge(body.gid)
        return {"ok": True}

    if body.action == "remove":
        _, current = await aria2.files_for(body.gid)
        if current in ("error", "removed"):
            await aria2.purge(body.gid)
            return {"ok": True}
        result = await aria2.call("aria2.removeDownloadResult", [body.gid])
        if isinstance(result, dict) and result.get("message"):
            raise HTTPException(400, result["message"])
        return {"ok": True}

    method = {"pause": "aria2.pause", "resume": "aria2.unpause"}.get(body.action)
    if not method:
        raise HTTPException(400, "Unknown action")
    result = await aria2.call(method, [body.gid])
    if isinstance(result, dict) and result.get("message"):
        raise HTTPException(400, result["message"])
    return {"ok": True}


@app.get("/api/settings")
async def get_settings() -> dict:
    return settings.current()


@app.put("/api/settings")
async def put_settings(body: SettingsBody):
    payload = body.model_dump(exclude_none=True)
    aria_fields = {
        key: payload[key]
        for key in ("downloadDir", "maxConcurrent", "maxDownloadLimit")
        if key in payload
    }
    app_fields = {
        key: payload[key]
        for key in ("player", "serverUrl", "autoUpdate")
        if key in payload
    }
    if not aria_fields and not app_fields:
        return JSONResponse(status_code=400, content={"detail": "Nothing to change", "field": None})
    try:
        app_updates = settings.validate_app(app_fields) if app_fields else None
        aria_updates = settings.validate(aria_fields) if aria_fields else None
    except settings.SettingsError as exc:
        keys = list(aria_fields) + list(app_fields)
        return JSONResponse(status_code=400, content={"detail": str(exc), "field": keys[0] if keys else None})
    if app_updates is not None:
        settings.save_app(app_updates)
    if aria_updates is not None:
        try:
            await settings.apply(aria2, aria_updates)
            settings.write(aria_updates)
        except settings.SettingsError as exc:
            return JSONResponse(status_code=400, content={"detail": str(exc), "field": next(iter(aria_fields), None)})
    return settings.current()


@app.get("/settings", include_in_schema=False)
async def settings_page() -> FileResponse:
    return FileResponse(config.STATIC_DIR / "settings.html")


@app.get("/", include_in_schema=False)
async def landing_page() -> FileResponse:
    return FileResponse(config.STATIC_DIR / "theater.html")


@app.get("/theater", include_in_schema=False)
async def theater_page() -> FileResponse:
    return FileResponse(config.STATIC_DIR / "theater.html")


@app.get("/downloads", include_in_schema=False)
async def downloads_page() -> FileResponse:
    return FileResponse(config.STATIC_DIR / "index.html")


@app.post("/api/all/{verb}")
async def pause_or_resume_everything(verb: str) -> dict:
    method = {"pause": "aria2.pauseAll", "resume": "aria2.unpauseAll"}.get(verb)
    if not method:
        raise HTTPException(400, "Unknown action")
    await aria2.call(method)
    if not qb.enabled:
        return {"ok": True}
    try:
        await (qb.pause_all() if verb == "pause" else qb.resume_all())
    except QbError as exc:
        return {"ok": True, "qbt": {"ok": False, "error": str(exc)}}
    return {"ok": True}


@app.get("/api/health")
async def health() -> dict:
    return {"ok": True, "name": "Shelf", "version": config.VERSION}


@app.get("/api/library")
async def get_library() -> dict:
    return await media.library()


@app.delete("/api/library/{item_id}")
async def delete_library_item(item_id: str) -> dict:
    return await media.delete_item(item_id)


@app.get("/api/show/{show_id}")
async def get_show(show_id: str) -> dict:
    return await media.show_detail(show_id)


@app.get("/api/media/{file_id}")
async def get_media(file_id: str) -> dict:
    data = await media.detail(file_id)
    if config.TOKEN:
        # external players need the token inside the URL because they carry no cookie
        data["directUrl"] = data["directUrl"] + "?token=" + quote(config.TOKEN, safe="")
    return data


@app.api_route("/api/stream/{file_id}", methods=["GET", "HEAD"])
async def stream_media(file_id: str, request: Request):
    return await media.stream_response(file_id, request)


@app.get("/api/subtitles/{file_id}/{track}.vtt")
async def get_subtitles(file_id: str, track: int):
    return await media.subtitle_vtt(file_id, track)


@app.get("/api/poster/{file_id}.svg", include_in_schema=False)
async def get_poster(file_id: str):
    return await media.poster_svg(file_id)


@app.get("/api/backdrop/{file_id}.svg", include_in_schema=False)
async def get_backdrop(file_id: str):
    return await media.backdrop_svg(file_id)


@app.get("/api/art", include_in_schema=False)
async def get_art(u: str):
    return await media.art_proxy(u)


@app.get("/api/thumb/{file_id}.jpg", include_in_schema=False)
async def get_thumb(file_id: str):
    return await media.thumb_jpeg(file_id)


@app.get("/api/playlist/{file_id}.m3u", include_in_schema=False)
async def get_playlist(file_id: str, request: Request):
    path = media.resolve(file_id)
    if path is None:
        raise HTTPException(404, "No such file")
    configured = (settings.current().get("serverUrl") or "").strip().rstrip("/")
    base = configured or str(request.base_url).rstrip("/")
    url = f"{base}/api/stream/{file_id}"
    if config.TOKEN:
        url += f"?token={quote(config.TOKEN, safe='')}"
    title = re.sub(r"[\x00-\x1f\x7f]+", " ", media.describe(path)["title"]).strip()[:120] or "Shelf"
    body = f"#EXTM3U\n#EXTINF:-1,{title}\n{url}\n"
    return Response(
        body,
        media_type="audio/x-mpegurl",
        headers={
            "Cache-Control": "no-store",
            "Content-Disposition": f'inline; filename="shelf-{file_id}.m3u"',
        },
    )


# ---------------------------------------------------------------- profiles


@app.get("/api/profiles")
async def get_profiles() -> dict:
    return {
        "profiles": profiles.list_profiles(),
        "avatars": list(profiles.AVATARS),
        "max": profiles.MAX_PROFILES,
    }


@app.post("/api/profiles")
async def create_profile(body: ProfileBody):
    try:
        profile = profiles.create(body.name, body.avatar)
    except profiles.ProfileError as exc:
        return JSONResponse(status_code=400, content={"detail": str(exc)})
    return {"profile": profile, "profiles": profiles.list_profiles()}


@app.patch("/api/profiles/{profile_id}")
async def patch_profile(profile_id: str, body: ProfileBody):
    try:
        profile = profiles.update(
            profile_id,
            name=body.name if body.name else None,
            avatar=body.avatar,
        )
    except profiles.ProfileError as exc:
        return JSONResponse(status_code=400, content={"detail": str(exc)})
    return {"profile": profile, "profiles": profiles.list_profiles()}


@app.delete("/api/profiles/{profile_id}")
async def remove_profile(profile_id: str):
    try:
        profiles.delete(profile_id)
    except profiles.ProfileError as exc:
        return JSONResponse(status_code=404, content={"detail": str(exc)})
    return {"ok": True, "profiles": profiles.list_profiles()}


@app.get("/api/profiles/{profile_id}/state")
async def profile_state(profile_id: str):
    try:
        return profiles.state(profile_id)
    except profiles.ProfileError as exc:
        return JSONResponse(status_code=404, content={"detail": str(exc)})


@app.put("/api/profiles/{profile_id}/progress/{item_id}")
async def put_progress(profile_id: str, item_id: str, body: ProgressBody):
    try:
        return profiles.set_progress(profile_id, item_id, body.position, body.duration)
    except profiles.ProfileError as exc:
        return JSONResponse(status_code=400, content={"detail": str(exc)})


@app.delete("/api/profiles/{profile_id}/progress/{item_id}")
async def delete_progress(profile_id: str, item_id: str):
    try:
        return profiles.clear_progress(profile_id, item_id)
    except profiles.ProfileError as exc:
        return JSONResponse(status_code=400, content={"detail": str(exc)})


@app.put("/api/profiles/{profile_id}/watched/{item_id}")
async def put_watched(profile_id: str, item_id: str):
    try:
        return profiles.mark_watched(profile_id, item_id, True)
    except profiles.ProfileError as exc:
        return JSONResponse(status_code=400, content={"detail": str(exc)})


@app.delete("/api/profiles/{profile_id}/watched/{item_id}")
async def delete_watched(profile_id: str, item_id: str):
    try:
        return profiles.mark_watched(profile_id, item_id, False)
    except profiles.ProfileError as exc:
        return JSONResponse(status_code=400, content={"detail": str(exc)})


@app.put("/api/profiles/{profile_id}/list/{item_id}")
async def add_to_list(profile_id: str, item_id: str):
    try:
        return profiles.list_add(profile_id, item_id)
    except profiles.ProfileError as exc:
        return JSONResponse(status_code=400, content={"detail": str(exc)})


@app.delete("/api/profiles/{profile_id}/list/{item_id}")
async def remove_from_list(profile_id: str, item_id: str):
    try:
        return profiles.list_remove(profile_id, item_id)
    except profiles.ProfileError as exc:
        return JSONResponse(status_code=400, content={"detail": str(exc)})


@app.get("/api/avatar/{avatar}.svg", include_in_schema=False)
async def get_avatar(avatar: str):
    svg = profiles.avatar_svg(avatar)
    if svg is None:
        raise HTTPException(404, "No such avatar")
    return Response(
        svg,
        media_type="image/svg+xml",
        headers={"Cache-Control": "public, max-age=604800"},
    )


# ------------------------------------------------------------------ updates


@app.get("/api/update/check")
async def update_check(force: bool = False) -> dict:
    return await updater.check(force)


@app.post("/api/update/apply")
async def update_apply(request: Request) -> dict:
    ip = request.client.host if request.client else ""
    hits = [t for t in _add_hits.get("update:" + ip, []) if time.monotonic() - t < 60]
    if len(hits) >= 2:
        raise HTTPException(429, "Update was requested moments ago; wait a minute")
    _add_hits["update:" + ip] = hits + [time.monotonic()]
    result = await updater.apply()
    if result.get("updated") and os.environ.get("SHELF_RESTART_ON_UPDATE", "1") != "0":
        async def restart():
            await asyncio.sleep(1.2)
            os._exit(0)

        asyncio.create_task(restart())
        result["restarting"] = True
    return result


@app.post("/api/player/session")
async def open_session(body: PlayerBody) -> dict:
    return await media.start_session(body.id, body.audio, body.start)


@app.delete("/api/player/session/{session}")
async def close_session(session: str) -> dict:
    return await media.stop_session(session)


@app.get("/hls/{session}/{name}")
async def hls(session: str, name: str):
    return await media.hls_file(session, name)


app.mount("/", StaticFiles(directory=str(config.STATIC_DIR), html=True), name="static")
