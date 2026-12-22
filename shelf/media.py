"""Theater: browse and stream the video files already in the download folder.

Everything here copies. Nothing transcodes, because this runs on a Pi.
"""

from __future__ import annotations

import asyncio
import atexit
import hashlib
import html as html_mod
import json
import mimetypes
import os
import re
import secrets
import shutil
import time
import xml.sax.saxutils as xml
from pathlib import Path
from typing import Any, AsyncIterator, Iterator
from urllib.parse import quote, urlparse

import httpx
from fastapi import HTTPException, Request, Response
from fastapi.responses import FileResponse, StreamingResponse

from . import settings

VIDEO_EXT = {"mp4", "mkv", "avi", "mov", "m4v", "webm", "ts", "mpg", "mpeg"}
PLAYABLE_CONTAINERS = {"mp4", "m4v", "webm"}
PLAYABLE_CODECS = {"h264", "vp8", "vp9", "av1"}

CONTENT_TYPES = {
    "mp4": "video/mp4",
    "m4v": "video/mp4",
    "mkv": "video/x-matroska",
    "webm": "video/webm",
    "avi": "video/x-msvideo",
    "mov": "video/quicktime",
    "ts": "video/mp2t",
    "mpg": "video/mpeg",
    "mpeg": "video/mpeg",
}

EPISODE = re.compile(r"[sS]\d{1,2}[ ._-]?[eE]\d{1,3}")
EPISODE_PATTERNS = (
    re.compile(r"[sS](\d{1,2})[ ._-]?[eE](\d{1,3})"),
    re.compile(r"(?<!\d)(\d{1,2})[xX](\d{1,3})(?!\d)"),
    re.compile(r"\bseason[ ._-]?(\d{1,2})[ ._-]?(?:episode|ep)[ ._-]?(\d{1,3})\b", re.I),
)
SEASON_DIR = re.compile(r"^(season[ ._-]?\d{1,2}|s\d{1,2}|specials?)$", re.I)
EXTRAS_DIR = re.compile(
    r"^(trailers?|extras?|featurettes?|behind[ ._-]?the[ ._-]?scenes|samples?|bonus|"
    r"deleted[ ._-]?scenes|interviews?|other)$",
    re.I,
)
EXTRAS_FILE = re.compile(r"(?:^|[ ._-])(?:trailers?|samples?)$", re.I)
YEAR = re.compile(r"(19|20)\d{2}")
# the same junk the Stremio addon drops; both read the same file names
JUNK = re.compile(
    r"\b(2160p|1080p|720p|480p|4k|uhd|web[- ]?dl|webrip|hdtv|bluray|brrip|dvdrip|hdrip|"
    r"x264|x265|h264|h265|hevc|aac|ddp?5[. ]?1|dts|10bit|hdr|sdr|proper|repack|"
    r"amzn|nf|zee5|hdhub4u|9xmovies|xbet|esub|multi|dual audio|"
    r"esubs?|msub|subbed|dubbed|remux|atmos|truehd|eac3|ac3|opus|flac|xvid|divx|av1|"
    r"extended|uncut|hq|fullhd|full hd|hd|web|dl|5[. ]?1|7[. ]?1|2[. ]?0)\b",
    re.I,
)
SITE = re.compile(
    r"(www\.[\w-]+(?:\.[\w-]+)+|[\w-]+\.(com|net|org|ws|in|mx|to|cc|link|xyz|top|vip|club|live|me|tv|group|site|online|pro|app|info|co))\b",
    re.I,
)

MATCHES_PATH = Path.home() / ".cache" / "shelf-theater" / "matches.json"
TMDB_ENV = Path.home() / ".config" / "shelf" / "tmdb.env"
OMDB_ENV = Path.home() / ".config" / "shelf" / "omdb.env"
TMDB_IMAGE = "https://image.tmdb.org/t/p"
CINEMETA = "https://v3-cinemeta.strem.io/meta"
OMDB_URL = "https://www.omdbapi.com/"
# bumped when the cache gains fields, so old entries are looked up once more
CACHE_SCHEMA = 5

HLS_ROOT = Path(os.environ.get("SHELF_HLS_DIR", "/tmp/shelf-hls"))
THUMB_ROOT = Path(os.environ.get("SHELF_THUMB_DIR", Path.home() / ".cache" / "shelf-theater" / "thumbs"))
ART_ROOT = Path(os.environ.get("SHELF_ART_DIR", Path.home() / ".cache" / "shelf-theater" / "art"))
ART_HOSTS = {"image.tmdb.org", "images.metahub.space", "live.metahub.space"}
SESSION_TTL = 120.0
MAX_SESSIONS = int(os.environ.get("SHELF_MAX_SESSIONS", "3"))
LIBRARY_TTL = 15.0

_probe_cache: dict[tuple[str, float], dict[str, Any]] = {}
_probe_disk: dict[str, dict[str, Any]] | None = None
_probe_disk_saved = 0.0
_matches: dict[str, dict[str, Any]] | None = None
_offline = {"until": 0.0}
_active = {"streams": 0}
_sessions: dict[str, dict[str, Any]] = {}
_reaper: asyncio.Task | None = None
_library_cache: dict[str, Any] = {"key": None, "at": 0.0, "data": None}
_library_lock: asyncio.Lock | None = None
_thumb_gate = asyncio.Semaphore(2)


# ---------------------------------------------------------------- library


def download_dir() -> Path:
    """The folder the settings page points at."""
    return Path(os.path.expanduser(settings.current()["downloadDir"]))


def item_id(rel: str) -> str:
    """Stable id for a path relative to the download folder."""
    return hashlib.sha1(rel.encode()).hexdigest()[:16]


def _walk(root: Path) -> list[Path]:
    """Video files under root, dot files and dot folders skipped."""
    found: list[Path] = []
    try:
        for dirpath, dirnames, filenames in os.walk(root):
            dirnames[:] = sorted(
                d for d in dirnames if not d.startswith(".") and not EXTRAS_DIR.match(d)
            )
            for name in sorted(filenames):
                if name.startswith("."):
                    continue
                stem = name.rsplit(".", 1)[0]
                if EXTRAS_FILE.search(stem):
                    continue
                if name.rsplit(".", 1)[-1].lower() not in VIDEO_EXT:
                    continue
                found.append(Path(dirpath) / name)
    except OSError:
        return []
    return found


def parse_filename(name: str) -> tuple[str, int | None]:
    """Title and trailing year from a release-style file name."""
    stem = os.path.splitext(os.path.basename(name))[0]
    stem = SITE.sub(" ", stem)
    stem = re.sub(r"[._]+", " ", stem)
    stem = JUNK.sub(" ", stem)
    stem = re.sub(r"[\[\]{}()]+", " ", stem)
    stem = re.sub(r"\s+", " ", stem).strip(" -_")

    year: int | None = None
    # the last year with a title in front of it wins; anything after it is a group
    for match in reversed(list(YEAR.finditer(stem))):
        head = stem[: match.start()].strip(" -_")
        if head:
            stem, year = head, int(match.group(0))
            break

    title = re.sub(r"\s+", " ", stem).strip(" -_").title()
    return title or "Untitled", year


def episode_info(name: str) -> tuple[int, int] | None:
    """(season, episode) from a release-style file name, when it has one."""
    for pattern in EPISODE_PATTERNS:
        hit = pattern.search(name)
        if hit:
            return int(hit.group(1)), int(hit.group(2))
    return None


def _strip_episode(name: str) -> str:
    stem = os.path.splitext(os.path.basename(name))[0]
    for pattern in EPISODE_PATTERNS:
        stem = pattern.sub(" ", stem)
    return stem


def show_title_for(name: str) -> tuple[str, int | None]:
    """Show title and year from an episode file name or a folder name."""
    cleaned = _strip_episode(name)
    # a bare season marker ("Show S01") is not part of the show title
    cleaned = re.sub(r"\b[sS]\d{1,2}\b", " ", cleaned)
    title, year = parse_filename(cleaned or name)
    return title, year


def episode_title_for(name: str, show_title: str, number: int) -> str:
    """A short episode label: leftover words from the file name, else Episode N."""
    stem = _strip_episode(name)
    stem = SITE.sub(" ", stem)
    stem = re.sub(r"[._]+", " ", stem)
    stem = JUNK.sub(" ", stem)
    stem = re.sub(r"[\[\]{}()]+", " ", stem)
    stem = re.sub(r"\s+", " ", stem).strip(" -_")
    if not stem or stem.lower() == show_title.lower():
        return f"Episode {number}"
    return stem.title()


def describe(path: Path) -> dict[str, Any]:
    """Title, year, kind and container for one file."""
    title, year = parse_filename(path.name)
    return {
        "title": title,
        "year": year,
        "kind": "series" if EPISODE.search(path.name) else "movie",
        "container": path.suffix.lower().lstrip("."),
    }


def resolve(file_id: str) -> Path | None:
    """The file behind an id, and only when it stays inside the download folder."""
    if not re.fullmatch(r"[0-9a-f]{16}", file_id):
        return None
    root = download_dir()
    try:
        real_root = root.resolve()
    except OSError:
        return None
    for path in _walk(root):
        try:
            rel = path.relative_to(root).as_posix()
        except ValueError:
            continue
        if item_id(rel) != file_id:
            continue
        try:
            real = path.resolve()
        except OSError:
            return None
        if real.is_relative_to(real_root) and real.is_file():
            return real
    return None


# ------------------------------------------------------------------ probe


def ffprobe_bin() -> str | None:
    return shutil.which("ffprobe")


def ffmpeg_bin() -> str | None:
    return shutil.which("ffmpeg")


def _probe_disk_path() -> Path:
    return MATCHES_PATH.parent / "probes.json"


def _load_probe_disk() -> dict[str, dict[str, Any]]:
    global _probe_disk
    if _probe_disk is None:
        try:
            data = json.loads(_probe_disk_path().read_text())
            _probe_disk = data if isinstance(data, dict) else {}
        except (OSError, ValueError):
            _probe_disk = {}
    return _probe_disk


def _save_probe_disk() -> None:
    global _probe_disk_saved
    now = time.time()
    if now - _probe_disk_saved < 2.0:
        return
    _probe_disk_saved = now
    data = _load_probe_disk()
    if len(data) > 4000:
        for key in list(data.keys())[: len(data) - 4000]:
            data.pop(key, None)
    try:
        target = _probe_disk_path()
        target.parent.mkdir(parents=True, exist_ok=True)
        tmp = target.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, separators=(",", ":")))
        os.chmod(tmp, 0o600)
        tmp.replace(target)
    except OSError:
        pass


async def probe(path: Path, mtime: float | None = None) -> dict[str, Any]:
    """ffprobe streams and format, cached in memory and on disk by path and mtime."""
    try:
        mtime = path.stat().st_mtime if mtime is None else mtime
    except OSError:
        return {}
    key = (str(path), mtime)
    if key in _probe_cache:
        return _probe_cache[key]
    disk_key = f"{path}|{mtime:.6f}|{path.stat().st_size if path.exists() else 0}"
    disk = _load_probe_disk()
    if disk_key in disk:
        _probe_cache[key] = disk[disk_key]
        return disk[disk_key]
    binary = ffprobe_bin()
    if not binary:
        return {}
    proc = await asyncio.create_subprocess_exec(
        binary,
        "-v",
        "error",
        "-print_format",
        "json",
        "-show_streams",
        "-show_format",
        str(path),
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL,
    )
    out, _ = await proc.communicate()
    if proc.returncode != 0:
        return {}
    try:
        data = json.loads(out or b"{}")
    except ValueError:
        return {}
    if not isinstance(data, dict):
        return {}
    if len(_probe_cache) > 4096:
        _probe_cache.clear()
    _probe_cache[key] = data
    disk[disk_key] = data
    _save_probe_disk()
    return data


def _duration(data: dict[str, Any]) -> float | None:
    for source in (data.get("format") or {}, *_video(data)):
        try:
            value = float(source.get("duration"))
        except (TypeError, ValueError):
            continue
        if value > 0:
            return round(value, 3)
    return None


def _video(data: dict[str, Any]) -> Iterator[dict[str, Any]]:
    for stream in data.get("streams") or []:
        if stream.get("codec_type") == "video":
            yield stream


def _tracks(data: dict[str, Any], kind: str) -> list[dict[str, Any]]:
    """Streams of one kind; index is the ordinal ffmpeg maps with 0:<kind>:<n>."""
    out: list[dict[str, Any]] = []
    for stream in data.get("streams") or []:
        if stream.get("codec_type") != kind:
            continue
        tags = stream.get("tags") or {}
        track = {
            "index": len(out),
            "lang": tags.get("language") or "",
            "title": tags.get("title") or "",
            "codec": stream.get("codec_name") or "",
        }
        if kind == "audio":
            track["channels"] = int(stream.get("channels") or 0)
        out.append(track)
    return out


# ------------------------------------------------------------- enrichment


def _file_key(path: Path, names: tuple[str, ...]) -> str:
    """First value for one of names in a KEY=value file, empty when absent."""
    try:
        lines = path.read_text().splitlines()
    except OSError:
        return ""
    for line in lines:
        if line.strip().startswith("#") or "=" not in line:
            continue
        name, value = line.split("=", 1)
        if name.strip() in names:
            return value.strip().strip("\"'")
    return ""


def tmdb_key() -> str:
    """TMDB key from the environment, else from the config file."""
    key = (os.environ.get("TMDB_API_KEY") or os.environ.get("TMDB_API") or "").strip()
    if key:
        return key
    return _file_key(TMDB_ENV, ("TMDB_API_KEY", "TMDB_API", "TMDB_KEY", "API_KEY"))


def omdb_key() -> str:
    """OMDb key from the environment, else from the config file."""
    key = os.environ.get("SHELF_OMDB_KEY", "").strip()
    if key:
        return key
    return _file_key(OMDB_ENV, ("OMDB_API_KEY",))


def _load_matches() -> dict[str, dict[str, Any]]:
    global _matches
    if _matches is None:
        try:
            data = json.loads(MATCHES_PATH.read_text())
        except (OSError, ValueError):
            data = {}
        _matches = data if isinstance(data, dict) else {}
    return _matches


def _save_matches() -> None:
    try:
        MATCHES_PATH.parent.mkdir(parents=True, exist_ok=True)
        tmp = MATCHES_PATH.with_suffix(".tmp")
        tmp.write_text(json.dumps(_load_matches(), indent=1))
        tmp.replace(MATCHES_PATH)
    except OSError:
        pass


def _empty_metadata() -> dict[str, Any]:
    """Every optional field at its unknown value."""
    return {
        "poster": None,
        "backdrop": None,
        "description": None,
        "tagline": None,
        "genres": [],
        "tmdbRating": None,
        "tmdbVotes": None,
        "imdbId": None,
        "imdbRating": None,
        "rtRating": None,
        "originalLanguage": None,
        "certification": None,
        "director": [],
        "cast": [],
        "trailer": None,
    }


def _cached(entry: dict[str, Any]) -> dict[str, Any]:
    """Cached fields with the unknown values filled in."""
    meta = _empty_metadata()
    for name in meta:
        if name in entry:
            meta[name] = entry[name]
    return meta


def _names(values: Any) -> list[str]:
    return [str(value["name"]) for value in values or [] if value.get("name")]


def _number(value: Any, kind: type[float] | type[int]) -> float | int | None:
    try:
        return kind(value)
    except (TypeError, ValueError):
        return None


def _certification(detail: dict[str, Any], route: str) -> str | None:
    """US certification, else the first one TMDB has."""
    block = "release_dates" if route == "movie" else "content_ratings"
    rows = (detail.get(block) or {}).get("results") or []

    def rating(row: dict[str, Any]) -> str | None:
        if route != "movie":
            return row.get("rating") or None
        for release in row.get("release_dates") or []:
            if release.get("certification"):
                return release["certification"]
        return None

    us = next((row for row in rows if row.get("iso_3166_1") == "US"), None)
    if us and rating(us):
        return rating(us)
    for row in rows:
        value = rating(row)
        if value:
            return value
    return None


def _trailer(detail: dict[str, Any]) -> str | None:
    """YouTube id of an official English trailer, else any trailer."""
    clips = [
        clip
        for clip in (detail.get("videos") or {}).get("results") or []
        if clip.get("site") == "YouTube" and clip.get("type") == "Trailer" and clip.get("key")
    ]
    for clip in clips:
        if clip.get("official") and clip.get("iso_639_1") == "en":
            return clip["key"]
    return clips[0]["key"] if clips else None


def _best_image(images: Any, kind: str) -> str | None:
    rows = [row for row in (images or {}).get(kind) or [] if isinstance(row, dict) and row.get("file_path")]
    if not rows:
        return None
    rows.sort(
        key=lambda row: (
            row.get("iso_639_1") in ("en", None),
            int(row.get("width") or 0),
            int(row.get("vote_average") or 0),
        ),
        reverse=True,
    )
    return rows[0]["file_path"]


def _apply_detail(meta: dict[str, Any], detail: dict[str, Any], route: str) -> None:
    """Copy the fields the detail view shows out of a TMDB detail response."""
    if detail.get("poster_path") and not meta.get("poster"):
        meta["poster"] = f"{TMDB_IMAGE}/w342{detail['poster_path']}"
    if detail.get("backdrop_path") and not meta.get("backdrop"):
        meta["backdrop"] = f"{TMDB_IMAGE}/w780{detail['backdrop_path']}"
    images = detail.get("images") or {}
    if not meta.get("poster"):
        chosen = _best_image(images, "posters")
        if chosen:
            meta["poster"] = f"{TMDB_IMAGE}/w342{chosen}"
    if not meta.get("backdrop"):
        chosen = _best_image(images, "backdrops")
        if chosen:
            meta["backdrop"] = f"{TMDB_IMAGE}/w780{chosen}"
    meta["description"] = detail.get("overview") or None
    meta["tagline"] = detail.get("tagline") or None
    meta["genres"] = _names(detail.get("genres"))
    meta["tmdbRating"] = _number(detail.get("vote_average"), float)
    meta["tmdbVotes"] = _number(detail.get("vote_count"), int)
    meta["imdbId"] = (detail.get("external_ids") or {}).get("imdb_id") or None
    meta["originalLanguage"] = detail.get("original_language") or None
    meta["certification"] = _certification(detail, route)
    credits = detail.get("credits") or {}
    meta["director"] = [
        person["name"]
        for person in credits.get("crew") or []
        if person.get("job") == "Director" and person.get("name")
    ][:3]
    meta["cast"] = [person["name"] for person in credits.get("cast") or [] if person.get("name")][:6]
    meta["trailer"] = _trailer(detail)


async def _get_json(
    client: httpx.AsyncClient, url: str, params: dict[str, Any] | None = None, tries: int = 3
) -> Any:
    """GET JSON with a couple of retries; this Pi sees occasional TLS resets."""
    last: Exception | None = None
    for attempt in range(tries):
        try:
            response = await client.get(url, params=params) if params is not None else await client.get(url)
            if getattr(response, "status_code", 200) >= 500 and attempt < tries - 1:
                await asyncio.sleep(0.3 * (attempt + 1))
                continue
            response.raise_for_status()
            return response.json()
        except Exception as exc:
            last = exc
            if attempt < tries - 1:
                await asyncio.sleep(0.3 * (attempt + 1))
    raise RuntimeError(str(last) if last else "request failed")


async def _detail(client: httpx.AsyncClient, route: str, tmdb_id: Any, key: str) -> dict[str, Any]:
    """One TMDB detail call with the extra blocks the view needs."""
    extra = "credits,release_dates,videos,external_ids,images"
    if route != "movie":
        extra = "credits,content_ratings,videos,external_ids,images"
    data = await _get_json(
        client,
        f"https://api.themoviedb.org/3/{route}/{tmdb_id}",
        {"api_key": key, "append_to_response": extra},
    )
    return data or {}


async def _imdb_rating(client: httpx.AsyncClient, imdb_id: str, kind: str) -> float | None:
    """IMDb rating from Cinemeta; a failure is not worth a retry."""
    route = "movie" if kind == "movie" else "series"
    try:
        payload = await _get_json(client, f"{CINEMETA}/{route}/{imdb_id}.json", tries=2)
        return _number(((payload or {}).get("meta") or {}).get("imdbRating"), float)
    except Exception:
        return None


RT_ROW = re.compile(
    r"<search-page-media-row(?P<attrs>[^>]*)>(?P<body>.*?)</search-page-media-row>",
    re.S | re.I,
)


def _rt_norm(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", str(text or "").lower()).strip()


def _parse_rt_search(page: str, title: str, year: int | None = None) -> str | None:
    """Pick the best matching Rotten Tomatoes score from a search page."""
    want = _rt_norm(title)
    if not want:
        return None
    want_year = str(year) if year else ""
    best: tuple[int, str] | None = None
    for row in RT_ROW.finditer(page or ""):
        attrs = row.group("attrs") or ""
        body = row.group("body") or ""
        score_match = re.search(r'tomatometer-score="([^"]*)"', attrs)
        if not score_match:
            continue
        score = score_match.group(1).strip()
        if not re.fullmatch(r"\d{1,3}", score):
            continue
        year_match = re.search(r'release-year="([^"]*)"', attrs) or re.search(
            r'start-year="([^"]*)"', attrs
        )
        row_year = (year_match.group(1).strip() if year_match else "")
        name_match = re.search(r'data-qa="info-name"[^>]*>\s*([^<]+)', body) or re.search(
            r'alt="([^"]+)"', body
        )
        row_title = html_mod.unescape(name_match.group(1)).strip() if name_match else ""
        if _rt_norm(row_title) != want:
            continue
        rank = 3
        if want_year and row_year == want_year:
            rank += 2
        elif want_year and row_year and row_year != want_year:
            rank -= 2
        label = f"{int(score)}%"
        if best is None or rank > best[0]:
            best = (rank, label)
    return best[1] if best else None


async def _rt_scrape(client: httpx.AsyncClient, title: str, year: int | None) -> str | None:
    """Rotten Tomatoes tomatometer from the public search page.

    RT's edge rejects Python TLS fingerprints with 403, so the request goes
    through curl when available. Tests swap httpx.AsyncClient with a fake and
    skip the external call entirely.
    """
    if not title or type(client).__name__ != "AsyncClient":
        return None
    binary = shutil.which("curl")
    if not binary:
        return None
    url = f"https://www.rottentomatoes.com/search?search={quote(title)}"
    try:
        proc = await asyncio.create_subprocess_exec(
            binary, "-sS", "--max-time", "10",
            "-A", "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120 Safari/537.36",
            "-H", "Accept-Language: en-US,en;q=0.9",
            url,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
        )
        out, _ = await proc.communicate()
        if proc.returncode != 0 or not out:
            return None
        return _parse_rt_search(out.decode("utf-8", "replace"), title, year)
    except Exception:
        return None


async def _rt_rating(
    client: httpx.AsyncClient, imdb_id: str, title: str = "", year: int | None = None
) -> str | None:
    """Rotten Tomatoes score: OMDb when a key exists, else the RT search page."""
    key = omdb_key()
    if key and imdb_id:
        try:
            response = await client.get(OMDB_URL, params={"i": imdb_id, "apikey": key})
            response.raise_for_status()
            for rating in (response.json() or {}).get("Ratings") or []:
                if rating.get("Source") == "Rotten Tomatoes":
                    return rating.get("Value") or None
        except Exception:
            pass
    return await _rt_scrape(client, title, year)


def _kin_meta(raw: dict[str, Any], route: str) -> dict[str, Any]:
    """Map a Cinemeta meta payload onto Shelf's metadata shape."""
    meta = _empty_metadata()
    meta["schema"] = CACHE_SCHEMA
    meta["description"] = raw.get("description") or None
    meta["genres"] = [str(g) for g in (raw.get("genres") or raw.get("genre") or []) if g]
    meta["imdbId"] = raw.get("imdb_id") or None
    meta["imdbRating"] = _number(raw.get("imdbRating"), float)
    meta["cast"] = [str(c) for c in (raw.get("cast") or []) if c][:6]
    meta["director"] = [str(c) for c in (raw.get("director") or []) if c][:3]
    meta["poster"] = raw.get("poster") or None
    meta["backdrop"] = raw.get("background") or None
    trailer = raw.get("trailerStreams") or []
    for stream in trailer:
        yt = str(stream.get("ytId") or "")
        if yt:
            meta["trailer"] = yt
            break
    return meta


async def _cinemeta_lookup(
    client: httpx.AsyncClient, title: str, year: int | None, kind: str
) -> dict[str, Any]:
    """Fallback for titles TMDB does not have: Cinemeta poster, background and details."""
    route = "movie" if kind == "movie" else "series"
    search_url = f"{CINEMETA}/catalog/{route}/top/search={quote(title)}.json"
    payload = await _get_json(client, search_url, tries=2)
    metas = (payload or {}).get("metas") or []
    want = re.sub(r"[^a-z0-9]+", "", title.lower())
    matches = [m for m in metas if isinstance(m, dict) and re.sub(r"[^a-z0-9]+", "", str(m.get("name") or "").lower()) == want]
    if year:
        same = [m for m in matches if str(m.get("releaseInfo") or m.get("year") or "").startswith(str(year))]
        matches = same or matches
    if not matches:
        return _empty_metadata()
    best = matches[0]
    meta = _kin_meta(best, route)
    imdb_id = str(best.get("id") or "")
    if imdb_id.startswith("tt"):
        meta["imdbId"] = imdb_id
        try:
            detail = await _get_json(client, f"{CINEMETA}/meta/{route}/{imdb_id}.json", tries=2)
            payload = (detail or {}).get("meta") or {}
            merged = _kin_meta({**best, **payload}, route)
            for name, value in merged.items():
                if value not in (None, "", []):
                    meta[name] = value
        except Exception:
            pass
    meta["rtRating"] = await _rt_rating(client, meta.get("imdbId") or "", title, year)
    return meta


async def _lookup(title: str, year: int | None, kind: str) -> dict[str, Any]:
    """Search TMDB once, then enrich from the matched id."""
    key = tmdb_key()
    route = "movie" if kind == "movie" else "tv"
    params = {"api_key": key, "query": title}
    if year:
        params["year" if route == "movie" else "first_air_date_year"] = str(year)
    async with httpx.AsyncClient(timeout=9.0) as client:
        payload = await _get_json(client, f"https://api.themoviedb.org/3/search/{route}", params, tries=2)
        results = (payload or {}).get("results") or []
        meta = _empty_metadata()
        meta["schema"] = CACHE_SCHEMA
        if not results:
            try:
                return await _cinemeta_lookup(client, title, year, kind)
            except Exception:
                return meta
        first = results[0] or {}
        poster, backdrop = first.get("poster_path"), first.get("backdrop_path")
        meta["poster"] = f"{TMDB_IMAGE}/w342{poster}" if poster else None
        meta["backdrop"] = f"{TMDB_IMAGE}/w780{backdrop}" if backdrop else None
        if not first.get("id"):
            return meta
        try:
            detail = await _detail(client, route, first["id"], key)
        except Exception:  # art alone is better than no item
            return meta
        _apply_detail(meta, detail, route)
        imdb_id = meta["imdbId"]
        if imdb_id:
            meta["imdbRating"], meta["rtRating"] = await asyncio.gather(
                _imdb_rating(client, imdb_id, kind), _rt_rating(client, imdb_id, title, year)
            )
            if not meta.get("backdrop") or not meta.get("poster"):
                try:
                    cm_route = "movie" if kind == "movie" else "series"
                    cm = await _get_json(client, f"{CINEMETA}/meta/{cm_route}/{imdb_id}.json", tries=2)
                    payload = (cm or {}).get("meta") or {}
                    if not meta.get("backdrop") and payload.get("background"):
                        meta["backdrop"] = payload["background"]
                    if not meta.get("poster") and payload.get("poster"):
                        meta["poster"] = payload["poster"]
                except Exception:
                    pass
        else:
            meta["rtRating"] = await _rt_rating(client, "", title, year)
    return meta


async def art_for(rel: str, title: str, year: int | None, kind: str) -> dict[str, Any]:
    """Poster, art and detail metadata once per file; a broken network gives nulls."""
    cache = _load_matches()
    known = cache.get(rel)
    if isinstance(known, dict):
        if known.get("schema") == CACHE_SCHEMA:
            return _cached(known)
        if not tmdb_key() or _offline["until"] > time.time():
            return _cached(known)
    if not tmdb_key() or _offline["until"] > time.time():
        return _empty_metadata()
    try:
        found = await _lookup(title, year, kind)
    except Exception:  # the library must render even when TMDB is unreachable
        _offline["until"] = time.time() + 30
        return _cached(known) if isinstance(known, dict) else _empty_metadata()
    if not any(found.get(field) for field in ("poster", "backdrop", "description", "tmdbRating", "imdbId")):
        if isinstance(known, dict) and any(known.get(field) for field in ("poster", "backdrop", "description")):
            return _cached(known)
    cache[rel] = found
    _save_matches()
    return _cached(found)


# ------------------------------------------------------------------ items


def _show_folder_for(rel_parent: Path) -> Path:
    """A Season 01 subfolder belongs to the show folder above it."""
    if SEASON_DIR.match(rel_parent.name) and rel_parent.parent != Path("."):
        return rel_parent.parent
    return rel_parent


def _art_fields(art: dict[str, Any]) -> dict[str, Any]:
    return {
        "poster": art.get("poster"),
        "backdrop": art.get("backdrop"),
        "description": art.get("description"),
        "tagline": art.get("tagline"),
        "genres": art.get("genres") or [],
        "tmdbRating": art.get("tmdbRating"),
        "tmdbVotes": art.get("tmdbVotes"),
        "imdbId": art.get("imdbId"),
        "imdbRating": art.get("imdbRating"),
        "rtRating": art.get("rtRating"),
        "originalLanguage": art.get("originalLanguage"),
        "certification": art.get("certification"),
        "director": art.get("director") or [],
        "cast": art.get("cast") or [],
        "trailer": art.get("trailer"),
    }


def _make_item(
    path: Path,
    root: Path,
    st: os.stat_result,
    data: dict[str, Any],
    info: dict[str, Any],
    art: dict[str, Any],
    extra: dict[str, Any] | None = None,
) -> dict[str, Any]:
    rel = path.relative_to(root).as_posix()
    video = next(iter(_video(data)), {})
    codec = (video.get("codec_name") or "").lower()
    item = {
        "id": item_id(rel),
        "title": info["title"],
        "year": info["year"],
        "kind": info["kind"],
        "size": int(st.st_size),
        "mtime": float(st.st_mtime),
        "duration": _duration(data),
        "container": info["container"],
        "videoCodec": codec,
        "audioTracks": len(_tracks(data, "audio")),
        "subtitleTracks": len(_tracks(data, "subtitle")),
        **_art_fields(art),
        "playableDirect": info["container"] in PLAYABLE_CONTAINERS and codec in PLAYABLE_CODECS,
    }
    if extra:
        item.update(extra)
    return item


async def _library_item(
    path: Path, root: Path, st: os.stat_result, data: dict[str, Any]
) -> dict[str, Any]:
    rel_path = path.relative_to(root)
    ep = episode_info(path.name)
    folder_is_show = False
    if not ep and rel_path.parent != Path("."):
        try:
            for sibling in path.parent.iterdir():
                if (
                    sibling.is_file()
                    and sibling.suffix.lower().lstrip(".") in VIDEO_EXT
                    and episode_info(sibling.name)
                ):
                    folder_is_show = True
                    break
        except OSError:
            folder_is_show = False

    info = describe(path)
    info["container"] = path.suffix.lower().lstrip(".")
    if ep or folder_is_show:
        if rel_path.parent != Path("."):
            folder = _show_folder_for(rel_path.parent)
            title, year = show_title_for(folder.name)
            art_key = folder.as_posix()
        else:
            title, year = show_title_for(path.name)
            art_key = f"__show__:{title}:{year}"
        season, number = ep if ep else (1, 1)
        label = episode_title_for(path.name, title, number)
        info.update(title=label, year=year, kind="series")
        art = await art_for(art_key, title, year, "series")
        extra = {
            "season": season,
            "episode": number,
            "episodeTitle": label,
            "showTitle": title,
            "showId": item_id(art_key),
        }
        return _make_item(path, root, st, data, info, art, extra)

    rel = path.relative_to(root).as_posix()
    art = await art_for(rel, info["title"], info["year"], info["kind"])
    return _make_item(path, root, st, data, info, art)


async def _probe_many(rows: list[tuple[Path, os.stat_result]]) -> list[dict[str, Any]]:
    gate = asyncio.Semaphore(8)

    async def one(path: Path, st: os.stat_result) -> dict[str, Any]:
        async with gate:
            return await probe(path, st.st_mtime)

    return list(await asyncio.gather(*(one(path, st) for path, st in rows)))


async def library() -> dict[str, Any]:
    """Movies and grouped shows, newest first. Cached until files change."""
    global _library_lock
    if _library_lock is None:
        _library_lock = asyncio.Lock()
    root = download_dir()
    paths = await asyncio.to_thread(_walk, root)
    stats: list[tuple[Path, os.stat_result]] = []
    for path in paths:
        try:
            stats.append((path, path.stat()))
        except OSError:
            continue
    signature = tuple(
        (path.relative_to(root).as_posix(), st.st_mtime, st.st_size) for path, st in stats
    )
    cache_key = (str(root), signature)
    now = time.monotonic()
    if (
        _library_cache["data"] is not None
        and _library_cache["key"] == cache_key
        and now - _library_cache["at"] < LIBRARY_TTL
    ):
        return _library_cache["data"]

    async with _library_lock:
        now = time.monotonic()
        if (
            _library_cache["data"] is not None
            and _library_cache["key"] == cache_key
            and now - _library_cache["at"] < LIBRARY_TTL
        ):
            return _library_cache["data"]

        probes = await _probe_many(stats)

        # every folder that directly holds an episode file is a show folder
        show_folders: set[str] = set()
        for (path, _st), _data in zip(stats, probes):
            rel = path.relative_to(root)
            if episode_info(path.name) and rel.parent != Path("."):
                show_folders.add(_show_folder_for(rel.parent).as_posix())

        movies_rows: list[tuple[Path, os.stat_result, dict[str, Any]]] = []
        show_files: dict[str, list[tuple[Path, os.stat_result, dict[str, Any], int | None, int | None]]] = {}
        show_meta: dict[str, dict[str, Any]] = {}

        for (path, st), data in zip(stats, probes):
            rel = path.relative_to(root)
            ep = episode_info(path.name)
            owner = None
            if rel.parent != Path("."):
                parts = rel.parent.parts
                for depth in range(len(parts), 0, -1):
                    candidate = Path(*parts[:depth]).as_posix()
                    if candidate in show_folders:
                        owner = candidate
                        break
            if ep and rel.parent == Path(".") and owner is None:
                title, year = show_title_for(path.name)
                owner = f"__show__:{title}:{year}"
                show_meta.setdefault(owner, {"title": title, "year": year, "key": owner})
            if owner is not None:
                if owner not in show_meta:
                    title, year = show_title_for(Path(owner).name)
                    show_meta[owner] = {"title": title, "year": year, "key": owner}
                show_files.setdefault(owner, []).append(
                    (path, st, data, ep[0] if ep else None, ep[1] if ep else None)
                )
            else:
                movies_rows.append((path, st, data))

        # sort episodes and give unnamed files a sequential number
        for owner, rows in show_files.items():
            rows.sort(key=lambda row: (row[3] or 1, row[4] or 0, row[0].name.lower()))
            counters: dict[int, int] = {}
            for index, row in enumerate(rows):
                season = row[3] or 1
                number = row[4]
                if number is None:
                    counters[season] = counters.get(season, 0) + 1
                    number = counters[season]
                else:
                    counters[season] = max(counters.get(season, 0), number)
                rows[index] = (row[0], row[1], row[2], season, number)
            show_files[owner] = rows

        # one metadata lookup per movie and per show, in parallel
        jobs: dict[str, tuple[str, str, int | None, str]] = {}
        for path, _st, _data in movies_rows:
            rel = path.relative_to(root).as_posix()
            info = describe(path)
            jobs[rel] = (rel, info["title"], info["year"], info["kind"])
        for owner, meta in show_meta.items():
            jobs[owner] = (owner, meta["title"], meta["year"], "series")

        art_gate = asyncio.Semaphore(4)

        async def job(key: str) -> tuple[str, dict[str, Any]]:
            async with art_gate:
                return key, await art_for(*jobs[key])

        arts = dict(await asyncio.gather(*(job(key) for key in jobs)))

        items: list[dict[str, Any]] = []
        movie_items: list[dict[str, Any]] = []
        for path, st, data in movies_rows:
            rel = path.relative_to(root).as_posix()
            info = describe(path)
            info["container"] = path.suffix.lower().lstrip(".")
            item = _make_item(path, root, st, data, info, arts[rel])
            items.append(item)
            movie_items.append(item)

        shows: list[dict[str, Any]] = []
        for owner, meta in show_meta.items():
            show_id = item_id(owner)
            art = arts[owner]
            episodes: list[dict[str, Any]] = []
            for path, st, data, season, number in show_files.get(owner, []):
                info = describe(path)
                info["container"] = path.suffix.lower().lstrip(".")
                label = episode_title_for(path.name, meta["title"], number or 1)
                info.update(title=label, year=meta["year"], kind="series")
                extra = {
                    "season": season or 1,
                    "episode": number or 1,
                    "episodeTitle": label,
                    "showTitle": meta["title"],
                    "showId": show_id,
                }
                episode = _make_item(path, root, st, data, info, art, extra)
                episodes.append(episode)
                items.append(episode)
            if not episodes:
                continue
            episodes.sort(key=lambda ep: (ep["season"], ep["episode"], ep["title"].lower()))
            seasons: dict[int, list[dict[str, Any]]] = {}
            for episode in episodes:
                seasons.setdefault(episode["season"], []).append(episode)
            shows.append({
                "id": show_id,
                "kind": "series",
                "title": meta["title"],
                "year": meta["year"],
                **_art_fields(art),
                "seasons": [
                    {"season": season, "episodes": eps}
                    for season, eps in sorted(seasons.items())
                ],
                "episodeCount": len(episodes),
                "size": sum(ep["size"] for ep in episodes),
                "mtime": max(ep["mtime"] for ep in episodes),
            })

        items.sort(key=lambda item: item["mtime"], reverse=True)
        movie_items.sort(key=lambda item: item["mtime"], reverse=True)
        shows.sort(key=lambda show: show["mtime"], reverse=True)
        result = {"items": items, "movies": movie_items, "shows": shows}
        _library_cache.update(key=cache_key, at=time.monotonic(), data=result)
        return result


def _remove(targets: list[Path], real_root: Path) -> int:
    """Delete files or folders inside the library; returns bytes freed."""
    freed = 0
    for target in targets:
        try:
            real = target.resolve()
        except OSError:
            continue
        if real == real_root or not real.is_relative_to(real_root):
            continue
        if real.is_dir():
            for dirpath, _dirs, names in os.walk(real):
                freed += sum((Path(dirpath) / n).stat().st_size for n in names
                             if (Path(dirpath) / n).is_file())
            shutil.rmtree(real)
        elif real.exists():
            freed += real.stat().st_size
            real.unlink()
        Path(str(real) + ".aria2").unlink(missing_ok=True)
        parent = real.parent
        while parent != real_root and parent.is_relative_to(real_root):
            try:
                parent.rmdir()
            except OSError:
                break
            parent = parent.parent
    return freed


def _delete_targets(root: Path, files: list[Path], show_id: str | None) -> list[Path]:
    if show_id:
        # a show kept in its own folder goes with that folder
        for parent in files[0].relative_to(root).parents:
            if parent != Path(".") and item_id(parent.as_posix()) == show_id:
                return [root / parent]
        return files
    movie = files[0]
    folder = movie.parent
    if folder != root and _walk(folder) == [movie]:
        others = sum(p.stat().st_size for p in folder.rglob("*") if p.is_file() and p != movie)
        # a release folder (movie + subs, nfo, sample) goes whole; a folder that
        # also holds sizeable unrelated files keeps them
        if others < 512 * 1024 * 1024:
            return [folder]
    siblings = [p for p in movie.parent.iterdir() if p != movie and p.name.startswith(movie.stem + ".")
                and p.suffix.lower().lstrip(".") not in VIDEO_EXT]
    return [movie, *siblings]


async def delete_item(target_id: str) -> dict[str, Any]:
    """Remove a movie, an episode or a whole show from disk."""
    if not re.fullmatch(r"[0-9a-f]{16}", target_id):
        raise HTTPException(404, "No such item")
    root = download_dir()
    data = await library()
    show = next((s for s in data.get("shows") or [] if s["id"] == target_id), None)
    ids = [ep["id"] for season in show["seasons"] for ep in season["episodes"]] if show else [target_id]
    by_id = {item_id(p.relative_to(root).as_posix()): p for p in await asyncio.to_thread(_walk, root)}
    files = [by_id[i] for i in ids if i in by_id]
    if not files:
        raise HTTPException(404, "No such item")

    def work() -> int:
        return _remove(_delete_targets(root, files, target_id if show else None), root.resolve())

    try:
        freed = await asyncio.to_thread(work)
    except OSError as exc:
        raise HTTPException(500, f"Could not delete: {exc.strerror or exc}") from exc
    _library_cache["data"] = None
    return {"ok": True, "freed": freed}


async def show_detail(show_id: str) -> dict[str, Any]:
    """A show and its seasons/episodes."""
    data = await library()
    for show in data.get("shows") or []:
        if show["id"] == show_id:
            return {"show": show}
    raise HTTPException(404, "No such show")


async def detail(file_id: str) -> dict[str, Any]:
    """One item with its audio and subtitle tracks."""
    path = resolve(file_id)
    if path is None:
        raise HTTPException(404, "No such file")
    try:
        st = path.stat()
    except OSError:
        raise HTTPException(404, "No such file") from None
    data = await probe(path, st.st_mtime)
    if not data and ffprobe_bin() is None:
        raise HTTPException(503, "ffprobe is not installed")
    item = await _library_item(path, download_dir(), st, data)
    return {
        "item": item,
        "tracks": {"audio": _tracks(data, "audio"), "subtitles": _tracks(data, "subtitle")},
        "directUrl": f"/api/stream/{file_id}",
        "hlsUrl": None,
    }


# ----------------------------------------------------------------- stream


def parse_range(header: str | None, size: int) -> tuple[int, int, int]:
    """(start, end, status) for one byte range request."""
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
            start, end = max(0, size - count), size - 1
        else:
            return 0, size - 1, 200
    except ValueError:
        return 0, size - 1, 200
    if start < 0 or start >= size:
        return 0, -1, 416
    end = min(end, size - 1)
    if end < start:
        return 0, -1, 416
    return start, end, 206


async def _body(path: Path, start: int, length: int) -> AsyncIterator[bytes]:
    """Bytes of the range, reading the next 4 MB while the current one sends."""
    _active["streams"] += 1
    fd = os.open(path, os.O_RDONLY)
    end = start + length
    if hasattr(os, "posix_fadvise"):
        os.posix_fadvise(fd, start, length, os.POSIX_FADV_SEQUENTIAL)

    def read(pos: int) -> asyncio.Future:
        return asyncio.ensure_future(asyncio.to_thread(os.pread, fd, min(1 << 22, end - pos), pos))

    task: asyncio.Future | None = read(start)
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
        _active["streams"] -= 1
        # a read still running in its thread owns the fd until it returns
        if task is None:
            os.close(fd)
        else:
            task.add_done_callback(lambda _t: os.close(fd))


def active_streams() -> int:
    """Open range responses; the idle watchdog must not sleep through one."""
    return _active["streams"]


async def stream_response(file_id: str, request: Request) -> Response:
    """The file itself, with byte ranges the way a browser player wants them."""
    path = resolve(file_id)
    if path is None:
        raise HTTPException(404, "No such file")
    try:
        st = path.stat()
    except OSError:
        raise HTTPException(404, "No such file") from None
    size = st.st_size
    container = path.suffix.lower().lstrip(".")
    mtype = CONTENT_TYPES.get(container) or mimetypes.guess_type(path.name)[0] or "application/octet-stream"
    etag = f'"{size:x}-{int(st.st_mtime):x}"'
    start, end, status = parse_range(request.headers.get("range"), size)
    if status == 416:
        return Response(
            status_code=416,
            headers={"Content-Range": f"bytes */{size}", "Accept-Ranges": "bytes", "ETag": etag},
        )

    length = end - start + 1
    headers = {
        "Accept-Ranges": "bytes",
        "Content-Length": str(length),
        "Content-Type": mtype,
        "ETag": etag,
        "Last-Modified": time.strftime("%a, %d %b %Y %H:%M:%S GMT", time.gmtime(st.st_mtime)),
        "Cache-Control": "private, max-age=3600",
    }
    if status == 206:
        headers["Content-Range"] = f"bytes {start}-{end}/{size}"
    if request.method == "HEAD":
        return Response(status_code=status, headers=headers)
    return StreamingResponse(
        _body(path, start, length), status_code=status, headers=headers, media_type=mtype
    )


# ------------------------------------------------------------- subtitles


async def subtitle_vtt(file_id: str, track: int) -> Response:
    """One subtitle stream as WebVTT."""
    path = resolve(file_id)
    if path is None:
        raise HTTPException(404, "No such file")
    binary = ffmpeg_bin()
    if not binary:
        raise HTTPException(404, "ffmpeg is not installed")
    if track < 0:
        raise HTTPException(404, "No such subtitle track")
    proc = await asyncio.create_subprocess_exec(
        binary,
        "-v",
        "error",
        "-i",
        str(path),
        "-map",
        f"0:s:{track}",
        "-f",
        "webvtt",
        "-",
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    out, _ = await proc.communicate()
    if proc.returncode != 0 or not out.strip():
        raise HTTPException(404, "No such subtitle track")
    text = out.decode("utf-8", "replace")
    if not text.lstrip().startswith("WEBVTT"):
        text = "WEBVTT\n\n" + text
    return Response(text, media_type="text/vtt", headers={"Cache-Control": "no-store"})


# -------------------------------------------------------------------- art


def _gradient(file_id: str, wide: bool) -> tuple[int, int]:
    seed = hashlib.sha1(f"{file_id}:{'wide' if wide else 'tall'}".encode()).digest()
    return 20 + seed[0] % 26, 6 + seed[1] % 16


def artwork_svg(file_id: str, title: str, wide: bool) -> Response:
    """A graphite gradient card with the title, used when TMDB has no art."""
    width, height = (1280, 720) if wide else (400, 600)
    top, bottom = _gradient(file_id, wide)
    label = xml.escape((title or "Shelf Theater")[:38])
    size = 34 if wide else 24
    svg = (
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" '
        f'viewBox="0 0 {width} {height}">'
        '<defs><linearGradient id="g" x1="0" y1="0" x2="0" y2="1">'
        f'<stop offset="0" stop-color="rgb({top},{top},{top})"/>'
        f'<stop offset="1" stop-color="rgb({bottom},{bottom},{bottom})"/>'
        "</linearGradient></defs>"
        f'<rect width="{width}" height="{height}" fill="url(#g)"/>'
        f'<text x="{width // 2}" y="{height * 3 // 5}" fill="#e8e6e1" '
        f'font-family="ui-sans-serif, system-ui, sans-serif" font-size="{size}" '
        f'text-anchor="middle">{label}</text>'
        "</svg>"
    )
    return Response(svg, media_type="image/svg+xml", headers={"Cache-Control": "public, max-age=86400"})


def _art_title(path: Path) -> str:
    """Show name for episodes, release title for movies."""
    if episode_info(path.name):
        try:
            rel = path.relative_to(download_dir())
            if rel.parent != Path("."):
                folder = _show_folder_for(rel.parent)
                title, _ = show_title_for(folder.name)
                if title:
                    return title
        except ValueError:
            pass
        title, _ = show_title_for(path.name)
        return title
    return describe(path)["title"]


async def poster_svg(file_id: str) -> Response:
    path = resolve(file_id)
    if path is None:
        raise HTTPException(404, "No such file")
    return artwork_svg(file_id, _art_title(path), wide=False)


async def backdrop_svg(file_id: str) -> Response:
    path = resolve(file_id)
    if path is None:
        raise HTTPException(404, "No such file")
    return artwork_svg(file_id, _art_title(path), wide=True)


# ----------------------------------------------------------- art / thumbs


async def art_proxy(url: str) -> Response:
    """Cache a TMDB or Cinemeta image on disk and serve it with long headers."""
    parsed = urlparse(url)
    if parsed.scheme != "https" or parsed.netloc not in ART_HOSTS:
        raise HTTPException(400, "Artwork host is not allowed")
    digest = hashlib.sha1(url.encode()).hexdigest()
    target = ART_ROOT / digest
    mtype = mimetypes.guess_type(parsed.path)[0] or "image/jpeg"
    headers = {"Cache-Control": "public, max-age=2592000, immutable"}
    if target.is_file():
        return FileResponse(target, media_type=mtype, headers=headers)
    try:
        async with httpx.AsyncClient(timeout=8.0, follow_redirects=False) as client:
            current = url
            response = None
            for _ in range(4):
                response = await client.get(current)
                if response.status_code not in (301, 302, 303, 307, 308):
                    break
                location = response.headers.get("location") or ""
                if not location:
                    break
                from urllib.parse import urljoin

                current = urljoin(current, location)
                parsed_next = urlparse(current)
                if parsed_next.scheme != "https" or parsed_next.netloc not in ART_HOSTS:
                    raise HTTPException(404, "Artwork unavailable")
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(404, "Artwork unavailable") from exc
    if response is None or response.status_code != 200 or not response.content:
        raise HTTPException(404, "Artwork unavailable")
    kind = (response.headers.get("content-type") or mtype).split(";")[0].strip()
    if not kind.startswith("image/"):
        kind = "image/jpeg"
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        tmp = target.with_suffix(".tmp")
        tmp.write_bytes(response.content)
        tmp.replace(target)
    except OSError:
        pass
    return Response(response.content, media_type=kind, headers=headers)


async def thumb_jpeg(file_id: str) -> Response:
    """A small cached frame for cards that have no catalogue poster."""
    path = resolve(file_id)
    if path is None:
        raise HTTPException(404, "No such file")
    try:
        st = path.stat()
    except OSError:
        raise HTTPException(404, "No such file") from None
    target = THUMB_ROOT / f"{file_id}-{int(st.st_mtime)}.jpg"
    headers = {"Cache-Control": "public, max-age=604800"}
    if target.is_file():
        return FileResponse(target, media_type="image/jpeg", headers=headers)
    binary = ffmpeg_bin()
    if not binary:
        raise HTTPException(404, "ffmpeg is not installed")
    async with _thumb_gate:
        if target.is_file():
            return FileResponse(target, media_type="image/jpeg", headers=headers)
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            raise HTTPException(404, "Thumbnail unavailable") from exc
        tmp = THUMB_ROOT / f"{file_id}-{int(st.st_mtime)}.tmp.jpg"
        for seek in ("3", "0"):
            proc = await asyncio.create_subprocess_exec(
                binary, "-v", "error", "-ss", seek, "-i", str(path),
                "-frames:v", "1", "-vf", "scale=480:-2", "-q:v", "5", "-y", str(tmp),
                stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL,
            )
            await proc.wait()
            if proc.returncode == 0 and tmp.is_file() and tmp.stat().st_size > 0:
                try:
                    tmp.replace(target)
                except OSError:
                    pass
                return FileResponse(target, media_type="image/jpeg", headers=headers)
        if tmp.exists():
            try:
                tmp.unlink()
            except OSError:
                pass
    raise HTTPException(404, "Thumbnail unavailable")


# --------------------------------------------------------------- sessions


def _kill(entry: dict[str, Any]) -> None:
    proc = entry.get("proc")
    if proc is not None and proc.returncode is None:
        try:
            proc.kill()
        except ProcessLookupError:
            pass


async def reap(now: float | None = None) -> None:
    """Stop sessions that have not been touched for the TTL."""
    now = time.time() if now is None else now
    for session, entry in list(_sessions.items()):
        if now - entry["last"] < SESSION_TTL:
            continue
        _sessions.pop(session, None)
        _kill(entry)
        await asyncio.to_thread(shutil.rmtree, entry["dir"], True)


async def _reap_forever() -> None:
    while True:
        await asyncio.sleep(5)
        try:
            await reap()
        except Exception:
            pass


async def start_session(file_id: str, audio: int, start: float) -> dict[str, Any]:
    """Spawn a copy-only ffmpeg HLS session and return its playlist URL."""
    path = resolve(file_id)
    if path is None:
        raise HTTPException(404, "No such file")
    binary = ffmpeg_bin()
    if not binary:
        raise HTTPException(503, "ffmpeg is not installed")
    await reap()
    if len(_sessions) >= MAX_SESSIONS:
        raise HTTPException(429, "Too many player sessions, close one first")

    # the copy-only remux writes a second copy of the file; refuse when it cannot fit
    try:
        need = os.path.getsize(path) + (512 << 20)
        free = shutil.disk_usage(HLS_ROOT).free
    except OSError:
        need, free = 0, 1
    if need and free < need:
        raise HTTPException(507, "Not enough free disk for the player copy")

    session = secrets.token_hex(8)
    directory = HLS_ROOT / session
    try:
        directory.mkdir(parents=True, exist_ok=True, mode=0o700)
        os.chmod(directory, 0o700)
    except OSError as exc:
        raise HTTPException(500, f"Cannot create {directory}: {exc}") from exc
    log = directory / "ffmpeg.log"
    args = [
        binary,
        # generate slightly ahead of playback instead of remuxing the whole film
        "-readrate",
        "1.2",
        "-ss",
        f"{max(0.0, float(start)):.3f}",
        "-i",
        str(path),
        "-map",
        "0:v:0",
        "-map",
        f"0:a:{max(0, int(audio))}?",
        "-c",
        "copy",
        "-f",
        "hls",
        "-hls_time",
        "2",
        "-hls_playlist_type",
        "event",
        "-hls_flags",
        "independent_segments",
        "-hls_segment_filename",
        str(directory / "seg%05d.ts"),
        str(directory / "index.m3u8"),
    ]
    handle = log.open("wb")
    try:
        proc = await asyncio.create_subprocess_exec(
            *args,
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.DEVNULL,
            stderr=handle,
        )
    except OSError as exc:
        handle.close()
        await asyncio.to_thread(shutil.rmtree, directory, True)
        raise HTTPException(500, f"ffmpeg did not start: {exc}") from exc
    handle.close()

    _sessions[session] = {"pid": proc.pid, "dir": directory, "last": time.time(), "log": log, "proc": proc}

    return {"session": session, "playlist": f"/hls/{session}/index.m3u8"}


async def hls_file(session: str, name: str) -> Response:
    """A playlist or segment for a live session."""
    entry = _sessions.get(session)
    if entry is None:
        raise HTTPException(404, "Unknown session")
    if name != "index.m3u8" and not re.fullmatch(r"seg\d{5}\.ts", name):
        raise HTTPException(404, "No such file")
    entry["last"] = time.time()
    target = (entry["dir"] / name).resolve()
    if not target.is_relative_to(entry["dir"].resolve()):
        raise HTTPException(404, "No such file")
    if not target.is_file():
        # a segment can be requested a beat before ffmpeg writes it
        for _ in range(40):
            if target.is_file():
                break
            if entry["proc"].returncode not in (None, 0):
                raise HTTPException(500, f"ffmpeg failed, see {entry['log']}")
            await asyncio.sleep(0.1)
        if not target.is_file():
            raise HTTPException(404, "Not ready")
    mtype = "application/vnd.apple.mpegurl" if name.endswith(".m3u8") else "video/mp2t"
    return FileResponse(target, media_type=mtype, headers={"Cache-Control": "no-store"})


async def stop_session(session: str) -> dict[str, Any]:
    """Kill a session and delete its segments."""
    entry = _sessions.pop(session, None)
    if entry is None:
        raise HTTPException(404, "Unknown session")
    _kill(entry)
    await asyncio.to_thread(shutil.rmtree, entry["dir"], True)
    return {"ok": True}


# --------------------------------------------------------------- lifecycle


def _clear() -> None:
    """Kill every session and empty the HLS root."""
    for entry in list(_sessions.values()):
        _kill(entry)
        shutil.rmtree(entry["dir"], ignore_errors=True)
    _sessions.clear()
    shutil.rmtree(HLS_ROOT, ignore_errors=True)


async def startup() -> None:
    """Drop leftovers from a previous run and start the TTL reaper."""
    global _reaper
    await asyncio.to_thread(_clear)
    if _reaper is not None and not _reaper.done():
        _reaper.cancel()
    _reaper = asyncio.create_task(_reap_forever())


async def shutdown() -> None:
    """Kill the reaper and every ffmpeg still writing."""
    global _reaper
    if _reaper is not None:
        _reaper.cancel()
        _reaper = None
    await asyncio.to_thread(_clear)


atexit.register(_clear)
