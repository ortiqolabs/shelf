"""Read and write the aria2 settings the page is allowed to change."""

from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from . import config

# key in aria2.conf -> the JSON field the page uses
FIELDS = {
    "dir": "downloadDir",
    "max-concurrent-downloads": "maxConcurrent",
    "max-overall-download-limit": "maxDownloadLimit",
}

DEFAULT_MAX_CONCURRENT = 4


class SettingsError(ValueError):
    """A value that cannot be applied, with a message safe to show a person."""


def _read_lines() -> list[str]:
    try:
        return config.ARIA2_CONF.read_text().splitlines()
    except OSError:
        return []


APP_DEFAULTS = {
    "player": "vlc",
    "serverUrl": "",
    "autoUpdate": True,
}
PLAYERS = ("vlc", "inbuilt")


def app_settings() -> dict[str, Any]:
    """App-level settings, merged over defaults; a broken file reads as defaults."""
    values = dict(APP_DEFAULTS)
    try:
        data = json.loads(config.APP_SETTINGS.read_text())
    except (OSError, ValueError):
        data = {}
    if isinstance(data, dict):
        if data.get("player") in PLAYERS:
            values["player"] = data["player"]
        if isinstance(data.get("serverUrl"), str):
            values["serverUrl"] = data["serverUrl"]
        if isinstance(data.get("autoUpdate"), bool):
            values["autoUpdate"] = data["autoUpdate"]
    return values


def validate_app(payload: dict[str, Any]) -> dict[str, Any]:
    """Check app-level fields; return only the supplied ones."""
    updates: dict[str, Any] = {}
    if "player" in payload:
        if payload["player"] not in PLAYERS:
            raise SettingsError("Player must be VLC or inbuilt")
        updates["player"] = payload["player"]
    if "serverUrl" in payload:
        url = str(payload["serverUrl"] or "").strip()
        if url:
            # a bare IP, IPv6 literal or host:port is treated as http://
            if "://" not in url:
                url = "http://" + url
            url = url.rstrip("/")
            if len(url) > 300 or any(c.isspace() for c in url):
                raise SettingsError("Server URL cannot contain spaces or be too long")
            parsed = urlparse(url)
            if parsed.scheme not in ("http", "https") or not parsed.netloc:
                raise SettingsError("Server URL should be an http(s) address, IP or hostname")
            try:
                port = parsed.port
            except ValueError:
                raise SettingsError("Server URL has an invalid host or port") from None
            if not parsed.hostname or port == 0 or parsed.hostname.startswith(".") or parsed.hostname.endswith("."):
                raise SettingsError("Server URL has an invalid host or port")
            if ":" not in parsed.hostname and not re.fullmatch(r"[A-Za-z0-9._~-]+", parsed.hostname):
                raise SettingsError("Server URL has an invalid host or port")
            if parsed.username or parsed.password:
                raise SettingsError("Server URL cannot include a username or password")
            url = url[:300]
        updates["serverUrl"] = url
    if "autoUpdate" in payload:
        value = payload["autoUpdate"]
        if not isinstance(value, bool):
            raise SettingsError("Auto update must be on or off")
        updates["autoUpdate"] = value
    if not updates:
        raise SettingsError("Nothing to change")
    return updates


def save_app(updates: dict[str, Any]) -> dict[str, Any]:
    values = app_settings()
    values.update(updates)
    config.APP_SETTINGS.parent.mkdir(parents=True, exist_ok=True)
    tmp = config.APP_SETTINGS.with_suffix(".tmp")
    tmp.write_text(json.dumps(values, indent=2))
    os.chmod(tmp, 0o600)
    tmp.replace(config.APP_SETTINGS)
    return values


def current() -> dict[str, Any]:
    values = {key: config.conf_value(key) for key in FIELDS}
    return {
        "downloadDir": values["dir"] or config.DOWNLOAD_DIR,
        "maxConcurrent": int(values["max-concurrent-downloads"] or DEFAULT_MAX_CONCURRENT),
        "maxDownloadLimit": values["max-overall-download-limit"] or "0",
        "configPath": str(config.ARIA2_CONF),
        **app_settings(),
        "version": config.VERSION,
    }


def parse_limit(raw: str | int) -> str:
    """Normalise a speed limit to what aria2 accepts: 0, 500K, 5M, 1G."""
    if isinstance(raw, int):
        raw = str(raw)
    text = str(raw).strip().upper()
    if text in ("", "0", "UNLIMITED"):
        return "0"
    match = re.fullmatch(r"(\d+(?:\.\d+)?)\s*([KMG]?)", text)
    if not match:
        raise SettingsError("Speed limit should look like 0, 500K or 5M")
    number, unit = match.groups()
    if float(number) <= 0:
        return "0"
    if float(number) > 1024:
        raise SettingsError("Speed limit is too large")
    return f"{number}{unit}"


def validate_dir(raw: str) -> str:
    text = (raw or "").strip()
    if not text:
        raise SettingsError("Download folder cannot be empty")
    path = Path(os.path.expanduser(text))
    if not path.is_absolute():
        raise SettingsError("Use an absolute path, for example /media/Movies_and_Shows")
    if ".." in path.parts:
        raise SettingsError("The path cannot contain ..")
    if path.exists() and not path.is_dir():
        raise SettingsError("That path exists and is not a folder")
    if path.exists() and not os.access(path, os.W_OK):
        raise SettingsError("That folder is not writable by the service user")
    return str(path)


def validate(payload: dict[str, Any]) -> dict[str, str]:
    """Return the aria2.conf updates, or raise SettingsError."""
    updates: dict[str, str] = {}

    if "downloadDir" in payload:
        updates["dir"] = validate_dir(payload["downloadDir"])

    if "maxConcurrent" in payload:
        try:
            value = int(payload["maxConcurrent"])
        except (TypeError, ValueError):
            raise SettingsError("Concurrent downloads must be a number") from None
        if not 1 <= value <= 16:
            raise SettingsError("Concurrent downloads must be between 1 and 16")
        updates["max-concurrent-downloads"] = str(value)

    if "maxDownloadLimit" in payload:
        updates["max-overall-download-limit"] = parse_limit(payload["maxDownloadLimit"])

    if not updates:
        raise SettingsError("Nothing to change")
    return updates


def write(updates: dict[str, str]) -> None:
    """Rewrite only the changed keys, keeping every comment and unknown line."""
    lines = _read_lines()
    seen: set[str] = set()
    result: list[str] = []
    for line in lines:
        key = line.split("=", 1)[0].strip() if "=" in line else None
        if key in updates and not line.startswith("#"):
            result.append(f"{key}={updates[key]}")
            seen.add(key)
        else:
            result.append(line)
    for key, value in updates.items():
        if key not in seen:
            result.append(f"{key}={value}")

    config.ARIA2_CONF.parent.mkdir(parents=True, exist_ok=True)
    config.ARIA2_CONF.write_text("\n".join(result).rstrip("\n") + "\n")


async def apply(aria2, updates: dict[str, str]) -> None:
    """Make the change live without restarting the daemon."""
    payload = {key: value for key, value in updates.items()}
    if "dir" in payload:
        Path(payload["dir"]).mkdir(parents=True, exist_ok=True)
    result = await aria2.call("aria2.changeGlobalOption", [payload])
    if isinstance(result, dict) and result.get("message"):
        raise SettingsError(result["message"])


async def save(aria2, payload: dict[str, Any]) -> dict[str, Any]:
    updates = validate(payload)
    await apply(aria2, updates)
    write(updates)
    return current()
