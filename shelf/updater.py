"""Check GitHub for a newer Shelf release and fast-forward the checkout."""

from __future__ import annotations

import asyncio
import json
import os
import re
import sys
import time
from typing import Any

import httpx

from . import config

CACHE_TTL = 600.0
_cache: dict[str, Any] = {"at": 0.0, "data": None}


def _version(raw: str) -> tuple[int, ...]:
    parts = [int(n) for n in re.findall(r"\d+", raw or "")[:3]]
    while len(parts) < 3:
        parts.append(0)
    return tuple(parts)


def newer(latest: str | None, current: str | None = None) -> bool:
    """True when latest is a strictly newer release than current."""
    if not latest:
        return False
    return _version(latest) > _version(current or config.VERSION)


async def check(force: bool = False) -> dict[str, Any]:
    """Latest release on GitHub, cached for ten minutes; errors stay soft."""
    now = time.time()
    if not force and _cache["data"] is not None and now - _cache["at"] < CACHE_TTL:
        return dict(_cache["data"])
    url = f"https://api.github.com/repos/{config.GITHUB_REPO}/releases/latest"
    result: dict[str, Any] = {
        "current": config.VERSION,
        "latest": None,
        "available": False,
        "url": f"https://github.com/{config.GITHUB_REPO}",
        "notes": "",
        "checkedAt": now,
    }
    try:
        async with httpx.AsyncClient(timeout=5.0) as client:
            response = await client.get(
                url, headers={"Accept": "application/vnd.github+json", "User-Agent": "shelf"}
            )
            if response.status_code == 404:
                # no published release yet; fall back to the main branch commit date
                response = await client.get(
                    f"https://api.github.com/repos/{config.GITHUB_REPO}/commits/main",
                    headers={"Accept": "application/vnd.github+json", "User-Agent": "shelf"},
                )
            response.raise_for_status()
            body = response.json() or {}
        if "tag_name" in body:
            latest = str(body.get("tag_name") or "").lstrip("v")
            result["latest"] = latest or None
            result["url"] = body.get("html_url") or result["url"]
            result["notes"] = str(body.get("body") or "")[:600]
            result["available"] = newer(result["latest"])
        elif isinstance(body, dict) and body.get("sha"):
            result["latest"] = config.VERSION
            result["commit"] = str(body.get("sha"))[:10]
    except Exception as exc:
        result["error"] = "Could not reach GitHub" if isinstance(exc, httpx.HTTPError) else str(exc)
    _cache.update(at=now, data=result)
    return dict(result)


async def apply() -> dict[str, Any]:
    """git pull --ff-only when the checkout is clean. Caller restarts the service."""
    repo = config.PROJECT_ROOT
    git = ["git", "-C", str(repo)]
    if not (repo / ".git").exists():
        return {"ok": False, "error": "Shelf is not running from a git checkout"}
    try:
        status = await asyncio.create_subprocess_exec(
            *git, "status", "--porcelain",
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL,
        )
        out, _ = await status.communicate()
        if out.strip():
            return {"ok": False, "error": "Local changes are present; commit or stash them first"}
        before = await asyncio.create_subprocess_exec(
            *git, "rev-parse", "HEAD",
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL,
        )
        old, _ = await before.communicate()
        pull = await asyncio.create_subprocess_exec(
            *git, "pull", "--ff-only",
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT,
        )
        output, _ = await pull.communicate()
        text = (output or b"").decode("utf-8", "replace").strip()
        if pull.returncode != 0:
            return {"ok": False, "error": text[-400:] or "git pull failed"}
        after = await asyncio.create_subprocess_exec(
            *git, "rev-parse", "HEAD",
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL,
        )
        new, _ = await after.communicate()
        updated = old != new
        _cache["data"] = None
        if updated:
            # a release can add packages; reinstall so the restart has them
            install = await asyncio.create_subprocess_exec(
                sys.executable, "-m", "pip", "install", "-q", str(repo),
                stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL,
            )
            await asyncio.wait_for(install.wait(), 900)
        return {"ok": True, "updated": updated, "output": text[-400:], "restart": updated}
    except Exception as exc:
        return {"ok": False, "error": str(exc)}


async def auto_update_loop(interval: float = 6 * 3600.0) -> None:
    """Check periodically; pull cleanly and exit so systemd starts the new code."""
    await asyncio.sleep(300)
    while True:
        try:
            from . import settings

            if settings.app_settings().get("autoUpdate", True):
                found = await check(force=False)
                if found.get("available"):
                    result = await apply()
                    if result.get("updated"):
                        await asyncio.sleep(1)
                        os._exit(0)
        except Exception:
            pass
        await asyncio.sleep(interval)
