"""Everything that comes from the environment: paths, secrets, timers."""

from __future__ import annotations

import os
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
STATIC_DIR = PROJECT_ROOT / "static"
VERSION = "2.0.0"
GITHUB_REPO = os.environ.get("SHELF_GITHUB_REPO", "ortiqolabs/shelf")

# app-level settings (player, server URL, auto update) and profile state
APP_SETTINGS = Path(
    os.environ.get("SHELF_SETTINGS_FILE", Path.home() / ".config" / "shelf" / "settings.json")
)
PROFILES_FILE = Path(
    os.environ.get("SHELF_PROFILES_FILE", Path.home() / ".config" / "shelf" / "profiles.json")
)

ARIA2_CONF = Path(
    os.environ.get("SHELF_ARIA2_CONF", Path.home() / ".config" / "aria2" / "aria2.conf")
)
ARIA2_RPC = os.environ.get("SHELF_ARIA2_RPC", "http://127.0.0.1:6800/jsonrpc")

# the qBittorrent bridge stays off unless all three are set
QB_URL = os.environ.get("SHELF_QB_URL", "")
QB_USER = os.environ.get("SHELF_QB_USER", "")
QB_PASS = os.environ.get("SHELF_QB_PASS", "")

# the service exits after this long without a request or an open event stream
IDLE_SECONDS = int(os.environ.get("SHELF_IDLE_SECONDS", "900"))

# an access token gates every request; empty means the page stays open
TOKEN = os.environ.get("SHELF_TOKEN", "")


def conf_value(key: str, default: str = "") -> str:
    """Read a single key from aria2.conf, tolerating a missing file."""
    try:
        with ARIA2_CONF.open() as fh:
            for line in fh:
                if line.startswith(f"{key}="):
                    return line.split("=", 1)[1].strip()
    except OSError:
        pass
    return default


RPC_SECRET = conf_value("rpc-secret")
DOWNLOAD_DIR = conf_value("dir", str(Path.home()))
