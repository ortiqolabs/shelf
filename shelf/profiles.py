"""Viewing profiles, per-profile progress and watchlist, persisted as JSON."""

from __future__ import annotations

import json
import math
import os
import re
import secrets
import time
from typing import Any

from . import config

AVATARS = ("fox", "panda", "cat", "robot", "alien", "ghost", "bear", "rocket")
MAX_PROFILES = 8
MAX_NAME = 24
ITEM_ID = re.compile(r"^[0-9a-f]{16}$")


class ProfileError(ValueError):
    """A user-safe problem with a profile request."""


def _empty() -> dict[str, Any]:
    return {"profiles": [], "state": {}}


def _load() -> dict[str, Any]:
    try:
        data = json.loads(config.PROFILES_FILE.read_text())
    except (OSError, ValueError):
        return _empty()
    if not isinstance(data, dict):
        return _empty()
    profiles = data.get("profiles")
    state = data.get("state")
    if not isinstance(profiles, list) or not isinstance(state, dict):
        return _empty()
    clean = []
    for profile in profiles:
        if not isinstance(profile, dict) or not isinstance(profile.get("id"), str):
            continue
        clean.append({
            "id": profile["id"],
            "name": str(profile.get("name") or "Viewer")[:MAX_NAME],
            "avatar": profile.get("avatar") if profile.get("avatar") in AVATARS else AVATARS[0],
            "created": float(profile.get("created") or time.time()),
        })
    return {"profiles": clean, "state": state}


def _save(data: dict[str, Any]) -> None:
    config.PROFILES_FILE.parent.mkdir(parents=True, exist_ok=True)
    tmp = config.PROFILES_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=1))
    os.chmod(tmp, 0o600)
    tmp.replace(config.PROFILES_FILE)


def _clean_name(raw: Any) -> str:
    name = re.sub(r"\s+", " ", str(raw or "")).strip()
    if not name:
        raise ProfileError("Profile name cannot be empty")
    if len(name) > MAX_NAME:
        raise ProfileError(f"Profile name is limited to {MAX_NAME} characters")
    return name


def list_profiles() -> list[dict[str, Any]]:
    return _load()["profiles"]


def get(profile_id: str) -> dict[str, Any]:
    for profile in list_profiles():
        if profile["id"] == profile_id:
            return profile
    raise ProfileError("No such profile")


def create(name: Any, avatar: Any = None) -> dict[str, Any]:
    data = _load()
    if len(data["profiles"]) >= MAX_PROFILES:
        raise ProfileError(f"Shelf supports up to {MAX_PROFILES} profiles")
    if avatar not in AVATARS:
        raise ProfileError("Pick one of the avatars")
    profile = {
        "id": secrets.token_hex(4),
        "name": _clean_name(name),
        "avatar": avatar,
        "created": time.time(),
    }
    data["profiles"].append(profile)
    data["state"].setdefault(profile["id"], {})
    _save(data)
    return profile


def update(profile_id: str, name: Any = None, avatar: Any = None) -> dict[str, Any]:
    data = _load()
    for profile in data["profiles"]:
        if profile["id"] != profile_id:
            continue
        if name is not None:
            profile["name"] = _clean_name(name)
        if avatar is not None:
            if avatar not in AVATARS:
                raise ProfileError("Pick one of the avatars")
            profile["avatar"] = avatar
        _save(data)
        return profile
    raise ProfileError("No such profile")


def delete(profile_id: str) -> None:
    data = _load()
    before = len(data["profiles"])
    data["profiles"] = [p for p in data["profiles"] if p["id"] != profile_id]
    if len(data["profiles"]) == before:
        raise ProfileError("No such profile")
    data["state"].pop(profile_id, None)
    _save(data)


def _profile_state(data: dict[str, Any], profile_id: str) -> dict[str, Any]:
    if not any(p["id"] == profile_id for p in data["profiles"]):
        raise ProfileError("No such profile")
    state = data["state"].setdefault(profile_id, {})
    if not isinstance(state.get("progress"), dict):
        state["progress"] = {}
    if not isinstance(state.get("list"), list):
        state["list"] = []
    if not isinstance(state.get("watched"), dict):
        state["watched"] = {}
    return state


def state(profile_id: str) -> dict[str, Any]:
    data = _load()
    return _profile_state(data, profile_id)


def set_progress(profile_id: str, item_id: str, position: Any, duration: Any) -> dict[str, Any]:
    if not ITEM_ID.fullmatch(item_id):
        raise ProfileError("Unknown item")
    try:
        pos = float(position)
        dur = float(duration)
    except (TypeError, ValueError):
        raise ProfileError("Position and duration must be numbers") from None
    if not (math.isfinite(pos) and math.isfinite(dur)):
        raise ProfileError("Position and duration must be finite numbers")
    pos = max(0.0, min(pos, 86400.0 * 31))
    dur = max(0.0, min(dur, 86400.0 * 31))
    data = _load()
    st = _profile_state(data, profile_id)
    now = time.time()
    ratio = pos / dur if dur > 0 else 0.0
    if dur > 0 and ratio >= 0.95:
        st["progress"].pop(item_id, None)
        st["watched"][item_id] = now
    elif pos < 5 and ratio < 0.02:
        st["progress"].pop(item_id, None)
    else:
        st["watched"].pop(item_id, None)
        st["progress"][item_id] = {
            "position": round(pos, 2),
            "duration": round(dur, 2) if dur > 0 else 0.0,
            "updated": now,
        }
    _save(data)
    return st


def clear_progress(profile_id: str, item_id: str) -> dict[str, Any]:
    if not ITEM_ID.fullmatch(item_id):
        raise ProfileError("Unknown item")
    data = _load()
    st = _profile_state(data, profile_id)
    st["progress"].pop(item_id, None)
    _save(data)
    return st


def mark_watched(profile_id: str, item_id: str, watched: bool = True) -> dict[str, Any]:
    if not ITEM_ID.fullmatch(item_id):
        raise ProfileError("Unknown item")
    data = _load()
    st = _profile_state(data, profile_id)
    st["progress"].pop(item_id, None)
    if watched:
        st["watched"][item_id] = time.time()
    else:
        st["watched"].pop(item_id, None)
    _save(data)
    return st


def list_add(profile_id: str, item_id: str) -> dict[str, Any]:
    if not ITEM_ID.fullmatch(item_id):
        raise ProfileError("Unknown item")
    data = _load()
    st = _profile_state(data, profile_id)
    if item_id in st["list"]:
        st["list"].remove(item_id)
    st["list"].insert(0, item_id)
    st["list"] = st["list"][:500]
    _save(data)
    return st


def list_remove(profile_id: str, item_id: str) -> dict[str, Any]:
    if not ITEM_ID.fullmatch(item_id):
        raise ProfileError("Unknown item")
    data = _load()
    st = _profile_state(data, profile_id)
    if item_id in st["list"]:
        st["list"].remove(item_id)
        _save(data)
    return st


# ------------------------------------------------------------------ avatars

_PALETTES = {
    "fox": ("#f0a83c", "#c56a28", "#2a1b12"),
    "panda": ("#e9ecef", "#3a3d44", "#14161a"),
    "cat": ("#b48cf2", "#6f4bb0", "#20162e"),
    "robot": ("#6cc5e8", "#2d7d9c", "#0f232c"),
    "alien": ("#8bd98d", "#3f8f55", "#10240f"),
    "ghost": ("#d9d4ff", "#8981c9", "#1c1830"),
    "bear": ("#d6a06b", "#8e5a33", "#291810"),
    "rocket": ("#f58b7a", "#b54b45", "#2f1214"),
}


def _ears(avatar: str, fill: str) -> str:
    if avatar == "fox":
        return (f'<path d="M92 104 76 46l58 30z" fill="{fill}"/>'
                f'<path d="M308 104 324 46l-58 30z" fill="{fill}"/>')
    if avatar == "cat":
        return (f'<path d="M98 112 86 52l58 36z" fill="{fill}"/>'
                f'<path d="M302 112 314 52l-58 36z" fill="{fill}"/>')
    if avatar == "panda" or avatar == "bear":
        return (f'<circle cx="98" cy="92" r="38" fill="{fill}"/>'
                f'<circle cx="302" cy="92" r="38" fill="{fill}"/>')
    if avatar == "alien":
        return (f'<path d="M170 70 150 28l42 30zM230 70l20-42-42 30z" fill="{fill}"/>')
    if avatar == "robot":
        return (f'<rect x="150" y="28" width="100" height="26" rx="8" fill="{fill}"/>'
                f'<line x1="200" y1="28" x2="200" y2="58" stroke="{fill}" stroke-width="10"/>'
                f'<circle cx="200" cy="24" r="12" fill="{fill}"/>')
    if avatar == "ghost":
        return ""
    return ""


def _face(avatar: str, dark: str, light: str) -> str:
    eyes = (f'<circle cx="156" cy="182" r="18" fill="{dark}"/>'
            f'<circle cx="244" cy="182" r="18" fill="{dark}"/>'
            f'<circle cx="162" cy="176" r="5" fill="#fff"/>'
            f'<circle cx="250" cy="176" r="5" fill="#fff"/>')
    if avatar == "robot":
        eyes = (f'<rect x="118" y="158" width="164" height="66" rx="22" fill="{dark}"/>'
                f'<circle cx="164" cy="191" r="17" fill="{light}"/>'
                f'<circle cx="236" cy="191" r="17" fill="{light}"/>'
                f'<rect x="168" y="248" width="64" height="12" rx="6" fill="{dark}"/>')
    elif avatar == "alien":
        eyes = (f'<ellipse cx="158" cy="188" rx="22" ry="34" fill="{dark}" transform="rotate(-14 158 188)"/>'
                f'<ellipse cx="242" cy="188" rx="22" ry="34" fill="{dark}" transform="rotate(14 242 188)"/>'
                f'<circle cx="152" cy="176" r="6" fill="#fff"/>'
                f'<circle cx="236" cy="176" r="6" fill="#fff"/>'
                f'<path d="M178 262q22 18 44 0" fill="none" stroke="{dark}" stroke-width="8" stroke-linecap="round"/>')
    elif avatar == "ghost":
        eyes = (f'<ellipse cx="160" cy="180" rx="14" ry="22" fill="{dark}"/>'
                f'<ellipse cx="240" cy="180" rx="14" ry="22" fill="{dark}"/>'
                f'<ellipse cx="200" cy="238" rx="18" ry="24" fill="{dark}"/>')
    elif avatar == "rocket":
        eyes = (f'<circle cx="200" cy="176" r="38" fill="{dark}"/>'
                f'<circle cx="200" cy="176" r="28" fill="{light}"/>'
                f'<path d="M160 254q40 34 80 0" fill="none" stroke="{dark}" stroke-width="10" stroke-linecap="round"/>')
    elif avatar in ("panda", "bear"):
        if avatar == "panda":
            eyes = (f'<ellipse cx="150" cy="180" rx="26" ry="32" fill="{dark}"/>'
                    f'<ellipse cx="250" cy="180" rx="26" ry="32" fill="{dark}"/>'
                    f'<circle cx="156" cy="176" r="8" fill="#fff"/>'
                    f'<circle cx="244" cy="176" r="8" fill="#fff"/>')
        eyes += f'<ellipse cx="200" cy="224" rx="26" ry="18" fill="{dark}"/>'
        eyes += f'<path d="M180 258q20 14 40 0" fill="none" stroke="{dark}" stroke-width="8" stroke-linecap="round"/>'
    else:
        eyes += f'<path d="M176 236q24 22 48 0" fill="none" stroke="{dark}" stroke-width="9" stroke-linecap="round"/>'
    return eyes


def avatar_svg(avatar: str) -> str | None:
    """A friendly flat avatar for each preset name."""
    if avatar not in _PALETTES:
        return None
    base, deep, dark = _PALETTES[avatar]
    parts = [
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 400 400" role="img" aria-label="{avatar} avatar">',
        f'<rect width="400" height="400" rx="88" fill="{deep}"/>',
        f'<circle cx="200" cy="214" r="128" fill="{base}"/>',
        _ears(avatar, base),
    ]
    if avatar == "ghost":
        parts.append(f'<path d="M72 214a128 128 0 0 1 256 0v126l-32-24-32 24-32-24-32 24-32-24-32 24-32-24-32 24z" fill="{base}"/>')
    if avatar == "rocket":
        parts.append(f'<path d="M84 330q116 36 232 0l-40 44H124z" fill="{base}" opacity=".85"/>')
    parts.append(_face(avatar, dark, "#fff"))
    parts.append('</svg>')
    return "".join(parts)
