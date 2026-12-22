"""Shelf for Stremio - exposes a folder of movies and shows as a Stremio addon.

Files are streamed straight off the disk with byte-range support, so seeking
works in every Stremio client. Posters are generated on the fly with Pillow and
cached, because the library has none.
"""

import asyncio
import base64
import email.utils
import hashlib
import hmac
from datetime import datetime, timezone
import html
import io
import ipaddress
import json
import mimetypes
import os
import re
import socket
import subprocess
import sys
import time
import urllib.parse

import httpx

# The Pi's IPv6 route is flaky; prefer A records so outbound metadata calls do not
# fail with BrokenResourceError on the first IPv6 attempt.
_getaddrinfo = socket.getaddrinfo


def _v4_first(*args, **kwargs):
    return sorted(_getaddrinfo(*args, **kwargs), key=lambda row: row[0] != socket.AF_INET)


socket.getaddrinfo = _v4_first
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse, RedirectResponse, Response, StreamingResponse
from PIL import Image, ImageDraw, ImageFont

APP_VERSION = "2.1.1"
GITHUB_REPO = os.environ.get("SHELF_GITHUB_REPO", "ortiqolabs/shelf")
RESOLVER = os.environ.get("SHELF_RESOLVER", "https://torrentio.strem.fun").rstrip("/")
ARIA2_RPC = os.environ.get("SHELF_ARIA2_RPC", "http://127.0.0.1:6800/jsonrpc")
# shortcut: assumes Stremio's streaming server runs on the playing device at the default port; make it a config field if a client differs
LOCAL_STREAMER = os.environ.get("SHELF_LOCAL_STREAMER", "http://127.0.0.1:11470").rstrip("/")
TRACKERS = [
    "udp://tracker.opentrackr.org:1337/announce",
    "udp://open.stealth.si:80/announce",
    "udp://tracker.torrent.eu.org:451/announce",
    "udp://exodus.desync.com:6969/announce",
]
ROOT = os.path.realpath(os.environ.get("SHELF_ROOT", "/media/Movies_and_Shows"))
CACHE = os.path.expanduser("~/.cache/shelf-posters")
MATCH = os.path.join(CACHE, "matches.json")
MISS_TTL = 24 * 3600
CINEMETA = "https://v3-cinemeta.strem.io"
# release titles that do not equal their IMDb name; left side is what the file says
ALIASES = {"satluj": "Punjab '95"}
IDLE_SECONDS = int(os.environ.get("SHELF_IDLE_SECONDS", "900"))
VIDEO = {".mp4", ".mkv", ".avi", ".mov", ".m4v", ".webm", ".mpg", ".mpeg", ".ts"}
SUBS = {".srt", ".vtt", ".ass", ".ssa"}
EP = re.compile(r"[sS](\d{1,2})[ ._-]?[eE](\d{1,3})")
EXTRAS_DIR = re.compile(
    r"^(trailers?|extras?|featurettes?|behind[ ._-]?the[ ._-]?scenes|samples?|bonus|"
    r"deleted[ ._-]?scenes|interviews?|other)$",
    re.I,
)
EXTRAS_FILE = re.compile(r"(?:^|[ ._-])(?:trailers?|samples?)$", re.I)
YEAR = re.compile(r"(19|20)\d{2}")
JUNK = re.compile(
    r"\b(2160p|1080p|720p|480p|4k|uhd|web[- ]?dl|webrip|hdtv|bluray|brrip|dvdrip|hdrip|"
    r"x264|x265|h264|h265|hevc|aac|ddp?5[. ]?1|dts|10bit|hdr|sdr|proper|repack|"
    r"amzn|nf|zee5|hdhub4u|9xmovies|xbet|esub|multi|dual audio|"
    r"esubs?|msub|subbed|dubbed|remux|atmos|truehd|eac3|ac3|opus|flac|xvid|divx|av1|"
    r"extended|uncut|hq|fullhd|full hd|hd|web|dl|5[. ]1|7[. ]1|2[. ]0)\b",
    re.I,
)

# upload sites and urls leak into file names; they are never part of a title
SITE = re.compile(
    r"(www\.[\w-]+(?:\.[\w-]+)+|[\w-]+\.(com|net|org|ws|in|mx|to|cc|link|xyz|top|vip|club|live|me|tv|group|site|online|pro|app|info|co))\b",
    re.I,
)
OVERRIDES_PATH = os.path.expanduser("~/.config/shelf/overrides.json")
_overrides = {"at": 0.0, "data": {}}


def overrides() -> dict:
    """Per-file metadata fixes: {"<filename>": {"title","year","imdb","tmdb"}}."""
    try:
        mtime = os.path.getmtime(OVERRIDES_PATH)
    except OSError:
        return {}
    if _overrides["at"] != mtime:
        try:
            data = json.load(open(OVERRIDES_PATH))
            _overrides.update(at=mtime, data=data if isinstance(data, dict) else {})
        except Exception:
            _overrides.update(at=mtime, data={})
    return _overrides["data"]


def override_for(name: str) -> dict:
    data = overrides()
    return data.get(name) or data.get(os.path.basename(name)) or {}

app = FastAPI(title="Shelf for Stremio", docs_url=None, redoc_url=None)
last_seen = time.time()
streams = 0


ALLOWED_ORIGIN = os.environ.get("SHELF_ADDON_ORIGIN", "*")
SECURITY_HEADERS = {
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "X-Frame-Options": "DENY",
    "Permissions-Policy": "camera=(), microphone=(), geolocation=()",
    "Content-Security-Policy": (
        "default-src 'self'; img-src 'self' https: data:; media-src 'self' blob:; "
        "style-src 'self' 'unsafe-inline'; script-src 'self' 'unsafe-inline'; "
        "connect-src *; frame-ancestors 'none'; base-uri 'none'; object-src 'none'; form-action 'self'"
    ),
}


@app.middleware("http")
async def cors(request: Request, call_next):
    if request.method in ("POST", "PUT", "PATCH", "DELETE"):
        origin = request.headers.get("origin")
        if origin and urllib.parse.urlparse(origin).netloc != request.headers.get("host", ""):
            return JSONResponse({"detail": "Cross-origin request blocked"}, status_code=403)
    response = await call_next(request)
    response.headers["Access-Control-Allow-Origin"] = ALLOWED_ORIGIN
    response.headers["Access-Control-Allow-Headers"] = "Content-Type, Range"
    response.headers["Access-Control-Allow-Methods"] = "GET, HEAD, POST, OPTIONS"
    response.headers["Access-Control-Expose-Headers"] = "Content-Range, Accept-Ranges, Content-Length, ETag"
    for name, value in SECURITY_HEADERS.items():
        response.headers.setdefault(name, value)
    if request.url.scheme == "https" or request.headers.get("x-forwarded-proto", "").startswith("https"):
        response.headers.setdefault("Strict-Transport-Security", "max-age=31536000; includeSubDomains")
    return response


def token(rel: str) -> str:
    raw = base64.urlsafe_b64encode(rel.encode()).decode().rstrip("=")
    return "shelf" + raw


def untoken(tok: str) -> str:
    if not tok.startswith("shelf") or len(tok) > 1024:
        raise HTTPException(404, "bad id")
    raw = tok[5:]
    raw += "=" * (-len(raw) % 4)
    try:
        rel = base64.urlsafe_b64decode(raw.encode()).decode()
    except Exception:
        raise HTTPException(404, "bad id")
    path = os.path.realpath(os.path.join(ROOT, rel))
    if not (path == ROOT or path.startswith(ROOT + os.sep)):
        raise HTTPException(403, "outside the share")
    if not os.path.exists(path):
        raise HTTPException(404, "gone")
    return path


def clean_title(name: str):
    forced = override_for(name)
    if forced.get("title"):
        return str(forced["title"]), str(forced.get("year") or "") or None

    stem = SITE.sub(" ", os.path.splitext(name)[0])
    stem = stem.replace(".", " ").replace("_", " ")
    year = None
    m = YEAR.search(stem)
    if m:
        year = m.group(0)
        head = stem[: m.start()]
        head = re.sub(r"\[[^\]]*\]|\([^)]*\)", " ", head)
        head = re.sub(r"[\(\[\{]\s*$", "", head)
        head = re.sub(r"\s+", " ", head).strip(" -")
        if head:
            stem = head
        else:
            stem = stem[m.end():]
            stem = re.sub(r"\[[^\]]*\]|\([^)]*\)", " ", stem)
    stem = JUNK.sub(" ", stem)
    stem = re.sub(r"\s+", " ", stem).strip(" -[](){}")
    stem = re.sub(r"^[-\s]+|[-\s]+$", "", stem)
    title = stem.title() if stem.isupper() or stem.islower() else stem
    return (title or os.path.splitext(name)[0]), year


DEFAULT_NAME = "Shelf"


def encode_cfg(data: dict) -> str:
    raw = json.dumps(data, separators=(",", ":")).encode()
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


def decode_cfg(tok: str) -> dict:
    try:
        raw = tok[2:] if tok.startswith("c_") else tok
        raw += "=" * (-len(raw) % 4)
        data = json.loads(base64.urlsafe_b64decode(raw.encode()).decode())
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


@app.middleware("http")
async def cfg_prefix(request: Request, call_next):
    """`/c/<cfg>/...` carries per-install settings; strip it before routing."""
    path = request.scope.get("path", "")
    match = re.match(r"^/c/([A-Za-z0-9_-]{1,2048})(/.*)?$", path)
    if match:
        request.state.cfg_token = match.group(1)
        request.state.cfg = decode_cfg(match.group(1))
        request.scope["path"] = match.group(2) or "/"
    else:
        request.state.cfg_token = None
        request.state.cfg = {}
    response = await call_next(request)
    route = request.scope.get("path", "")
    if route.startswith("/catalog/") or route.startswith("/meta/") or route == "/manifest.json":
        response.headers["Cache-Control"] = "no-store, max-age=0"
    return response


def cfg_name(request: Request) -> str:
    cfg = getattr(request.state, "cfg", None) or {}
    name = str(cfg.get("n") or "").strip()
    return name[:40] or DEFAULT_NAME


def cfg_player(request: Request) -> str:
    cfg = getattr(request.state, "cfg", None) or {}
    return "inbuilt" if cfg.get("p") == "inbuilt" else "vlc"


def poster_url(request: Request, title: str, year, rel: str) -> str:
    key = hashlib.sha1(str(rel).encode()).hexdigest()[:16]
    return f"{base_url(request)}/poster/{key}.png"


def released_ms(value):
    """Stremio's core accepts epoch milliseconds or RFC3339, never a bare date."""
    if value in (None, ""):
        return None
    if isinstance(value, (int, float)):
        return int(value)
    text = str(value).strip()
    if text.isdigit():
        return int(text)
    text = text.replace("Z", "+00:00")
    try:
        moment = datetime.fromisoformat(text)
    except ValueError:
        try:
            moment = datetime.strptime(text[:10], "%Y-%m-%d")
        except ValueError:
            return None
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return int(moment.timestamp() * 1000)


def base_url(request: Request) -> str:
    cfg = getattr(request.state, "cfg", None) or {}
    override = cfg.get("b") or os.environ.get("SHELF_PUBLIC_URL")
    if override:
        base = str(override).rstrip("/")
    else:
        host = request.headers.get("host") or "127.0.0.1:7020"
        scheme = (request.headers.get("x-forwarded-proto") or request.url.scheme or "http").split(",")[0].strip()
        if scheme not in ("http", "https"):
            scheme = "http"
        base = f"{scheme}://{host}"
    tok = getattr(request.state, "cfg_token", None)
    return f"{base}/c/{tok}" if tok else base


# ------------------------------------------------------------------ real covers

_matches = None
# Cloudflare in front of the resolver answers 403 to the default python-httpx agent
_client = httpx.AsyncClient(timeout=8.0, headers={"User-Agent": f"Shelf/{APP_VERSION}"})


def _load_matches():
    global _matches
    if _matches is None:
        try:
            _matches = json.load(open(MATCH))
        except Exception:
            _matches = {}
    return _matches


def _save_matches():
    os.makedirs(os.path.dirname(MATCH) or CACHE, exist_ok=True)
    tmp = MATCH + ".tmp"
    with open(tmp, "w") as fh:
        json.dump(_matches, fh)
    os.replace(tmp, MATCH)


CACHE_MAX_AGE = 30 * 24 * 3600
CACHE_MAX_FILES = 500


def prune_cache(directory: str, max_age: float, max_files: int) -> int:
    """Delete posters older than max_age, then trim the oldest beyond max_files."""
    now = time.time()
    try:
        entries = [e for e in os.scandir(directory) if e.name.endswith(".png") and e.is_file()]
    except OSError:
        return 0
    removed = 0
    kept = []
    for entry in entries:
        try:
            mtime = entry.stat().st_mtime
        except OSError:
            continue
        if now - mtime > max_age:
            try:
                os.unlink(entry.path)
                removed += 1
                continue
            except OSError:
                pass
        kept.append((mtime, entry.path))
    kept.sort()
    excess = len(kept) - max(0, max_files)
    for _, path in kept[:max(0, excess)]:
        try:
            os.unlink(path)
            removed += 1
        except OSError:
            pass
    return removed


def norm(text: str) -> str:
    return re.sub(r"[^a-z0-9]", "", text.lower())


META_TTL = 6 * 3600


async def get_json(url: str, params: dict | None = None, tries: int = 4) -> dict:
    """Outbound metadata calls on this Pi fail intermittently; retry with backoff."""
    delay = 0.2
    for attempt in range(tries):
        try:
            res = await _client.get(url, params=params)
            if res.status_code == 200:
                data = res.json()
                if isinstance(data, dict):
                    return data
        except Exception:
            pass
        if attempt < tries - 1:
            await asyncio.sleep(delay)
            delay *= 2
    return {}


TMDB_ENV = os.path.expanduser("~/.config/shelf/tmdb.env")
TMDB_ENV_LEGACY = "/home/arnav/tmdb-addon/.env"
TMDB_IMG = "https://image.tmdb.org/t/p"


def tmdb_key() -> str:
    key = os.environ.get("TMDB_API", "").strip()
    if key:
        return key
    for path in (TMDB_ENV, TMDB_ENV_LEGACY):
        try:
            with open(path) as fh:
                for line in fh:
                    if line.startswith("TMDB_API="):
                        value = line.split("=", 1)[1].strip()
                        if value:
                            return value
        except OSError:
            continue
    return ""


async def tmdb_search(kind: str, title: str, year: str | None) -> int | None:
    key = tmdb_key()
    if not key:
        return None
    path = "movie" if kind == "movie" else "tv"
    params = {"api_key": key, "query": title, "include_adult": "false"}
    if year:
        params["year" if path == "movie" else "first_air_date_year"] = year
    payload = await get_json(f"https://api.themoviedb.org/3/search/{path}", params=params)
    hits = payload.get("results") or []
    want = norm(title)
    exact = [h for h in hits if norm(h.get("title") or h.get("name") or "") == want]
    pool = exact or hits
    if year:
        same = [h for h in pool if str(h.get("release_date") or h.get("first_air_date") or "").startswith(year)]
        pool = same or pool
    return int(pool[0]["id"]) if pool else None


async def tmdb_details(kind: str, tmdb_id: int) -> dict:
    key = tmdb_key()
    if not key or not tmdb_id:
        return {}
    path = "movie" if kind == "movie" else "tv"
    d = await get_json(
        f"https://api.themoviedb.org/3/{path}/{tmdb_id}",
        params={
            "api_key": key,
            "append_to_response": "credits,images",
            "include_image_language": "en,null",
        },
    )
    if not isinstance(d, dict) or d.get("success") is False:
        return {}
    crew = ((d.get("credits") or {}).get("crew") or [])
    runtime = d.get("runtime") or ((d.get("episode_run_time") or [None])[0])
    released = d.get("release_date") or d.get("first_air_date") or ""
    out = {
        "description": d.get("overview") or "",
        "genres": [g.get("name") for g in d.get("genres") or [] if g.get("name")],
        "cast": [c.get("name") for c in ((d.get("credits") or {}).get("cast") or [])][:8],
        "director": [c.get("name") for c in crew if c.get("job") == "Director"][:3],
        "background": f"{TMDB_IMG}/w1280{d['backdrop_path']}" if d.get("backdrop_path") else "",
        "poster": f"{TMDB_IMG}/w500{d['poster_path']}" if d.get("poster_path") else "",
        "released": released_ms(released),
        "releaseInfo": released[:4],
        "links": [],
    }
    logos = ((d.get("images") or {}).get("logos") or [])
    if logos:
        best = next((l for l in logos if l.get("iso_639_1") == "en"), logos[0])
        if best.get("file_path"):
            out["logo"] = f"{TMDB_IMG}/w300{best['file_path']}"
    if runtime:
        out["runtime"] = f"{runtime} min"
    vote = d.get("vote_average")
    if vote:
        out["links"].append({
            "name": f"TMDB {round(float(vote), 1)}",
            "category": "tmdb",
            "url": f"https://www.themoviedb.org/{path}/{tmdb_id}",
        })
    return out


async def find_cover(kind: str, title: str, year: str | None, key: str | None = None) -> dict:
    """Look the title up in Cinemeta. Returns {'poster': url, 'id': imdb}."""
    cache = _load_matches()
    key = f"{kind}|{title}|{year or ''}"
    hit = cache.get(key)
    if isinstance(hit, str):
        hit = {"poster": hit, "id": "", "tmdb": 0, "at": 0}
        cache[key] = hit
    forced = override_for(key) if key else {}
    if forced.get("imdb"):
        found = {"poster": f"https://images.metahub.space/poster/medium/{forced['imdb']}/img",
                 "id": str(forced["imdb"]), "tmdb": int(forced.get("tmdb") or 0), "at": time.time()}
        cache[key] = found
        _save_matches()
        return found

    if isinstance(hit, dict):
        empty = not hit.get("poster") and not hit.get("id") and not hit.get("tmdb")
        stale = empty and time.time() - float(hit.get("at") or 0) > MISS_TTL
        if not stale:
            return hit

    url = f"{CINEMETA}/catalog/{kind}/top/search={urllib.parse.quote(title)}.json"
    found = {"poster": "", "id": "", "tmdb": 0}
    try:
        payload = await get_json(url)
        metas = (payload.get("metas") or [])
        want = norm(title)
        exact = [m for m in metas if norm(m.get("name") or "") == want]
        if not exact:
            alias = ALIASES.get(title.strip().lower())
            if alias:
                exact = [m for m in metas if norm(m.get("name") or "") == norm(alias)]
        pool = exact
        if year:
            same = [m for m in pool if (m.get("releaseInfo") or "").startswith(year)]
            pool = same or pool
        if pool:
            best = pool[0]
            poster = best.get("poster") or ""
            if "/poster/small/" in poster:
                poster = poster.replace("/poster/small/", "/poster/medium/")
            found = {"poster": poster, "id": best.get("id") or "", "tmdb": 0}
    except Exception:
        pass

    if not found["id"]:
        tmdb_id = await tmdb_search(kind, title, year)
        if tmdb_id:
            extra = await tmdb_details(kind, tmdb_id)
            found["tmdb"] = tmdb_id
            found["poster"] = extra.get("poster") or found["poster"]

    found["at"] = time.time()
    cache[key] = found
    _save_matches()
    return found


async def cover_url(request: Request, kind: str, title: str, year: str | None, rel: str) -> str:
    hit = await find_cover(kind, title, year, rel)
    return hit.get("poster") or poster_url(request, title, year, rel)


async def details(kind: str, title: str, year: str | None, key: str | None = None) -> dict:
    """Detail-page metadata: Cinemeta first, TMDB fills the gaps."""
    cache = _load_matches()
    mkey = f"meta|{kind}|{title}|{year or ''}|{key or ''}"
    cached = cache.get(mkey)
    if isinstance(cached, dict) and cached.get("at", 0) + META_TTL > time.time():
        return cached.get("data") or {}

    forced = override_for(key) if key else {}
    hit = await find_cover(kind, title, year, key)
    if forced.get("tmdb") and not hit.get("tmdb"):
        hit["tmdb"] = int(forced["tmdb"])
    imdb = hit.get("id")

    cm: dict = {}
    if imdb:
        try:
            payload = await get_json(f"{CINEMETA}/meta/{kind}/{imdb}.json")
            meta = payload.get("meta") or {}
            if meta:
                cm = {
                    "name": meta.get("name") or "",
                    "description": meta.get("description") or "",
                    "runtime": meta.get("runtime") or "",
                    "genres": meta.get("genres") or meta.get("genre") or [],
                    "cast": meta.get("cast") or [],
                    "director": meta.get("director") or [],
                    "writer": meta.get("writer") or [],
                    "country": meta.get("country") or "",
                    "released": released_ms(meta.get("released")),
                    "releaseInfo": meta.get("releaseInfo") or meta.get("year") or "",
                    "imdbRating": meta.get("imdbRating") or "",
                    "background": meta.get("background") or "",
                    "logo": meta.get("logo") or "",
                    "links": meta.get("links") or [],
                    "trailers": meta.get("trailers") or [],
                    "trailerStreams": meta.get("trailerStreams") or [],
                }
        except Exception:
            cm = {}

    tmdb: dict = {}
    needs_tmdb = not cm or not cm.get("background") or not cm.get("cast") or not cm.get("description")
    if needs_tmdb:
        tmdb_id = hit.get("tmdb") or await tmdb_search(kind, title, year)
        if tmdb_id:
            tmdb = await tmdb_details(kind, tmdb_id)
            if not hit.get("tmdb"):
                hit["tmdb"] = tmdb_id
                _save_matches()

    merged: dict = {}
    for key in (
        "name", "description", "runtime", "genres", "cast", "director", "writer",
        "country", "released", "releaseInfo", "imdbRating", "background", "logo",
        "links", "trailers", "trailerStreams",
    ):
        merged[key] = cm.get(key) or tmdb.get(key) or ""
    if not merged["links"] and tmdb.get("links"):
        merged["links"] = tmdb["links"]
    cache[mkey] = {"at": time.time(), "data": merged}
    _save_matches()
    return merged


# ---------------------------------------------------------------- library scan


ARIA2_CONF = os.path.expanduser("~/.config/aria2/aria2.conf")
PARTIAL_TTL = 5.0
_partial = {"at": 0.0, "paths": set(), "rpc": False}


def aria2_secret() -> str:
    try:
        with open(ARIA2_CONF) as fh:
            for line in fh:
                if line.startswith("rpc-secret="):
                    return line.split("=", 1)[1].strip()
    except OSError:
        pass
    return ""


async def aria2_open_paths() -> tuple[set[str], bool]:
    """Files aria2 is still working on. Cached briefly so one scan is one RPC."""
    now = time.time()
    if now - _partial["at"] < PARTIAL_TTL:
        return _partial["paths"], _partial["rpc"]

    secret = aria2_secret()
    paths: set[str] = set()
    ok = False
    if secret:
        calls = (
            ("aria2.tellActive", [["gid", "status", "files"]]),
            ("aria2.tellWaiting", [0, 200, ["gid", "status", "files"]]),
            ("aria2.tellStopped", [0, 200, ["gid", "status", "files"]]),
        )
        for method, args in calls:
            try:
                res = await _client.post(
                    ARIA2_RPC,
                    json={"jsonrpc": "2.0", "id": 1, "method": method,
                          "params": [f"token:{secret}"] + args},
                )
                for item in res.json().get("result") or []:
                    if item.get("status") not in ("active", "waiting", "paused"):
                        continue
                    for part in item.get("files") or []:
                        path = part.get("path") or ""
                        if path:
                            paths.add(os.path.realpath(path))
                ok = True
            except Exception:
                continue

    _partial.update(at=now, paths=paths, rpc=ok)
    return paths, ok


def is_partial(path: str, open_paths: set[str], rpc_ok: bool) -> bool:
    """True while a download is still in flight for this file."""
    real = os.path.realpath(path)
    if real in open_paths:
        return True
    if path.endswith(".!qB") or os.path.exists(path + ".part") or os.path.exists(path + ".!qB"):
        return True
    if os.path.exists(path + ".aria2"):
        # a control file is only proof of work in progress when aria2 still knows it;
        # finished downloads can leave a stale sidecar behind
        return not rpc_ok
    return False


def video_entries(directory: str):
    """Every non-hidden video under a directory, season subfolders included."""
    found = []
    try:
        for dirpath, dirnames, filenames in os.walk(directory):
            dirnames[:] = sorted(
                d for d in dirnames if not d.startswith(".") and not EXTRAS_DIR.match(d)
            )
            for name in sorted(filenames):
                if name.startswith("."):
                    continue
                if EXTRAS_FILE.search(os.path.splitext(name)[0]):
                    continue
                if os.path.splitext(name)[1].lower() in VIDEO:
                    found.append(os.path.join(dirpath, name))
    except OSError:
        return []
    return found


def episode_match(path: str):
    return EP.search(os.path.basename(path))


class VideoEntry:
    """A path that quacks enough like os.DirEntry for the scan callers."""

    def __init__(self, path: str):
        self.path = path
        self.name = os.path.basename(path)

    def stat(self):
        return os.stat(self.path)


def scan(open_paths: set[str], rpc_ok: bool):
    movies, shows = [], {}

    def usable(path: str) -> bool:
        return not is_partial(path, open_paths, rpc_ok)

    try:
        root_entries = sorted(os.scandir(ROOT), key=lambda e: e.name.lower())
    except OSError:
        return [], {}

    season_dir = re.compile(r"^(season[ ._-]?\d{1,2}|s\d{1,2}|specials?)$", re.I)

    def show_root_for(ep_path: str) -> str:
        parent = os.path.dirname(ep_path)
        if season_dir.match(os.path.basename(parent)):
            parent = os.path.dirname(parent)
        return parent

    for entry in root_entries:
        if entry.name.startswith("."):
            continue
        if entry.is_file():
            if os.path.splitext(entry.name)[1].lower() in VIDEO and usable(entry.path):
                movies.append(entry)
            continue
        if not entry.is_dir():
            continue
        videos = video_entries(entry.path)
        episodes = [path for path in videos if episode_match(path)]
        if episodes:
            grouped: dict[str, list[str]] = {}
            for ep_path in episodes:
                grouped.setdefault(show_root_for(ep_path), []).append(ep_path)
            for show_root, eps in grouped.items():
                shows[show_root] = [VideoEntry(ep) for ep in eps if usable(ep)]
            # a non-episode video directly beside the show folders is a movie
            for path in videos:
                if episode_match(path):
                    continue
                owner = show_root_for(path)
                if owner == entry.path and os.path.dirname(path) == entry.path and usable(path):
                    movies.append(VideoEntry(path))
        else:
            for path in videos:
                if usable(path):
                    movies.append(VideoEntry(path))

    movies.sort(key=lambda e: e.stat().st_mtime, reverse=True)
    return movies, shows


def series_episode(path: str, season: int, episode: int) -> str:
    """Find one episode file inside a show folder, at any depth."""
    for video in video_entries(path):
        hit = episode_match(video)
        if hit and (int(hit.group(1)), int(hit.group(2))) == (season, episode):
            return video
    return path


SECRET_PATH = os.path.expanduser("~/.config/shelf/.addon-secret")


def signing_key() -> bytes:
    env = os.environ.get("SHELF_ADDON_SECRET", "").strip()
    if env:
        return env.encode()
    try:
        with open(SECRET_PATH) as fh:
            value = fh.read().strip()
            if len(value) >= 32:
                return value.encode()
    except OSError:
        pass
    value = base64.urlsafe_b64encode(os.urandom(32)).decode()
    try:
        os.makedirs(os.path.dirname(SECRET_PATH), exist_ok=True)
        with open(SECRET_PATH, "w") as fh:
            fh.write(value)
        os.chmod(SECRET_PATH, 0o600)
    except OSError:
        pass
    return value.encode()


def sign_request(payload: dict) -> str:
    payload = dict(payload)
    payload["t"] = int(time.time())
    raw = json.dumps(payload, separators=(",", ":"), sort_keys=True).encode()
    body = base64.urlsafe_b64encode(raw).decode().rstrip("=")
    sig = hmac.new(signing_key(), body.encode(), hashlib.sha256).hexdigest()[:24]
    return f"{body}.{sig}"


def verify_request(tok: str, max_age: int = 24 * 3600) -> dict | None:
    if not tok or "." not in tok or len(tok) > 4096:
        return None
    body, _, sig = tok.rpartition(".")
    expected = hmac.new(signing_key(), body.encode(), hashlib.sha256).hexdigest()[:24]
    if not hmac.compare_digest(sig, expected):
        return None
    try:
        raw = body + "=" * (-len(body) % 4)
        payload = json.loads(base64.urlsafe_b64decode(raw.encode()).decode())
    except Exception:
        return None
    if not isinstance(payload, dict):
        return None
    stamp = payload.get("t")
    if not isinstance(stamp, int) or stamp > time.time() + 300 or time.time() - stamp > max_age:
        return None
    return payload


REQUEST_PREFIX = "shelfreq_"


def _safe_text(value, limit=200) -> str:
    text = str(value or "").strip()
    return text[:limit]


def _safe_year(value) -> str:
    match = re.search(r"(19|20)\d{2}", str(value or ""))
    return match.group(0) if match else ""


def _safe_imdb(value) -> str:
    text = str(value or "").strip()
    return text if re.fullmatch(r"tt\d{5,12}", text) else ""


@app.get("/manifest.json")
async def manifest(request: Request):
    return JSONResponse(
        {
            "id": "org.shelf.media",
            "version": APP_VERSION,
            "name": cfg_name(request),
            "description": f"Movies and shows from {cfg_name(request)}.",
            "types": ["movie", "series"],
            "resources": [
                {"name": "catalog", "types": ["movie", "series"], "idPrefixes": ["shelf"]},
                {"name": "meta", "types": ["movie", "series"], "idPrefixes": ["shelf"]},
                {"name": "stream", "types": ["movie", "series"], "idPrefixes": ["shelf", "tt"]},
                {"name": "subtitles", "types": ["movie", "series"], "idPrefixes": ["shelf"]},
            ],
            "catalogs": [
                {"type": "movie", "id": "shelf", "name": "Shelf",
                 "extra": [{"name": "search", "isRequired": False}]},
                {"type": "series", "id": "shelf", "name": "Shelf Series",
                 "extra": [{"name": "search", "isRequired": False}]},
            ],
            "idPrefixes": ["shelf"],
            "logo": f"{base_url(request)}/poster/shelf.png",
            "behaviorHints": {"adult": False, "configurable": True, "configurationRequired": False},
        }
    )


def _query_text(extra: str) -> str:
    m = re.search(r"search=([^&]+)", extra or "")
    if not m:
        return ""
    txt = urllib.parse.unquote_plus(m.group(1))
    return re.sub(r"\s+", " ", txt).strip()[:80]


@app.get("/catalog/{kind}/{cid}.json")
@app.get("/catalog/{kind}/{cid}/{extra}.json")
async def catalog(kind: str, cid: str, request: Request, extra: str = ""):
    global last_seen
    last_seen = time.time()
    if kind not in ("movie", "series") or cid != "shelf":
        raise HTTPException(404, "Unknown catalog")
    needle = _query_text(extra).lower()

    open_paths, rpc_ok = await aria2_open_paths()
    movies, shows = await asyncio.to_thread(scan, open_paths, rpc_ok)

    if kind == "movie":
        picked = []
        for entry in movies:
            title, year = clean_title(entry.name)
            if needle and needle not in title.lower():
                continue
            picked.append((entry, title, year, os.path.relpath(entry.path, ROOT), "movie"))
    else:
        picked = []
        for path, _episodes in shows.items():
            title, year = clean_title(os.path.basename(path))
            if needle and needle not in title.lower():
                continue
            picked.append((path, title, year, os.path.relpath(path, ROOT), "series"))

    covers = await asyncio.gather(
        *(cover_url(request, kind_, title, year, rel) for _e, title, year, rel, kind_ in picked),
        return_exceptions=True,
    )
    metas = []
    have = set()
    for (entry, title, year, rel, kind_), poster in zip(picked, covers):
        have.add((norm(title), str(year or "")))
        metas.append({
            "id": token(rel),
            "type": kind_,
            "name": title,
            "poster": poster if isinstance(poster, str) else "",
            "posterShape": "poster",
            "releaseInfo": year or "",
        })

    # Search also asks Cinemeta for movies that are not in the shelf yet.
    if needle and kind == "movie" and len(needle) >= 2:
        remote = await get_json(
            f"{CINEMETA}/catalog/movie/top/search={urllib.parse.quote(needle)}.json",
            tries=2,
        )
        for item in (remote.get("metas") or [])[:24]:
            title = _safe_text(item.get("name"), 120)
            imdb = _safe_imdb(item.get("id"))
            if not title or not imdb:
                continue
            year = _safe_year(item.get("releaseInfo") or item.get("year"))
            if (norm(title), year) in have or any(
                norm(title) == norm(existing.get("name", "")) for existing in metas if existing.get("type") == "movie"
            ):
                continue
            metas.append({
                "id": imdb,
                "type": "movie",
                "name": title,
                "poster": item.get("poster") or poster_url(request, title, year or None, title),
                "posterShape": "poster",
                "releaseInfo": f"{year} · Start download" if year else "Start download",
            })
            if len(metas) >= 300:
                break
    return JSONResponse({"metas": metas[:300]})


async def request_meta(kind: str, mid: str) -> dict:
    payload = verify_request(mid[len(REQUEST_PREFIX):])
    if not payload:
        raise HTTPException(404, "Unknown request")
    title = _safe_text(payload.get("n"), 120)
    year = _safe_year(payload.get("y"))
    imdb = _safe_imdb(payload.get("i"))
    if not title or not imdb:
        raise HTTPException(404, "Unknown request")
    out = {
        "id": mid,
        "type": "movie",
        "name": title,
        "poster": f"https://images.metahub.space/poster/medium/{imdb}/img",
        "posterShape": "poster",
        "releaseInfo": year,
        "description": "Not in your Shelf yet. Pick Start download below to fetch it.",
    }
    try:
        remote = await get_json(f"{CINEMETA}/meta/movie/{imdb}.json", tries=2)
        cm = remote.get("meta") or {}
        for key in ("description", "background", "logo", "genres", "cast", "director", "runtime", "imdbRating"):
            if cm.get(key):
                out[key] = cm[key]
        if cm.get("name"):
            out["name"] = _safe_text(cm["name"], 120)
    except Exception:
        pass
    out["description"] = (out.get("description") or "") + "\n\nStart download adds it to Shelf."
    return out


@app.get("/meta/{kind}/{mid}.json")
async def meta(kind: str, mid: str, request: Request):
    global last_seen
    last_seen = time.time()
    if kind not in ("movie", "series"):
        raise HTTPException(404, "Unknown type")
    if mid.startswith(REQUEST_PREFIX):
        return JSONResponse({"meta": await request_meta(kind, mid)})
    path = untoken(mid)
    title, year = clean_title(os.path.basename(path))
    rel = os.path.relpath(path, ROOT)
    out = {
        "id": mid,
        "type": kind,
        "name": title,
        "poster": await cover_url(request, kind, title, year, rel),
        "posterShape": "poster",
        "releaseInfo": year or "",
        "description": os.path.basename(path),
    }
    extra = await details(kind, title, year, rel)
    for key in (
        "description", "runtime", "genres", "cast", "director", "writer",
        "country", "released", "imdbRating", "background", "logo", "links",
        "trailers", "trailerStreams",
    ):
        if extra.get(key):
            out[key] = extra[key]
    if extra.get("releaseInfo") and not out.get("releaseInfo"):
        out["releaseInfo"] = extra["releaseInfo"]
    if kind == "series":
        videos = []
        seen = set()
        for index, ep_path in enumerate(video_entries(path)):
            if is_partial(ep_path, *await aria2_open_paths()):
                continue
            ep_name = os.path.basename(ep_path)
            hit = EP.search(ep_name)
            season, number = (int(hit.group(1)), int(hit.group(2))) if hit else (1, index + 1)
            if (season, number) in seen:
                continue
            seen.add((season, number))
            label, _ = clean_title(EP.sub(" ", ep_name))
            videos.append({
                "id": f"{mid}:{season}:{number}",
                "title": label,
                "season": season,
                "episode": number,
            })
        videos.sort(key=lambda v: (v["season"], v["episode"]))
        out["videos"] = videos
    return JSONResponse({"meta": out})


async def library_movie(imdb: str) -> str:
    """Path of the library movie that is this IMDb title, or ''."""
    movies, _ = await asyncio.to_thread(scan, *await aria2_open_paths())
    if not movies:
        return ""
    # files matched only through TMDB carry no IMDb id, so also compare the
    # exact title and year Cinemeta gives for this id (still no fuzzy matching)
    want = ("", "")
    try:
        cm = (await get_json(f"{CINEMETA}/meta/movie/{imdb}.json", tries=2)).get("meta") or {}
        want = (norm(cm.get("name") or ""), _safe_year(cm.get("releaseInfo") or cm.get("year")))
    except Exception:
        pass
    for entry in movies:
        title, year = clean_title(entry.name)
        if (await find_cover("movie", title, year, os.path.relpath(entry.path, ROOT))).get("id") == imdb:
            return entry.path
        if want[0] and norm(title) == want[0] and (not year or not want[1] or str(year) == want[1]):
            return entry.path
    return ""


@app.get("/stream/{kind}/{sid}.json")
async def stream(kind: str, sid: str, request: Request):
    if kind not in ("movie", "series"):
        raise HTTPException(404, "Unknown type")
    if sid.startswith("tt"):
        imdb = _safe_imdb(sid)
        if kind != "movie" or not imdb:
            return JSONResponse({"streams": []})
        path = await library_movie(imdb)
        if not path:
            tok = urllib.parse.quote(sign_request({"k": "movie", "i": imdb}), safe="")
            return JSONResponse({"streams": [{
                "name": "Shelf",
                "title": "Download to Shelf and play",
                "url": f"{base_url(request)}/fetch/{tok}",
                "behaviorHints": {"notWebReady": True},
            }]})
        sid = token(os.path.relpath(path, ROOT))
    if sid.startswith(REQUEST_PREFIX):
        payload = verify_request(sid[len(REQUEST_PREFIX):])
        if not payload or payload.get("k") != "movie":
            raise HTTPException(404, "Unknown request")
        title = _safe_text(payload.get("n"), 120)
        year = _safe_year(payload.get("y"))
        # re-sign with a fresh timestamp so the one-hour download link never expires early
        fresh = sign_request({
            "k": "movie",
            "n": title,
            "y": year,
            "i": _safe_imdb(payload.get("i")),
        })
        external = f"{base_url(request)}/request/{urllib.parse.quote(fresh, safe='')}"
        return JSONResponse({
            "streams": [{
                "name": "Shelf",
                "title": f"Start download · {title}{f' ({year})' if year else ''}",
                "externalUrl": external,
                "behaviorHints": {"notWebReady": True},
            }]
        })
    parts = sid.split(":")
    path = untoken(parts[0])
    if kind == "series" and len(parts) == 3:
        try:
            season, episode = int(parts[1]), int(parts[2])
        except ValueError:
            raise HTTPException(404, "Unknown episode") from None
        path = series_episode(path, season, episode)
    rel = os.path.relpath(path, ROOT)
    name = os.path.basename(path)
    url = f"{base_url(request)}/play/{token(rel)}/{urllib.parse.quote(name, safe='')}"
    size = os.path.getsize(path)
    direct = {
        "name": "Shelf",
        "title": f"{name}\n{size / 2**30:.2f} GB",
        "url": url,
        "behaviorHints": {
            "notWebReady": True,
            "filename": name,
            "videoSize": size,
        },
    }
    vlc = {
        "name": "Shelf · VLC",
        "title": f"Open in VLC · {name}",
        "externalUrl": f"vlc://{url}",
        "behaviorHints": {"notWebReady": True, "filename": name, "videoSize": size},
    }
    streams = [vlc, direct] if cfg_player(request) == "vlc" else [direct, vlc]
    return JSONResponse({"streams": streams})


@app.get("/subtitles/{kind}/{sid}.json")
@app.get("/subtitles/{kind}/{sid}/{extra}.json")
async def subtitles(kind: str, sid: str, request: Request, extra: str = ""):
    parts = sid.split(":")
    path = untoken(parts[0])
    if kind == "series" and len(parts) == 3:
        try:
            season, episode = int(parts[1]), int(parts[2])
        except ValueError:
            raise HTTPException(404, "Unknown episode") from None
        path = series_episode(path, season, episode)
    stem = os.path.splitext(path)[0]
    out = []
    try:
        siblings = sorted(os.scandir(os.path.dirname(path) or "."), key=lambda e: e.name)
    except OSError:
        siblings = []
    for extra_file in siblings:
        if not extra_file.is_file():
            continue
        name, ext = os.path.splitext(extra_file.name)
        if ext.lower() not in SUBS or not name.startswith(os.path.basename(stem)):
            continue
        rel = os.path.relpath(extra_file.path, ROOT)
        lang = "eng"
        tag = name[len(os.path.basename(stem)):].strip(" ._-[]")
        if tag:
            lang = re.sub(r"[^a-z]", "", tag.lower())[:3] or "eng"
        out.append({
            "id": token(rel),
            "url": f"{base_url(request)}/subs/{token(rel)}/{urllib.parse.quote(extra_file.name, safe='')}",
            "lang": lang,
        })
    return JSONResponse({"subtitles": out})


# ------------------------------------------------------------------- file data


async def file_iter(path: str, start: int, length: int, chunk: int = 1 << 22):
    """Bytes of path[start:start+length], reading the next chunk while this one sends."""
    fd = os.open(path, os.O_RDONLY)
    end = start + length
    if hasattr(os, "posix_fadvise"):
        os.posix_fadvise(fd, start, length, os.POSIX_FADV_SEQUENTIAL)
    read = lambda pos: asyncio.ensure_future(asyncio.to_thread(os.pread, fd, min(chunk, end - pos), pos))
    task = read(start)
    try:
        while task is not None:
            data = await task
            if not data:
                task = None
                break
            start += len(data)
            task = read(start) if start < end else None
            yield data
    finally:
        # a read still running in its thread owns the fd until it returns
        if task is None:
            os.close(fd)
        else:
            task.add_done_callback(lambda _t: os.close(fd))


def parse_range(header, size: int) -> tuple[int, int, int]:
    """Return (start, end, status) for a single byte range request."""
    if not header or not header.startswith("bytes="):
        return 0, size - 1, 200
    spec = header[6:].split(",")[0].strip()
    first, _, last = spec.partition("-")
    first, last = first.strip(), last.strip()
    try:
        if first:
            start = int(first)
            end = int(last) if last else size - 1
        elif last:
            count = int(last)
            if count <= 0:
                return 0, size - 1, 200
            start = max(0, size - count)
            end = size - 1
        else:
            return 0, size - 1, 200
    except ValueError:
        return 0, size - 1, 200
    if start >= size or start < 0:
        return 0, -1, 416
    end = min(end, size - 1)
    if end < start:
        return 0, -1, 416
    return start, end, 206


@app.api_route("/play/{tok}/{name}", methods=["GET", "HEAD"])
async def play(tok: str, name: str, request: Request):
    global last_seen, streams
    path = untoken(tok)
    size = os.path.getsize(path)
    actual = os.path.basename(path)
    mtype = mimetypes.guess_type(actual)[0] or "application/octet-stream"
    if mtype in ("application/x-matroska",):
        mtype = "video/x-matroska"
    if not mtype.startswith("video/"):
        mtype = "application/octet-stream"

    stat_info = os.stat(path)
    etag = f'"{size:x}-{int(stat_info.st_mtime):x}"'
    start, end, status = parse_range(request.headers.get("range"), size)
    if status == 416:
        return Response(status_code=416, headers={
            "Content-Range": f"bytes */{size}",
            "Accept-Ranges": "bytes",
            "ETag": etag,
        })

    length = end - start + 1
    headers = {
        "Accept-Ranges": "bytes",
        "Content-Length": str(length),
        "Content-Type": mtype,
        "Content-Disposition": f"inline; filename*=UTF-8''{urllib.parse.quote(actual)}",
        "Cache-Control": "private, max-age=3600",
        "ETag": etag,
        "Last-Modified": email.utils.formatdate(stat_info.st_mtime, usegmt=True),
    }
    if status == 206:
        headers["Content-Range"] = f"bytes {start}-{end}/{size}"

    if request.method == "HEAD":
        return Response(status_code=status, headers=headers)
    if request.headers.get("if-none-match") == etag and status == 200:
        return Response(status_code=304, headers=headers)

    last_seen = time.time()
    streams += 1
    body = file_iter(path, start, length)

    async def guarded():
        global streams, last_seen
        try:
            async for data in body:
                yield data
        finally:
            await body.aclose()
            streams -= 1
            last_seen = time.time()

    return StreamingResponse(guarded(), status_code=status, headers=headers, media_type=mtype)


def _poster_font(size: int, bold: bool = False):
    candidates = [
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf" if bold
        else "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
        "/usr/share/fonts/TTF/DejaVuSans-Bold.ttf" if bold
        else "/usr/share/fonts/TTF/DejaVuSans.ttf",
    ]
    for path in candidates:
        if os.path.exists(path):
            try:
                return ImageFont.truetype(path, size)
            except OSError:
                continue
    return ImageFont.load_default()


def _wrap(draw, text: str, font, width: int, max_lines: int) -> list[str]:
    words = text.split()
    lines: list[str] = []
    current = ""
    for word in words:
        trial = f"{current} {word}".strip()
        if draw.textlength(trial, font=font) <= width or not current:
            current = trial
        else:
            lines.append(current)
            current = word
        if len(lines) == max_lines:
            break
    if current and len(lines) < max_lines:
        lines.append(current)
    if len(lines) == max_lines and words:
        last = lines[-1]
        while draw.textlength(last + "…", font=font) > width and " " in last:
            last = last.rsplit(" ", 1)[0]
        lines[-1] = last + "…"
    return lines


def make_poster(title: str, year, key: str) -> bytes:
    """A typographic poster in the page's palette, generated once and cached."""
    digest = hashlib.sha1(key.encode()).digest()
    wash = 18 + digest[0] % 14
    image = Image.new("RGB", (400, 600), (11, 11, 13))
    draw = ImageDraw.Draw(image)

    for step in range(600):
        ratio = step / 600
        shade = int(wash * (1 - ratio) ** 2)
        draw.line([(0, step), (400, step)], fill=(11 + shade, 11 + shade // 2, 13))

    amber = (240, 168, 60)
    for index in range(3):
        width_line = 34 if index < 2 else 22
        draw.rounded_rectangle(
            [40, 44 + index * 14, 40 + width_line, 50 + index * 14],
            radius=3, fill=amber,
        )

    body = _poster_font(34, bold=True)
    lines = _wrap(draw, title, body, 320, 5)
    top = 300 - len(lines) * 22
    for offset, line in enumerate(lines):
        draw.text((40, top + offset * 44), line, font=body, fill=(240, 240, 243))

    if year:
        small = _poster_font(20)
        draw.text((40, top + len(lines) * 44 + 10), str(year), font=small, fill=(178, 180, 188))

    out = io.BytesIO()
    image.save(out, format="PNG", optimize=True)
    return out.getvalue()


def make_logo() -> bytes:
    image = Image.new("RGB", (512, 512), (11, 11, 13))
    draw = ImageDraw.Draw(image)
    draw.rounded_rectangle([0, 0, 511, 511], radius=96, fill=(13, 13, 16))
    amber = (240, 168, 60)
    for index, width_line in enumerate((236, 236, 152)):
        draw.rounded_rectangle(
            [138, 176 + index * 62, 138 + width_line, 196 + index * 62],
            radius=10, fill=amber,
        )
    out = io.BytesIO()
    image.save(out, format="PNG", optimize=True)
    return out.getvalue()


@app.get("/poster/{key}.png")
async def poster(key: str):
    if key == "shelf":
        return Response(content=make_logo(), media_type="image/png", headers={"Cache-Control": "public, max-age=604800"})
    if not re.fullmatch(r"[0-9a-f]{16}", key):
        raise HTTPException(404, "no poster")
    cached = os.path.join(CACHE, key + ".png")
    if os.path.exists(cached):
        return Response(content=open(cached, "rb").read(), media_type="image/png")
    for entry in os.scandir(ROOT):
        rel = entry.name
        if hashlib.sha1(rel.encode()).hexdigest()[:16] == key:
            title, year = clean_title(entry.name)
            body = make_poster(title, year, rel)
            try:
                os.makedirs(CACHE, exist_ok=True)
                with open(cached, "wb") as fh:
                    fh.write(body)
            except OSError:
                pass
            return Response(content=body, media_type="image/png",
                            headers={"Cache-Control": "public, max-age=604800"})
    raise HTTPException(404, "no poster")


@app.get("/subs/{tok}/{name}")
async def subs(tok: str, name: str):
    path = untoken(tok)
    if os.path.splitext(path)[1].lower() not in SUBS:
        raise HTTPException(404, "not a subtitle")
    if os.path.getsize(path) > 8 << 20:
        raise HTTPException(413, "subtitle is too large")
    mtype = "text/vtt" if path.lower().endswith(".vtt") else (mimetypes.guess_type(name)[0] or "text/plain")
    with open(path, "rb") as fh:
        body = fh.read()
    return Response(content=body, media_type=mtype, headers={"Cache-Control": "public, max-age=3600"})


@app.get("/health")
async def health(request: Request):
    """Minimal connection check; no file names or paths leave the server."""
    open_paths, rpc_ok = await aria2_open_paths()
    movies, shows = await asyncio.to_thread(scan, open_paths, rpc_ok)
    return JSONResponse({
        "ok": True,
        "version": APP_VERSION,
        "movies": len(movies),
        "series": len(shows),
        "aria2": {"rpc": rpc_ok, "open": len(open_paths)},
        "player": cfg_player(request),
    })


# ------------------------------------------------------------ download request

_hits: dict[str, list[float]] = {}
HIT_LIMIT = 6
HIT_WINDOW = 60.0


def _allowed(ip: str, limit: int = HIT_LIMIT) -> bool:
    now = time.time()
    if len(_hits) > 2000:
        for key in [k for k, v in _hits.items() if not v or now - v[-1] > HIT_WINDOW * 10]:
            _hits.pop(key, None)
    hits = [t for t in _hits.get(ip, []) if now - t < HIT_WINDOW]
    if len(hits) >= limit:
        _hits[ip] = hits
        return False
    hits.append(now)
    _hits[ip] = hits
    return True


async def aria2_rpc(method: str, params: list | None = None):
    secret = aria2_secret()
    if not secret:
        return {"error": "aria2 is not configured"}
    try:
        res = await _client.post(
            ARIA2_RPC,
            json={"jsonrpc": "2.0", "id": 1, "method": method,
                  "params": [f"token:{secret}"] + (params or [])},
            timeout=6.0,
        )
        body = res.json()
    except Exception as exc:
        return {"error": str(exc)}
    return body.get("error") or body.get("result")


def _magnet_from_stream(stream: dict) -> str:
    url = str(stream.get("url") or "")
    if url.lower().startswith("magnet:"):
        return url[:8192]
    info_hash = str(stream.get("infoHash") or "").strip()
    if not re.fullmatch(r"[0-9a-fA-F]{40}|[A-Za-z2-7]{32}", info_hash):
        return ""
    hints = stream.get("behaviorHints") or {}
    name = str(hints.get("filename") or stream.get("name") or "download")
    name = re.sub(r"[\x00-\x1f]", "", name)[:120]
    trackers = list(TRACKERS)
    for source in stream.get("sources") or []:
        if isinstance(source, str) and source.startswith("tracker:") and len(source) < 300:
            trackers.append(source[len("tracker:"):])
    query = f"xt=urn:btih:{info_hash}&dn={urllib.parse.quote(name)}"
    for tracker in trackers[:12]:
        query += f"&tr={urllib.parse.quote(tracker, safe='')}"
    return "magnet:?" + query


def _stream_score(stream: dict) -> tuple[int, int]:
    text = f"{stream.get('name', '')} {stream.get('title', '')}".lower()
    seeds_match = re.search(r"(?:seeders?|👤)\s*[:·]?\s*(\d+)", text)
    seeds = int(seeds_match.group(1)) if seeds_match else 0
    quality = 1
    if "1080p" in text:
        quality = 4
    elif "2160p" in text or "4k" in text:
        quality = 3
    elif "720p" in text:
        quality = 2
    # prefer a healthy torrent with real seeds, then the sharper copy
    return seeds, quality


async def resolve_download(payload: dict) -> tuple[str, str]:
    """Ask the configured resolver for a torrent and return (magnet, label)."""
    magnet, label, _stream = await best_source(payload)
    return magnet, label


async def best_source(payload: dict) -> tuple[str, str, dict]:
    """(magnet, label, resolver stream) of the healthiest torrent, or empties."""
    imdb = _safe_imdb(payload.get("i"))
    if not imdb or not re.match(r"^https?://", RESOLVER):
        return "", "", {}
    data = await get_json(f"{RESOLVER}/stream/movie/{imdb}.json", tries=2)
    streams = data.get("streams") if isinstance(data, dict) else None
    if not isinstance(streams, list):
        return "", "", {}
    candidates = []
    for stream in streams[:40]:
        if not isinstance(stream, dict):
            continue
        magnet = _magnet_from_stream(stream)
        if not magnet:
            continue
        label = _safe_text(stream.get("title") or stream.get("name") or "Shelf download", 160)
        candidates.append((_stream_score(stream), magnet, label, stream))
    if not candidates:
        return "", "", {}
    candidates.sort(key=lambda row: row[0], reverse=True)
    _, magnet, label, stream = candidates[0]
    return magnet, label, stream


_fetching: dict[str, tuple[float, str]] = {}


@app.api_route("/fetch/{req_tok}", methods=["GET", "HEAD"])
async def fetch_and_play(req_tok: str, request: Request):
    """Start the server download, then hand the player to Stremio's own torrent
    streamer so it plays (with its usual loading screen) while Shelf fetches."""
    payload = verify_request(req_tok) or {}
    imdb = _safe_imdb(payload.get("i")) if payload.get("k") == "movie" else ""
    if not imdb:
        raise HTTPException(400, "This download link is invalid or has expired")
    seen = _fetching.get(imdb)
    if seen and time.time() - seen[0] < 6 * 3600:
        # players re-request on seek/reconnect; never re-resolve or re-queue
        return RedirectResponse(seen[1], status_code=302)
    if not _allowed(request.client.host if request.client else ""):
        raise HTTPException(429, "Too many download requests, try again later")
    magnet, _label, picked = await best_source({"i": imdb})
    info_hash = str(picked.get("infoHash") or "").lower()
    if not magnet or not re.fullmatch(r"[0-9a-f]{40}", info_hash):
        raise HTTPException(404, "No download source was found for this title right now")
    result = await aria2_rpc("aria2.addUri", [[magnet], {"pause": "false"}])
    if not isinstance(result, str):
        # still play; aria2 refuses a torrent it already has, which is fine
        print(f"shelf: aria2 did not queue {imdb}: {result}", flush=True)
    idx = picked.get("fileIdx")
    target = f"{LOCAL_STREAMER}/{info_hash}/{idx if isinstance(idx, int) and idx >= 0 else -1}"
    _fetching[imdb] = (time.time(), target)
    return RedirectResponse(target, status_code=302)


def _page(title: str, body: str, script: str = "") -> Response:
    esc = lambda s: html.escape(str(s), quote=True)
    page = f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{esc(title)} · Shelf</title>
<style>
  :root{{--bg:#0b0b0c;--panel:#141416;--line:rgba(255,255,255,.1);--text:#f5f5f7;--muted:#b7b9c1;--amber:#f0a83c;--ok:#8ccfa2;--bad:#f39a9a}}
  *{{box-sizing:border-box}}
  body{{margin:0;min-height:100dvh;background:var(--bg);color:var(--text);
       font:16px/1.5 ui-sans-serif,-apple-system,"Segoe UI",Roboto,sans-serif;
       display:flex;align-items:center;justify-content:center;padding:28px}}
  main{{width:100%;max-width:600px;padding:26px;background:var(--panel);
        border:1px solid var(--line);border-radius:18px}}
  h1{{font-size:22px;font-weight:600;margin:0 0 6px;line-height:1.3}}
  p{{margin:0 0 14px;color:var(--muted);font-size:14px}}
  .bar{{height:12px;background:rgba(255,255,255,.08);border-radius:6px;overflow:hidden;margin:14px 0}}
  .bar i{{display:block;height:100%;width:0;background:var(--amber);transition:width .5s linear}}
  .meta{{font-size:14px;color:var(--text);font-variant-numeric:tabular-nums}}
  a{{display:inline-flex;align-items:center;justify-content:center;height:46px;padding:0 18px;
     margin-top:12px;border-radius:12px;background:var(--amber);color:#191207;
     font-weight:600;text-decoration:none}}
  a.ghost{{background:transparent;color:var(--text);border:1px solid var(--line);margin-left:8px}}
  .err{{color:var(--bad);font-weight:600}}
  code{{display:block;padding:10px;border:1px solid var(--line);border-radius:10px;
        overflow-wrap:anywhere;font-size:12px;color:var(--muted);margin-top:12px}}
</style></head><body><main>{body}{script}</main></body></html>"""
    return Response(
        content=page,
        media_type="text/html",
        headers={"Cache-Control": "no-store", "X-Frame-Options": "DENY"},
    )


@app.get("/request/{req_tok}")
async def request_download(req_tok: str, request: Request):
    payload = verify_request(req_tok, max_age=3600)
    if not payload or payload.get("k") != "movie":
        raise HTTPException(400, "This download link is invalid or has expired")
    ip = request.client.host if request.client else ""
    if not _allowed(ip):
        raise HTTPException(429, "Too many download requests, try again later")
    title = _safe_text(payload.get("n"), 120) or "Untitled"
    year = _safe_year(payload.get("y"))
    esc = lambda s: html.escape(str(s), quote=True)

    magnet, label = await resolve_download(payload)
    if not magnet:
        # fall back to a signed magnet only if the addon caller passed one (never exposed)
        return _page(title, f"""<h1>{esc(title)}</h1>
          <p class="err">No download source was found for this title right now.</p>
          <p>Check the resolver connection or try again from Stremio in a moment.</p>
          <a class="ghost" href="/configure">Settings</a>""")

    result = await aria2_rpc("aria2.addUri", [[magnet], {"pause": "false"}])
    if not isinstance(result, str) or not re.fullmatch(r"[0-9a-fA-F]{16}", result):
        detail = result.get("message") if isinstance(result, dict) else "aria2 did not accept the link"
        return _page(title, f"""<h1>{esc(title)}</h1>
          <p class="err">The download could not be started.</p>
          <p>{esc(detail)}</p>
          <a class="ghost" href="/configure">Settings</a>""")

    gid = result
    script = f"""<script>
const gid={json.dumps(gid)};
const bar=document.getElementById("fill"), meta=document.getElementById("meta"), state=document.getElementById("state");
let notified=false;
async function tick(){{
  try{{
    const r=await fetch("/progress/"+gid+".json",{{cache:"no-store"}});
    if(!r.ok) return;
    const d=await r.json();
    const pct=Math.max(0,Math.min(100,Number(d.percent)||0));
    bar.style.width=pct+"%";
    meta.textContent=(d.name||"Downloading")+" · "+pct.toFixed(1)+"%";
    if(d.speed) meta.textContent+=" · "+(d.speed/1048576).toFixed(1)+" MB/s";
    if(d.bucket==="done"){{
      state.textContent="Download complete";
      state.style.color="var(--ok)";
      if(!notified && "Notification" in window){{
        notified=true;
        if(Notification.permission==="granted") new Notification("Shelf download complete",{{body:d.name||"Download finished"}});
      }}
    }} else if(d.bucket==="failed"){{
      state.textContent=d.error||"Download failed";
      state.style.color="var(--bad)";
    }}
  }}catch(e){{}}
}}
if("Notification" in window && Notification.permission==="default") Notification.requestPermission().catch(()=>{{}});
tick(); setInterval(tick,1000);
</script>"""
    body = f"""<h1>Download started</h1>
      <p>{esc(title)}{f' ({esc(year)})' if year else ''} is being fetched into Shelf.</p>
      <div class="bar"><i id="fill"></i></div>
      <p class="meta" id="meta">{esc(label)}</p>
      <p id="state">Starting…</p>
      <p>You can close this tab. Shelf shows the same progress on the Downloads page.</p>
      <a href="/configure">Addon settings</a>"""
    return _page(title, body, script)


@app.get("/progress/{gid}.json")
async def progress(gid: str):
    if not re.fullmatch(r"[0-9a-fA-F]{16}", gid):
        raise HTTPException(404, "Unknown download")
    status = await aria2_rpc(
        "aria2.tellStatus",
        [gid, ["gid", "status", "totalLength", "completedLength", "downloadSpeed", "errorMessage", "files", "bittorrent"]],
    )
    if not isinstance(status, dict):
        raise HTTPException(404, "Unknown download")
    total = int(status.get("totalLength") or 0)
    done = int(status.get("completedLength") or 0)
    name = ""
    torrent = status.get("bittorrent") or {}
    if isinstance(torrent, dict):
        name = (torrent.get("info") or {}).get("name") or ""
    if not name:
        files = status.get("files") or []
        if files and isinstance(files[0], dict):
            name = os.path.basename(files[0].get("path") or "")
    bucket = {"active": "active", "waiting": "queued", "paused": "paused",
              "complete": "done", "error": "failed", "removed": "failed"}.get(status.get("status"), "queued")
    return JSONResponse({
        "gid": gid,
        "name": name[:200],
        "bucket": bucket,
        "status": _safe_text(status.get("status"), 20),
        "total": total,
        "done": done,
        "percent": round(done * 100 / total, 1) if total else 0.0,
        "speed": int(status.get("downloadSpeed") or 0),
        "error": _safe_text(status.get("errorMessage"), 200),
    })


# ------------------------------------------------------------------- updates

UPDATE_CACHE = {"at": 0.0, "data": None}


def _ver(raw) -> tuple[int, ...]:
    parts = [int(n) for n in re.findall(r"\d+", str(raw or ""))[:3]]
    while len(parts) < 3:
        parts.append(0)
    return tuple(parts)


async def update_check(force: bool = False) -> dict:
    now = time.time()
    if not force and UPDATE_CACHE["data"] is not None and now - UPDATE_CACHE["at"] < 600:
        return dict(UPDATE_CACHE["data"])
    result = {
        "current": APP_VERSION,
        "latest": None,
        "available": False,
        "url": f"https://github.com/{GITHUB_REPO}",
        "checkedAt": now,
    }
    try:
        res = await _client.get(
            f"https://api.github.com/repos/{GITHUB_REPO}/releases/latest",
            headers={"Accept": "application/vnd.github+json", "User-Agent": "shelf-addon"},
            timeout=5.0,
        )
        if res.status_code == 200:
            body = res.json() or {}
            latest = str(body.get("tag_name") or "").lstrip("v")
            result["latest"] = latest or None
            result["url"] = body.get("html_url") or result["url"]
            result["available"] = bool(latest) and _ver(latest) > _ver(APP_VERSION)
    except Exception:
        result["error"] = "Could not reach GitHub"
    UPDATE_CACHE.update(at=now, data=result)
    return dict(result)


async def install_requirements() -> None:
    """A release can add packages; a bare git pull would start without them."""
    req = os.path.join(os.path.dirname(os.path.abspath(__file__)), "requirements.txt")
    try:
        proc = await asyncio.create_subprocess_exec(
            sys.executable, "-m", "pip", "install", "-q", "-r", req,
            stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL,
        )
        await asyncio.wait_for(proc.wait(), 900)
    except Exception:
        pass


@app.get("/update/check")
async def update_check_route(force: bool = False):
    return JSONResponse(await update_check(force))


@app.post("/update/apply")
async def update_apply_route(request: Request):
    ip = request.client.host if request.client else ""
    if not _allowed("update:" + ip, limit=2):
        raise HTTPException(429, "Try again in a minute")
    repo = os.environ.get("SHELF_REPO_DIR") or os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    if not os.path.isdir(os.path.join(repo, ".git")):
        return JSONResponse({"ok": False, "error": "Not a git checkout"}, status_code=400)
    git = ["git", "-C", repo]
    try:
        proc = await asyncio.create_subprocess_exec(
            *git, "status", "--porcelain",
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL,
        )
        out, _ = await proc.communicate()
        if out.strip():
            return JSONResponse({"ok": False, "error": "Local changes present; commit or stash first"}, status_code=409)
        before = await asyncio.create_subprocess_exec(
            *git, "rev-parse", "HEAD", stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL
        )
        old, _ = await before.communicate()
        pull = await asyncio.create_subprocess_exec(
            *git, "pull", "--ff-only", stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT
        )
        output, _ = await pull.communicate()
        if pull.returncode != 0:
            return JSONResponse({"ok": False, "error": (output or b"").decode("utf-8", "replace")[-300:]}, status_code=400)
        after = await asyncio.create_subprocess_exec(
            *git, "rev-parse", "HEAD", stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL
        )
        new, _ = await after.communicate()
    except Exception as exc:
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=500)
    updated = old != new
    UPDATE_CACHE["data"] = None
    if updated:
        await install_requirements()
    if updated and os.environ.get("SHELF_RESTART_ON_UPDATE", "1") != "0":
        async def restart():
            await asyncio.sleep(1.2)
            os._exit(0)

        asyncio.create_task(restart())
    return JSONResponse({"ok": True, "updated": updated, "restarting": updated})


# ---------------------------------------------------------------- configure


def _clean_base(raw: str, fallback: str) -> str:
    base = (raw or fallback).strip()
    if "/c/" in base:
        base = base.split("/c/")[0]
    if not base:
        return fallback
    if "://" not in base:
        base = "http://" + base
    base = base.rstrip("/")
    if len(base) > 200 or any(c.isspace() for c in base) or "@" in base:
        return fallback
    parsed = urllib.parse.urlparse(base)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        return fallback
    if parsed.path not in ("", "/") or parsed.query or parsed.fragment:
        return fallback
    try:
        port = parsed.port
    except ValueError:
        return fallback
    if not parsed.hostname or port == 0:
        return fallback
    return base.rstrip("/")


ACCOUNT_HTML = """  <section class="account" aria-labelledby="acct-title">
    <h2 id="acct-title">Add to your Stremio account</h2>
    <p>Installs Shelf on your account, so every device signed in to it, TV included, gets it automatically. Tap an address again to switch.</p>
    <form id="login" autocomplete="on">
      <div class="row2">
        <input id="email" type="email" autocomplete="username" placeholder="Stremio email" aria-label="Stremio email" required>
        <input id="password" type="password" autocomplete="current-password" placeholder="Password" aria-label="Stremio password" required>
      </div>
      <button type="submit" style="margin-top:12px;width:100%">Sign in to Stremio</button>
    </form>
    <div id="signed-in" hidden>
      <div class="targets">{buttons}</div>
      <button class="ghost" id="sign-out" type="button" style="margin-top:10px;width:100%">Sign out on this browser</button>
    </div>
    <p class="status" id="acct-status" role="status" aria-live="polite"></p>
    <p>Your password goes straight from this browser to Stremio; Shelf never sees it.</p>
  </section>
"""


MESHNET = ipaddress.ip_network("100.64.0.0/10")  # NordVPN Meshnet / Tailscale CGNAT range


def reachable_ips() -> list[tuple[str, str]]:
    """(label, ip) for this server's addresses a client could use; containers skipped."""
    try:
        out = subprocess.run(["ip", "-4", "-o", "addr", "show"], capture_output=True,
                             text=True, timeout=2).stdout
    except Exception:
        return []
    found = []
    for dev, ip in re.findall(r"^\d+:\s+(\S+)\s+inet\s+([\d.]+)/", out, re.M):
        addr = ipaddress.ip_address(ip)
        if addr.is_loopback or addr.is_link_local or dev.startswith(("docker", "br-", "veth", "virbr")):
            continue
        if addr in MESHNET:
            found.append(("Meshnet", ip))
        elif addr.is_private:
            found.append(("Home network", ip))
    return found


@app.get("/configure")
async def configure(
    request: Request,
    server: str = "",
    name: str = "",
    player: str = "",
    auto: str = "1",
):
    host = request.headers.get("host") or "127.0.0.1:7020"
    scheme = (request.headers.get("x-forwarded-proto") or request.url.scheme or "http").split(",")[0].strip()
    if scheme not in ("http", "https"):
        scheme = "http"
    home = f"{scheme}://{host}"
    base = _clean_base(server, home)
    label = re.sub(r"[\x00-\x1f]", "", (name or DEFAULT_NAME).strip())[:40] or DEFAULT_NAME
    player = "inbuilt" if player == "inbuilt" else "vlc"
    auto = "0" if str(auto) in ("0", "false", "off") else "1"
    token = encode_cfg({"b": base, "n": label, "p": player, "u": auto == "1"})
    manifest = f"{base}/c/{token}/manifest.json"
    # one-tap targets for the Stremio account: every address a device might use
    port = urllib.parse.urlparse(home).port
    targets, seen = [], set()
    for tag, url in [
        (tag, f"http://{ip}:{port}" if port else f"http://{ip}") for tag, ip in reachable_ips()
    ] + [("This address", base)]:
        if url in seen:
            continue
        seen.add(url)
        tok = encode_cfg({"b": url, "n": label, "p": player, "u": auto == "1"})
        host = urllib.parse.urlparse(url).netloc
        targets.append({"label": tag, "host": host, "url": f"{url}/c/{tok}/manifest.json",
                        "local": f"/c/{tok}/manifest.json"})
    install = "stremio://" + urllib.parse.quote(manifest, safe="")
    esc = lambda s: html.escape(str(s), quote=True)
    style = """
  :root{--bg:#0b0b0c;--surface:#141416;--line:rgba(255,255,255,.1);--text:#f5f5f7;--muted:#b7b9c1;--amber:#f0a83c;--ok:#8ccfa2;--bad:#f39a9a}
  *{box-sizing:border-box}
  body{margin:0;min-height:100dvh;background:var(--bg);color:var(--text);
       font:15px/1.5 ui-sans-serif,-apple-system,"Segoe UI",Roboto,sans-serif;
       display:flex;align-items:center;justify-content:center;padding:28px}
  main{width:100%;max-width:620px}
  header{display:flex;align-items:center;justify-content:space-between;gap:12px;margin-bottom:18px}
  h1{font-size:22px;font-weight:600;margin:0}
  .pill{display:inline-flex;align-items:center;gap:8px;font-size:13px;color:var(--muted);
        padding:6px 12px;border:1px solid var(--line);border-radius:999px;white-space:nowrap}
  .dot{width:9px;height:9px;border-radius:50%;background:var(--muted)}
  .pill[data-state="ok"] .dot{background:var(--ok)}
  .pill[data-state="bad"] .dot{background:var(--bad)}
  form{display:grid;gap:14px;padding:22px;background:var(--surface);border:1px solid var(--line);border-radius:16px}
  label{display:grid;gap:6px;font-size:13px;color:var(--muted)}
  input[type=text]{height:44px;padding:0 12px;border-radius:10px;border:1px solid var(--line);
         background:#0c0c0d;color:var(--text);font:inherit;font-size:15px}
  input[type=text]:focus{outline:2px solid var(--amber);outline-offset:1px}
  select{height:44px;padding:0 12px;border-radius:10px;border:1px solid var(--line);
         background:#0c0c0d;color:var(--text);font:inherit;font-size:15px}
  .check{display:flex;align-items:center;justify-content:space-between;gap:12px;font-size:14px;color:var(--text)}
  .check small{display:block;color:var(--muted);font-size:12px}
  .row2{display:grid;grid-template-columns:1fr 1fr;gap:12px}
  button{height:44px;border:0;border-radius:10px;background:var(--amber);color:#191207;
         font:inherit;font-weight:600;cursor:pointer}
  button.ghost{background:transparent;color:var(--text);border:1px solid var(--line)}
  button:disabled{opacity:.55;cursor:default}
  .out{margin-top:18px;display:grid;gap:10px;padding:20px;background:var(--surface);
       border:1px solid var(--line);border-radius:16px}
  .row{display:grid;gap:4px}
  .row span{font-size:12px;color:var(--muted)}
  code{display:block;padding:10px;border:1px solid var(--line);border-radius:10px;
       background:#0c0c0d;font:12px/1.45 ui-monospace,monospace;word-break:break-all}
  a.install{display:inline-flex;align-items:center;justify-content:center;height:44px;
            border-radius:10px;background:var(--amber);color:#191207;text-decoration:none;
            font-weight:600;font-size:14px}
  .tools{display:flex;gap:10px;flex-wrap:wrap;margin-top:14px}
  .tools button{flex:1;min-width:150px}
  .status{margin:10px 0 0;font-size:13px;color:var(--muted);min-height:18px}
  .status[data-tone="ok"]{color:var(--ok)}
  .status[data-tone="bad"]{color:var(--bad)}
  .account{display:grid;gap:12px;padding:22px;margin-bottom:18px;background:var(--surface);
           border:1px solid var(--line);border-radius:16px}
  .account h2{margin:0;font-size:17px;font-weight:600}
  .account p{margin:0;font-size:13px;color:var(--muted)}
  .targets{display:grid;gap:10px}
  [hidden]{display:none !important}
  .account form{padding:0;border:0;background:none}
  .targets button{display:flex;justify-content:space-between;align-items:center;padding:0 14px;
                  background:transparent;color:var(--text);border:1px solid var(--line)}
  .targets button small{font-weight:400;color:var(--muted)}
  .targets button[aria-pressed="true"]{border-color:var(--ok);color:var(--ok)}
  .targets button[aria-pressed="true"]::after{content:"Active";font-size:12px;margin-left:10px}
  input[type=email],input[type=password]{height:44px;padding:0 12px;border-radius:10px;border:1px solid var(--line);
         background:#0c0c0d;color:var(--text);font:inherit;font-size:15px}
  @media(max-width:560px){.row2{grid-template-columns:1fr}}
"""
    script = """
<script>
const API = "https://api.strem.io/api/", SHELF_ID = "org.shelf.media", KEY = "shelf.stremioAuthKey";
const TARGETS = JSON.parse(document.getElementById("targets-data").textContent);
const acctStatus = document.getElementById("acct-status");
function acctSay(text, tone){ acctStatus.textContent = text || ""; acctStatus.dataset.tone = tone || ""; }
// talks to Stremio directly from this browser: the password never reaches the Pi
async function stremio(method, body){
  const res = await fetch(API + method, {method: "POST", headers: {"content-type": "application/json"}, body: JSON.stringify(body)});
  const data = await res.json();
  if (data.error) throw new Error(data.error.message || "Stremio refused the request");
  return data.result;
}
const authKey = () => localStorage.getItem(KEY);
async function collection(){
  const result = await stremio("addonCollectionGet", {type: "AddonCollectionGet", authKey: authKey(), update: true});
  return Array.isArray(result && result.addons) ? result.addons : [];
}
function showSignedIn(on){
  document.getElementById("login").hidden = on;
  document.getElementById("signed-in").hidden = !on;
}
async function refreshCurrent(){
  try {
    const mine = (await collection()).find(a => (a.manifest || {}).id === SHELF_ID);
    for (const b of document.querySelectorAll(".targets button")) {
      b.setAttribute("aria-pressed", String(Boolean(mine) && mine.transportUrl === TARGETS[b.dataset.i].url));
    }
    const hit = mine && TARGETS.find(t => t.url === mine.transportUrl);
    acctSay(mine ? "On your account: " + (hit ? hit.label + " (" + hit.host + ")" : mine.transportUrl.split("/c/")[0]) : "Shelf is not on your account yet.", mine ? "ok" : "");
  } catch (err) {
    if (/session/i.test(err.message)) { localStorage.removeItem(KEY); showSignedIn(false); }
    acctSay(err.message, "bad");
  }
}
document.getElementById("login").addEventListener("submit", async (event) => {
  event.preventDefault();
  const btn = event.target.querySelector("button");
  btn.disabled = true; acctSay("Signing in to Stremio…");
  try {
    const result = await stremio("login", {type: "Login", email: document.getElementById("email").value.trim(),
                                           password: document.getElementById("password").value, facebook: false});
    localStorage.setItem(KEY, result.authKey);
    document.getElementById("password").value = "";
    showSignedIn(true);
    await refreshCurrent();
  } catch (err) { acctSay(err.message, "bad"); }
  btn.disabled = false;
});
document.getElementById("sign-out").addEventListener("click", () => {
  localStorage.removeItem(KEY); showSignedIn(false); acctSay("Signed out on this browser.");
});
document.querySelector(".targets").addEventListener("click", async (event) => {
  const btn = event.target.closest("button[data-i]");
  if (!btn) return;
  const target = TARGETS[btn.dataset.i];
  for (const b of document.querySelectorAll(".targets button")) b.disabled = true;
  acctSay("Adding Shelf to your Stremio account…");
  try {
    // the manifest comes from this page's origin, so it works even when the chosen address is not reachable from here
    const manifest = await (await fetch(target.local, {cache: "no-store"})).json();
    const addons = (await collection()).filter(a => (a.manifest || {}).id !== SHELF_ID);
    const hub = addons.findIndex(a => /watchhub/i.test(((a.manifest || {}).id || "") + " " + ((a.manifest || {}).name || "")));
    addons.splice(hub >= 0 ? hub + 1 : 0, 0, {transportUrl: target.url, transportName: "", manifest, flags: {}});
    await stremio("addonCollectionSet", {type: "AddonCollectionSet", authKey: authKey(), addons});
    await refreshCurrent();
    acctSay("Done. Every device signed in to this Stremio account gets Shelf via " + target.label + " (" + target.host + ") the next time Stremio opens.", "ok");
  } catch (err) { acctSay(err.message, "bad"); }
  for (const b of document.querySelectorAll(".targets button")) b.disabled = false;
});
if (authKey()) { showSignedIn(true); refreshCurrent(); }
const base = document.getElementById("server").value.replace(/[/]+$/, "");
const pill = document.getElementById("pill");
const pillText = document.getElementById("pill-text");
const statusEl = document.getElementById("status");
function say(text, tone){ statusEl.textContent = text || ""; statusEl.dataset.tone = tone || ""; }
async function checkStatus(){
  pill.dataset.state = "wait";
  pillText.textContent = "Checking…";
  const ctrl = new AbortController();
  const timer = setTimeout(() => ctrl.abort(), 5000);
  try {
    const res = await fetch(base + "/health", {signal: ctrl.signal, cache: "no-store"});
    clearTimeout(timer);
    if (!res.ok) throw new Error("bad status");
    const data = await res.json();
    if (!data || data.ok !== true) throw new Error("bad body");
    pill.dataset.state = "ok";
    pillText.textContent = "Connected · " + (data.movies||0) + " movies · " + (data.series||0) + " series";
  } catch (err) {
    clearTimeout(timer);
    pill.dataset.state = "bad";
    pillText.textContent = "Not connected";
  }
}
document.getElementById("addon-form").addEventListener("submit", () => {
  const auto = document.getElementById("auto").checked ? "1" : "0";
  document.getElementById("auto-field").value = auto;
});
document.getElementById("check").addEventListener("click", () => { checkStatus(); say(""); });
document.getElementById("update-check").addEventListener("click", async () => {
  say("Checking GitHub…");
  try {
    const res = await fetch("/update/check?force=true", {cache: "no-store"});
    const data = await res.json();
    if (data.error) { say(data.error, "bad"); return; }
    if (data.available) {
      say("Update available: " + data.latest + " (current " + data.current + ")", "ok");
      document.getElementById("update-apply").hidden = false;
    } else {
      say("You are on the latest version (" + data.current + ")", "ok");
      document.getElementById("update-apply").hidden = true;
    }
  } catch (err) { say("Could not check for updates", "bad"); }
});
document.getElementById("update-apply").addEventListener("click", async () => {
  const btn = document.getElementById("update-apply");
  btn.disabled = true;
  say("Updating…");
  try {
    const res = await fetch("/update/apply", {method: "POST"});
    const data = await res.json();
    if (!data.ok) { say(data.error || "Update failed", "bad"); btn.disabled = false; return; }
    say(data.updated ? "Updated. Restarting the addon…" : "Already up to date.", "ok");
    setTimeout(checkStatus, 2500);
  } catch (err) { say("Update request failed", "bad"); btn.disabled = false; }
});
checkStatus();
</script>"""
    buttons = "".join(
        f'<button type="button" data-i="{i}">Use {esc(t["label"])} <small>{esc(t["host"])}</small></button>'
        for i, t in enumerate(targets)
    )
    account = ACCOUNT_HTML.replace("{buttons}", buttons) + (
        '<script type="application/json" id="targets-data">'
        + json.dumps(targets).replace("<", "\\u003c") + "</script>"
    )
    page = f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{esc(label)} · Shelf addon settings</title>
<style>{style}</style></head>
<body><main>
  <header>
    <h1>{esc(label)} settings</h1>
    <span class="pill" id="pill" data-state="wait" role="status" aria-live="polite">
      <span class="dot" aria-hidden="true"></span><span id="pill-text">Checking…</span>
    </span>
  </header>
{account}
  <form id="addon-form" method="get" action="/configure" autocomplete="off">
    <label>Server URL
      <input id="server" name="server" type="text" value="{esc(base)}" spellcheck="false"
             autocapitalize="off" autocomplete="off" placeholder="https://shelf.example.com">
    </label>
    <label>Library name
      <input name="name" type="text" value="{esc(label)}" maxlength="40" autocomplete="off">
    </label>
    <div class="row2">
      <label>Default player
        <select name="player">
          <option value="vlc"{' selected' if player == 'vlc' else ''}>VLC (external)</option>
          <option value="inbuilt"{' selected' if player == 'inbuilt' else ''}>Inbuilt / Stremio player</option>
        </select>
      </label>
      <span class="check">
        <span>Auto update<small>Pull releases from GitHub</small></span>
        <input id="auto" type="checkbox" value="1"{' checked' if auto == '1' else ''}>
      </span>
    </div>
    <input id="auto-field" type="hidden" name="auto" value="{auto}">
    <button type="submit">Update links</button>
  </form>
  <div class="out">
    <div class="row"><span>Manifest URL</span><code id="manifest">{esc(manifest)}</code></div>
    <a class="install" href="{esc(install)}">Install in Stremio</a>
  </div>
  <div class="tools">
    <button class="ghost" id="check" type="button">Test connection</button>
    <button class="ghost" id="update-check" type="button">Check for updates</button>
    <button class="ghost" id="update-apply" type="button" hidden>Update now</button>
  </div>
  <p class="status" id="status" role="status" aria-live="polite"></p>
  <p class="status">Server URL is the address this device uses to reach Shelf, including NordVPN Meshnet IPs and domains. Settings live in the install link, so updating links gives you a new URL to install.</p>
</main>{script}</body></html>"""
    resp = Response(content=page, media_type="text/html", headers={"Cache-Control": "no-store"})
    return resp


@app.get("/")
async def root(request: Request):
    # a person typing the bare address lands on settings; tools still get JSON
    if "text/html" in request.headers.get("accept", ""):
        return RedirectResponse(f"{base_url(request)}/configure", status_code=302)
    return JSONResponse({
        "addon": cfg_name(request),
        "version": APP_VERSION,
        "install": f"{base_url(request)}/manifest.json",
        "configure": f"{base_url(request)}/configure",
    })


async def auto_update_loop():
    if os.environ.get("SHELF_AUTO_UPDATE", "1") == "0":
        return
    await asyncio.sleep(300)
    while True:
        try:
            found = await update_check(force=False)
            if found.get("available"):
                repo = os.environ.get("SHELF_REPO_DIR") or os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
                if os.path.isdir(os.path.join(repo, ".git")):
                    status = await asyncio.create_subprocess_exec(
                        "git", "-C", repo, "status", "--porcelain",
                        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL,
                    )
                    out, _ = await status.communicate()
                    if not out.strip():
                        async def head() -> bytes:
                            proc = await asyncio.create_subprocess_exec(
                                "git", "-C", repo, "rev-parse", "HEAD",
                                stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL,
                            )
                            return (await proc.communicate())[0]

                        before = await head()
                        pull = await asyncio.create_subprocess_exec(
                            "git", "-C", repo, "pull", "--ff-only",
                            stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL,
                        )
                        code = await pull.wait()
                        # restart only for new code; a release whose commit is not on this
                        # branch would otherwise restart the service every check
                        if code == 0 and await head() != before:
                            await install_requirements()
                            await asyncio.sleep(1)
                            os._exit(0)
        except Exception:
            pass
        await asyncio.sleep(6 * 3600)


@app.on_event("startup")
async def watchdog_start():
    removed = await asyncio.to_thread(prune_cache, CACHE, CACHE_MAX_AGE, CACHE_MAX_FILES)
    print(f"shelf-stremio: poster cache pruned, {removed} removed", flush=True)
    asyncio.create_task(auto_update_loop())

    async def watchdog():
        tick = max(5, min(60, IDLE_SECONDS // 2))
        while True:
            await asyncio.sleep(tick)
            if IDLE_SECONDS > 0 and streams == 0 and time.time() - last_seen > IDLE_SECONDS:
                print("shelf-stremio: idle, sleeping", flush=True)
                os._exit(0)

    asyncio.create_task(watchdog())
