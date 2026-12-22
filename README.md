# Shelf

**A download station for a home server.** One page for aria2 and qBittorrent,
one live queue, one guided installer. It sleeps when nobody is looking, so it
costs nothing between visits.

[![tests](https://img.shields.io/badge/tests-65%20passing-brightgreen?style=flat-square)](tests)
[![python](https://img.shields.io/badge/python-3.11%2B-blue?style=flat-square)](pyproject.toml)
[![backend](https://img.shields.io/badge/backend-FastAPI-009688?style=flat-square)](https://fastapi.tiangolo.com)
[![platform](https://img.shields.io/badge/platform-Raspberry%20Pi%20%7C%20Linux-lightgrey?style=flat-square)](#requirements)
[![status](https://img.shields.io/badge/status-active-brightgreen?style=flat-square)](https://github.com/ortiqolabs/shelf/commits/main)
[![stars](https://img.shields.io/github/stars/ortiqolabs/shelf?style=flat-square)](https://github.com/ortiqolabs/shelf/stargazers)

![Shelf on desktop](docs/screenshots/desktop.png)

## Contents

- [Features](#features)
- [Quick start](#quick-start)
- [Screenshots](#screenshots)
- [Architecture](#architecture)
- [Configuration](#configuration)
- [API](#api)
- [Stremio addon](#stremio-addon)
- [Development](#development)
- [Security](#security)
- [Design](#design)
- [Licence](#licence)

## Features

| | |
|---|---|
| **One queue** | aria2 and qBittorrent transfers in a single list, merged server-side |
| **Optional auth** | `SHELF_TOKEN` gates the page; off by default |
| **Paste anything** | Magnets, torrent URLs and plain HTTP links, split automatically |
| **Live updates** | Server-sent events, one snapshot per second, no polling |
| **Real controls** | Pause, resume, stop and delete, with file cleanup inside the download folder only |
| **Settings page** | Download folder, concurrency and speed limit, applied live and persisted |
| **Retry failed transfers** | One button re-adds the original link on either engine |
| **Free-space guard** | Remaining disk shown quietly, amber when it runs low |
| **Installable** | Web manifest and icons, so it adds to a phone home screen |
| **Library** | Home banner, Continue Watching, Recently Added, All, Movies and Shows grids, auto-grouped show folders with seasons and episodes, TMDB + Rotten Tomatoes metadata |
| **TV first** | Left sidebar, card grid, top search using the TV keyboard/voice, D-pad focus navigation |
| **Profiles & tracking** | Netflix-style profile picker with fun generated avatars, Continue Watching, Watch List and watched state |
| **VLC or inbuilt** | Play hands the raw stream to VLC (desktop `vlc://`, Android/TV intent, `.m3u` fallback) or the inbuilt player |
| **Settings** | Server URL, default player, auto-update from GitHub, download limits, notifications |
| **HTTPS** | Optional Caddy setup with automatic Let's Encrypt certificates; clients trust it with no certificate install |
| **Costs nothing idle** | systemd socket activation; the process exits after 15 idle minutes |
| **Optional Samba** | A read-only share of the download folder, firewall opened when needed |
| **Optional addon** | The same library as a Stremio catalogue on port 7020 |
| **No build step** | Vanilla JS and CSS, self-hosted fonts, zero runtime CDN calls |

## Quick start

On the server, inside the repository:

```bash
sudo ./shelf.sh
```

With a terminal attached, setup asks four questions with safe defaults and shows
a summary before changing anything:

```
Shelf setup  press Enter to accept the default in brackets

  Download folder [/media/Movies_and_Shows]:
  Page port [5000]:
  Share the download folder over Samba (y/n) [y]:
  Install the Stremio addon (y/n) [n]:
  Open firewall ports (y/n) [y]:
```

It then installs aria2 and Python, builds the environment, writes
`~/.config/aria2/aria2.conf`, installs the systemd units, creates the Samba
share, optionally installs the Stremio addon, and opens the firewall when one is
active.

```bash
./shelf.sh --status             # what is running and where
./shelf.sh --start | --stop | --restart
./shelf.sh --logs [--follow]
sudo ./shelf.sh --update        # pull, then re-run setup non-interactively
sudo ./shelf.sh --uninstall     # units and share, keeps files and data
```

### Scripted installs

Any explicit option skips the questions; `--yes` accepts every default.

```bash
sudo ./shelf.sh --yes
sudo ./shelf.sh --with-stremio --dir /srv/media --name Media --write --no-firewall
```

| Option | Meaning |
|---|---|
| `--dir PATH` | download folder |
| `--share PATH`, `--name NAME`, `--write` | Samba share, name and write access |
| `--with-stremio`, `--addon-port`, `--tmdb-key` | install the Stremio addon |
| `--port`, `--idle SECONDS` | page port, idle timeout |
| `--no-samba`, `--no-stremio`, `--no-firewall` | skip a step |
| `--dry-run` | print actions, change nothing |

### Requirements

Linux with systemd, Python 3.11+, aria2, and about 150 MB of disk for the venv.
Tested on Raspberry Pi OS 12 (aarch64) and Arch (x86-64).

## Library & profiles

`/theater` is the main surface over the same files:

- Sidebar is just **Home, Movies, Shows, Watch List, Downloads, Settings**.
  **Home** has a sliding featured banner plus Continue Watching, Recently Added
  and Watch List rails. **Movies** and **Shows** show only those. Shows live in
  their own folders; episodes (`S01E02`, `1x02`, `Season 1` subfolders) are
  detected automatically and grouped into seasons. Trailers, samples and extras
  folders are ignored so they never appear as duplicate titles.
- On first open, create a profile with a name and one of eight generated
  avatars. Every profile has its own **Continue Watching** progress, **Watch List**
  and watched state. Switch profiles from the bottom of the sidebar.
- The top search box is a native input, so Android TV / Google TV keyboards
  handle typing and voice search; no custom on-screen keyboard is drawn.
- Arrow keys move focus between sidebar items, cards, episodes and controls for
  TV remotes.

- **Default player is VLC.** Pressing Play opens `vlc://<stream>` (or an Android
  `intent://` URL for VLC on TV), with a `.m3u` playlist fallback and a one-click
  "Play in browser" option. Change the default to the inbuilt player in
  Settings.
- Everything is copy-only. Files are served directly with byte ranges; MKV is
  remuxed to HLS with `ffmpeg -c copy` at 1.2× realtime, no transcode, so the
  bitrate and resolution are untouched. The inbuilt player saves your position
  every five seconds and on pause/close so Continue Watching resumes exactly
  where you stopped.
- **Default tracks:** English audio + English subtitles for English and all
  other-language titles, Hindi audio + English subtitles for Hindi titles, and
  Marathi audio + English subtitles for Marathi movies (falls back to the first
  audio track if the preferred language is missing).
- Ratings show **Rotten Tomatoes** (scraped from RT search, or OMDb when a key is
  configured) with TMDB as fallback; IMDb is no longer shown.
- Seeking an HLS item restarts the copy at the target second and offsets the
  timeline, which is why it is instant instead of waiting for a full remux.
- HEVC/H.265 needs a decoder the browser may not have (Chromium on Linux does
  not). The player detects that and offers the direct stream for Stremio, VLC or
  mpv instead of buffering forever. H.264 plays in the page, including 4K.
- Metadata comes from TMDB when a key is configured; otherwise generated SVG
  posters keep the rails readable.

## HTTPS with Let's Encrypt

```bash
sudo ./shelf.sh --with-stremio --domain shelf.example.com --email you@example.com
```

`--domain` installs Caddy, writes `/etc/caddy/shelf.caddy` and reverse-proxies
Shelf on `https://shelf.example.com` and the addon on
`https://addon.shelf.example.com`. Caddy obtains and renews Let's Encrypt
certificates automatically, so phones, TVs and Stremio clients trust the
connection with no certificate install. Point DNS for both names at the host and
allow TCP 80 and 443. Without a public domain, keep HTTP on the LAN or over
NordVPN Meshnet and set the reachable IP/hostname in Settings or the addon's
`/configure` page.

## Security

- Optional `SHELF_TOKEN` gates every page and API call behind a cookie or
  `X-Shelf-Token` header (media URLs accept `?token=` for VLC). Cookies are
  `HttpOnly`, `SameSite=Lax` and `Secure` behind HTTPS.
- Strict CSP, `nosniff`, frame denial, referrer policy and HSTS behind HTTPS on
  every response; cross-origin state-changing requests are rejected.
- Downloads accept only `magnet:`, `http://` and `https://` links; delete and
  path lookups stay inside the configured download folder; symlink escapes are
  hidden.
- The artwork proxy only fetches `https://image.tmdb.org` and
  `https://images.metahub.space` with redirects disabled, and caches images on
  disk. Thumbnail frames are generated with argument-safe `ffmpeg` calls.
- Stremio download-request links are HMAC-signed and time-limited; the addon
  resolves and adds only validated magnet URIs. HTML pages escape all dynamic
  values and set CSP / frame / MIME-sniffing headers. Addon POST actions check
  the request origin and are rate limited.
- Config, profile and probe cache files are written atomically with `0600`.
- Updates fast-forward only a clean git checkout (`git pull --ff-only`); set
  `SHELF_AUTO_UPDATE=0` or turn off Auto update in Settings to disable.

## Updates

Settings → Updates shows the installed version, checks GitHub releases and can
apply an update. Auto update is on by default: the service checks periodically
and fast-forwards a clean checkout, then exits so systemd restarts the new code
on the next request. `sudo ./shelf.sh --update` does the same from a shell.

## Screenshots

| Queue | Phone |
|---|---|
| ![Desktop](docs/screenshots/desktop.png) | ![Phone](docs/screenshots/phone.png) |

Generated by `tools/screenshots.py`, which answers `/api/*` with invented demo
data, so a real library never appears in the repository.

## Performance

- Library responses are cached until files change; ffprobe output is cached in
  memory and on disk; metadata lookups run once per title and are persisted.
- TMDB/Cinemeta artwork is proxied and disk-cached; cards without artwork get a
  cached 480px video frame; files are streamed in 1 MiB chunks with range, ETag
  and cache headers.
- JSON payloads are gzip-compressed, static assets are long-cached, HLS stays
  copy-only and existing sessions are reused with a longer idle TTL. Raise
  `SHELF_MAX_SESSIONS` (default 3) if you need more simultaneous inbuilt HLS
  players; VLC/Stremio direct streams have no session cap.
- `shelf.sh` tunes aria2 for throughput: 64M disk cache, 16 connections/split,
  more BitTorrent peers and no seeding.

## Architecture

```
shelf/
  web.py          routes, event stream, idle watchdog
  qbittorrent.py  optional qBittorrent client, merged into the same queue
  aria2.py        JSON-RPC client, transfer shaping, safe deletes
  settings.py     validation and persistence for the settings page
  config.py       paths, aria2 secret, timers
static/           page, settings page, fonts, wallpaper
stremio-addon/    optional Stremio catalogue addon
tests/            shaping, API, settings and qBittorrent tests
shelf.sh          install, start, stop, status, logs, uninstall
docs/             screenshots
```

Transfers carry a `source` field (`aria2` or `qbittorrent`); qBittorrent ids
are namespaced `qb:<hash>`. Without qBittorrent environment variables the bridge
is inert and the page behaves exactly as an aria2 front end.

```mermaid
flowchart LR
    B[Browser] -- SSE --> W[shelf.web]
    W --> A[aria2 RPC]
    W --> Q[qBittorrent WebUI]
    A --> D[(Download folder)]
    Q --> D
    D -- optional --> S[Samba share]
    D -- optional --> T[Stremio addon]
```

## Configuration

| Variable | Default | Meaning |
|---|---|---|
| `SHELF_QB_URL` | unset | qBittorrent WebUI, enables the bridge when set |
| `SHELF_QB_USER` | unset | qBittorrent username |
| `SHELF_QB_PASS` | unset | qBittorrent password |
| `SHELF_IDLE_SECONDS` | `900` | idle time before the page process exits |
| `SHELF_ARIA2_CONF` | `~/.config/aria2/aria2.conf` | aria2 configuration |
| `SHELF_ARIA2_RPC` | `http://127.0.0.1:6800/jsonrpc` | aria2 RPC endpoint |
| `SHELF_TOKEN` | unset | auth token for the page; unset or empty turns auth off |
| `SHELF_OMDB_KEY` | unset | OMDb key for Rotten Tomatoes scores; stored in `~/.config/shelf/omdb.env` as `OMDB_API_KEY=...` |

Secrets live in `.env` beside the repository, which git ignores. `shelf.sh`
creates it only when missing and never overwrites it.

### Auth token

`SHELF_TOKEN` is a shared secret for the page. When it is set, requests to the
page must carry the same token. Leave it unset or empty and the page behaves as
before: no token, open to the LAN. Pass it in the environment or in `.env`
beside the repository:

```bash
SHELF_TOKEN=... sudo ./shelf.sh --setup
```

The value is never printed by `shelf.sh`, and `.env` is git-ignored.

## API

| Method | Path | Purpose |
|---|---|---|
| `GET` | `/api/state` | snapshot with summary, source and qBittorrent health |
| `GET` | `/api/events` | server-sent events, one per second |
| `POST` | `/api/add` | `{"url": "..."}`, spaces split into several links |
| `POST` | `/api/action` | `{"gid": "...", "action": "pause\|resume\|cancel\|delete\|remove"}` |
| `POST` | `/api/all/pause` `/api/all/resume` | every engine at once |
| `GET` `PUT` | `/api/settings` | read or change folder, concurrency, speed limit |

`cancel` and `delete` stop the transfer and remove its files. `remove` clears a
finished entry and deletes leftovers only when the entry had failed.

## Stremio addon

Open the addon's `/configure` page (or Stremio's configure button) to set:

- **Server URL** — the address clients use, including a NordVPN Meshnet IP or
  HTTPS domain, so a changed IP only needs updating once here.
- **Connection status** — live "Connected · N movies · M series" or "Not
  connected" pill with a Test connection button.
- **Default player** — inbuilt (Stremio's own player, the default) or VLC; controls whether the VLC stream or the
  direct stream is listed first.
- **Auto update** and **Check for updates / Update now** — pulls GitHub releases.

Searching the Shelf catalog now also returns movies from Cinemeta that are not
in the shelf yet, marked "Start download". Opening one shows a **Start download**
stream card; clicking it opens a signed download request page that resolves a
source via `SHELF_RESOLVER` (default Torrentio), adds it to aria2 and shows live
progress with a completion notification. Downloads hidden while in flight appear
in the catalog as soon as they finish. Set `SHELF_RESOLVER` to point at another
resolver or leave the default.


`stremio-addon/` turns the library into a Stremio catalogue. Install it with the
guided setup or `sudo ./shelf.sh --with-stremio`. Add
`http://<host>:7020/manifest.json` inside Stremio.

It reads the download folder directly, keeps no second copy of the library,
accepts an optional TMDB key for posters (`--tmdb-key`, stored in
`~/.config/shelf/tmdb.env`), and sleeps on its own idle timer.

### Row order

Stremio builds the board from the addon array stored in your account, in that
order; installs append, and no manifest field changes it. To put Shelf directly
under Continue Watching, rewrite that order once:

```bash
STREMIO_AUTH_KEY=... ./shelf.sh --stremio-first --dry-run
STREMIO_AUTH_KEY=... ./shelf.sh --stremio-first
```

The same thing without the wrapper:

```bash
STREMIO_AUTH_KEY=... python3 tools/stremio-priority.py
```

The key is your Stremio account key, sent only to `api.strem.io`. The script
moves Shelf to index 0, keeps every other addon in place, and reads the
collection back to confirm the change stuck.

## Development

```bash
python3 -m venv .venv
.venv/bin/pip install -e '.[dev]'
.venv/bin/python -m shelf     # http://127.0.0.1:5000
.venv/bin/pytest              # 65 tests
```

The addon has a standalone check for its partial-download rule:

```bash
python3 stremio-addon/tests/test_partial.py
```

## Security

The page and the addon have no login and are meant for a trusted LAN. The aria2
RPC binds to loopback. Deletion is refused for any path outside the configured
download folder. If the page must leave the LAN, put an authenticating reverse
proxy in front of it; there is no TLS built in.

## Design

The visual direction lives in [DESIGN.md](DESIGN.md): graphite control room,
amber signal, frosted glass over a starfield photograph, Google Sans text, icons
instead of status words, and CSS-only shooting stars that respect
`prefers-reduced-motion`.

## Licence

No licence is granted for redistribution. Google Sans is proprietary: the
woff2 files are **not** stored in this repository, `shelf.sh` fetches them from
Google's font CDN on first setup for private use. Everything else here was
written for this project.
