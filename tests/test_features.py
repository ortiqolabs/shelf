import os
import sys
from types import SimpleNamespace

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from shelf import config, media, profiles, settings, web  # noqa: E402


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    monkeypatch.setattr(media, "MATCHES_PATH", tmp_path / "matches.json")
    monkeypatch.setattr(media, "TMDB_ENV", tmp_path / "no-tmdb.env")
    monkeypatch.setattr(media, "OMDB_ENV", tmp_path / "no-omdb.env")
    monkeypatch.setattr(media, "HLS_ROOT", tmp_path / "hls")
    monkeypatch.setattr(media, "THUMB_ROOT", tmp_path / "thumbs")
    monkeypatch.setattr(media, "ART_ROOT", tmp_path / "art")
    monkeypatch.setattr(media, "download_dir", lambda: tmp_path / "download")
    monkeypatch.setattr(config, "PROFILES_FILE", tmp_path / "profiles.json")
    monkeypatch.setattr(config, "APP_SETTINGS", tmp_path / "settings.json")
    monkeypatch.setattr(config, "TOKEN", "")
    monkeypatch.setattr(media, "ffprobe_bin", lambda: None)
    monkeypatch.delenv("TMDB_API_KEY", raising=False)
    monkeypatch.delenv("SHELF_OMDB_KEY", raising=False)
    media._probe_cache.clear()
    media._probe_disk = None
    media._library_cache.update(key=None, at=0.0, data=None)
    media._matches = None
    media._offline["until"] = 0.0
    media._sessions.clear()
    profiles_mod_file = config.PROFILES_FILE
    assert profiles_mod_file == tmp_path / "profiles.json"
    yield


def make_file(name, data=b"0123456789" * 10):
    root = media.download_dir()
    root.mkdir(parents=True, exist_ok=True)
    path = root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return path, media.item_id(path.relative_to(root).as_posix())


def test_library_groups_show_folders_and_seasons():
    make_file("Movies/Dune.2021.mp4")
    _, e1 = make_file("Shows/Severance/Season 1/Severance.S01E01.720p.mp4")
    _, e2 = make_file("Shows/Severance/Season 1/Severance.S01E02.720p.mp4")
    make_file("Shows/Severance/Season 2/Severance.S02E01.mp4")
    body = TestClient(web.app).get("/api/library").json()
    assert [m["title"] for m in body["movies"]] == ["Dune"]
    assert len(body["shows"]) == 1
    show = body["shows"][0]
    assert show["title"] == "Severance"
    assert show["episodeCount"] == 3
    assert [s["season"] for s in show["seasons"]] == [1, 2]
    episodes = show["seasons"][0]["episodes"]
    assert [e["id"] for e in episodes] == [e1, e2]
    assert [e["episode"] for e in episodes] == [1, 2]
    assert episodes[0]["showId"] == show["id"]
    assert episodes[0]["episodeTitle"] == "Episode 1"
    detail = TestClient(web.app).get(f"/api/show/{show['id']}")
    assert detail.status_code == 200
    assert detail.json()["show"]["title"] == "Severance"


def test_library_skips_trailers_samples_and_extras():
    make_file("Blind Game (2026) 2160p/Blind Game (2026) 2160p.mkv")
    make_file("Blind Game (2026) 2160p/Trailers/Blind Game (2026)-trailer.mkv")
    make_file("Blind Game (2026) 2160p/Sample/sample.mkv")
    make_file("Other Film (2026)-trailer.mkv")
    make_file("Other Film (2026)-sample.mkv")
    make_file("Other Film (2026).mkv")
    body = TestClient(web.app).get("/api/library").json()
    titles = sorted(m["title"] for m in body["movies"])
    assert titles == ["Blind Game", "Other Film"]
    assert len(body["movies"]) == 2


def test_root_episode_files_form_a_show():
    make_file("Severance.S01E01.mp4")
    make_file("Severance.S01E02.mp4")
    body = TestClient(web.app).get("/api/library").json()
    assert body["movies"] == []
    assert len(body["shows"]) == 1
    assert body["shows"][0]["title"] == "Severance"
    assert body["shows"][0]["episodeCount"] == 2


def test_profiles_lifecycle_progress_and_list():
    client = TestClient(web.app)
    assert client.get("/api/profiles").json()["profiles"] == []
    created = client.post("/api/profiles", json={"name": "Arnav", "avatar": "robot"})
    assert created.status_code == 200
    profile = created.json()["profile"]
    pid = profile["id"]
    assert profile["name"] == "Arnav"

    bad = client.post("/api/profiles", json={"name": "", "avatar": "robot"})
    assert bad.status_code == 400
    bad_avatar = client.post("/api/profiles", json={"name": "X", "avatar": "nope"})
    assert bad_avatar.status_code == 400

    item_id = "a" * 16
    added = client.put(f"/api/profiles/{pid}/list/{item_id}")
    assert added.status_code == 200
    assert added.json()["list"] == [item_id]
    client.put(f"/api/profiles/{pid}/list/{item_id}")
    assert client.get(f"/api/profiles/{pid}/state").json()["list"] == [item_id]
    removed = client.delete(f"/api/profiles/{pid}/list/{item_id}")
    assert removed.json()["list"] == []

    saved = client.put(
        f"/api/profiles/{pid}/progress/{item_id}",
        json={"position": 600, "duration": 3600},
    )
    assert saved.status_code == 200
    assert saved.json()["progress"][item_id]["position"] == 600

    done = client.put(
        f"/api/profiles/{pid}/progress/{item_id}",
        json={"position": 3550, "duration": 3600},
    )
    assert item_id not in done.json()["progress"]
    assert item_id in done.json()["watched"]

    nan = client.put(
        f"/api/profiles/{pid}/progress/{item_id}",
        json={"position": 10, "duration": 100},
    )
    assert nan.status_code == 200
    assert client.put(
        f"/api/profiles/{pid}/progress/{item_id}",
        json={"position": "not-a-number"},
    ).status_code == 422

    avatar = client.get("/api/avatar/robot.svg")
    assert avatar.status_code == 200
    assert avatar.headers["content-type"].startswith("image/svg+xml")
    assert client.get("/api/avatar/unknown.svg").status_code == 404

    assert client.delete(f"/api/profiles/{pid}").status_code == 200
    assert client.get("/api/profiles").json()["profiles"] == []


def test_settings_app_fields_validate_and_persist():
    client = TestClient(web.app)
    web.aria2 = SimpleNamespace()  # settings only touches aria2 for download fields
    response = client.put("/api/settings", json={
        "player": "inbuilt",
        "serverUrl": "https://shelf.example.com/",
        "autoUpdate": False,
    })
    assert response.status_code == 200
    body = response.json()
    assert body["player"] == "inbuilt"
    assert body["serverUrl"] == "https://shelf.example.com"
    assert body["autoUpdate"] is False
    assert body["version"] == config.VERSION

    for payload in (
        {"player": "mpv"},
        {"serverUrl": "javascript:alert(1)"},
        {"serverUrl": "ftp://host"},
        {"autoUpdate": "yes"},
    ):
        assert client.put("/api/settings", json=payload).status_code == 400

    assert settings.app_settings()["player"] == "inbuilt"

    for value, expected in (
        ("100.64.1.2:5000", "http://100.64.1.2:5000"),
        ("192.168.1.11:7020", "http://192.168.1.11:7020"),
        ("http://192.168.1.11:5000/", "http://192.168.1.11:5000"),
        ("https://shelf.example.com", "https://shelf.example.com"),
        ("[fd00::1]:5000", "http://[fd00::1]:5000"),
        ("raspi.local:5000", "http://raspi.local:5000"),
    ):
        saved = client.put("/api/settings", json={"serverUrl": value})
        assert saved.status_code == 200, value
        assert saved.json()["serverUrl"] == expected
    for bad in ("http://", "http://host:99999", "http://user:pass@host", "ftp://10.0.0.2"):
        assert client.put("/api/settings", json={"serverUrl": bad}).status_code == 400, bad


def test_default_player_is_vlc():
    assert settings.app_settings()["player"] == "vlc"
    assert settings.app_settings()["autoUpdate"] is True


def test_security_headers_and_cross_origin_block():
    client = TestClient(web.app)
    response = client.get("/api/health")
    assert response.status_code == 200
    assert "default-src 'self'" in response.headers["content-security-policy"]
    assert response.headers["x-content-type-options"] == "nosniff"
    assert response.headers["referrer-policy"] == "no-referrer"
    blocked = client.post("/api/add", json={"url": "https://example.com/a.mkv"},
                          headers={"Origin": "https://evil.example"})
    assert blocked.status_code == 403


def test_add_rejects_local_and_unknown_schemes():
    client = TestClient(web.app)
    for link in ("file:///etc/passwd", "ftp://host/x", "/etc/passwd", "javascript:alert(1)"):
        response = client.post("/api/add", json={"url": link})
        assert response.status_code == 400, link


def test_art_proxy_rejects_other_hosts():
    client = TestClient(web.app)
    assert client.get("/api/art", params={"u": "http://127.0.0.1/secret"}).status_code == 400
    assert client.get("/api/art", params={"u": "https://evil.example/x.jpg"}).status_code == 400
    assert client.get("/api/art", params={"u": "https://image.tmdb.org.evil/x.jpg"}).status_code == 400


def test_playlist_and_token_in_media_url(monkeypatch):
    _, file_id = make_file("Film.mp4")
    client = TestClient(web.app)
    playlist = client.get(f"/api/playlist/{file_id}.m3u")
    assert playlist.status_code == 200
    assert "#EXTM3U" in playlist.text
    assert f"/api/stream/{file_id}" in playlist.text

    monkeypatch.setattr(config, "TOKEN", "s3cret")
    no_auth = client.get(f"/api/playlist/{file_id}.m3u")
    assert no_auth.status_code == 401
    tokens = client.get(f"/api/playlist/{file_id}.m3u?token=s3cret", follow_redirects=False)
    assert tokens.status_code == 200
    assert "token=s3cret" in tokens.text
    detail = client.get(f"/api/media/{file_id}?token=s3cret", follow_redirects=False)
    assert detail.status_code == 307 or detail.status_code == 200


def test_thumbnail_404_without_ffmpeg(monkeypatch):
    _, file_id = make_file("Film.mkv")
    monkeypatch.setattr(media, "ffmpeg_bin", lambda: None)
    assert TestClient(web.app).get(f"/api/thumb/{file_id}.jpg").status_code == 404


def test_rt_search_parser_and_original_language():
    page = """
    <search-page-media-row release-year="2010" start-year="" tomatometer-score="87" tomatometer-sentiment="POSITIVE">
      <a href="https://www.rottentomatoes.com/m/inception"><img alt="Inception"></a>
      <a data-qa="info-name" href="https://www.rottentomatoes.com/m/inception">Inception</a>
    </search-page-media-row>
    <search-page-media-row release-year="2020" start-year="" tomatometer-score="40">
      <a data-qa="info-name" href="https://www.rottentomatoes.com/m/inception_other">Inception</a>
    </search-page-media-row>
    """
    assert media._parse_rt_search(page, "Inception", 2010) == "87%"
    assert media._parse_rt_search(page, "Inception", 2020) == "40%"
    assert media._parse_rt_search(page, "Something Else", 2010) is None
    assert media._parse_rt_search("no rows", "Inception", 2010) is None

    meta = media._empty_metadata()
    media._apply_detail(meta, {"original_language": "hi", "overview": "x"}, "movie")
    assert meta["originalLanguage"] == "hi"
    assert meta["rtRating"] is None

    meta = media._empty_metadata()
    media._apply_detail(meta, {
        "poster_path": "/p.jpg",
        "images": {"backdrops": [
            {"file_path": "/bd.jpg", "width": 1920, "iso_639_1": "en"},
            {"file_path": "/bd2.jpg", "width": 1280, "iso_639_1": None},
        ]},
    }, "movie")
    assert meta["poster"] == f"{media.TMDB_IMAGE}/w342/p.jpg"
    assert meta["backdrop"] == f"{media.TMDB_IMAGE}/w780/bd.jpg"


def test_updater_version_comparison():
    from shelf import updater

    assert updater.newer("2.1.0", "2.0.0") is True
    assert updater.newer("2.0.0", "2.0.0") is False
    assert updater.newer("1.9.9", "2.0.0") is False
    assert updater.newer("v2.0.1", "2.0.0") is True
    assert updater.newer("", "2.0.0") is False
