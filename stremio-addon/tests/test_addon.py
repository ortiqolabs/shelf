"""Addon route and security checks (pytest collects these too)."""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

import app  # noqa: E402


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    root = tmp_path / "library"
    (root / "Shows" / "Severance" / "Season 1").mkdir(parents=True)
    (root / "Shows" / "Severance" / "Season 1" / "Severance.S01E01.mkv").write_bytes(b"x" * 32)
    (root / "Shows" / "Severance" / "Season 1" / "Severance.S01E02.mkv").write_bytes(b"x" * 32)
    (root / "Dune.2021.mkv").write_bytes(b"y" * 32)
    monkeypatch.setattr(app, "ROOT", os.path.realpath(str(root)))
    monkeypatch.setattr(app, "CACHE", str(tmp_path / "cache"))
    monkeypatch.setattr(app, "MATCH", str(tmp_path / "cache" / "matches.json"))
    monkeypatch.setattr(app, "_matches", None)
    monkeypatch.setattr(app, "SECRET_PATH", str(tmp_path / "secret"))
    monkeypatch.setattr(app, "_client", app.httpx.AsyncClient(timeout=0.1))
    app._hits.clear()
    yield


def test_manifest_and_configure_have_security_headers():
    client = TestClient(app.app)
    manifest = client.get("/manifest.json").json()
    assert manifest["version"] == app.APP_VERSION
    page = client.get("/configure")
    assert page.status_code == 200
    assert "Content-Security-Policy" in page.headers
    assert page.headers["x-content-type-options"] == "nosniff"
    assert page.headers["x-frame-options"] == "DENY"


def test_recursive_show_detection_and_episode_lookup():
    client = TestClient(app.app)
    catalog = client.get("/catalog/series/shelf.json").json()["metas"]
    assert [m["name"] for m in catalog] == ["Severance"]
    mid = catalog[0]["id"]
    meta = client.get(f"/meta/series/{mid}.json").json()["meta"]
    assert len(meta["videos"]) == 2
    episode_id = meta["videos"][0]["id"]
    streams = client.get(f"/stream/series/{episode_id}.json").json()["streams"]
    assert streams
    assert any(s.get("url", "").startswith("http") for s in streams)


def test_stream_exposes_vlc_and_direct_streams():
    client = TestClient(app.app)
    movie = client.get("/catalog/movie/shelf.json").json()["metas"][0]
    streams = client.get(f"/stream/movie/{movie['id']}.json").json()["streams"]
    names = [s["name"] for s in streams]
    assert "Shelf" in names and "Shelf · VLC" in names
    assert any(s.get("externalUrl", "").startswith("vlc://") for s in streams)
    assert names[0] == "Shelf"  # Stremio's own player is the default


def test_poster_traversal_is_rejected():
    client = TestClient(app.app)
    assert client.get("/poster/..%2F..%2Fetc%2Fpasswd.png").status_code == 404
    assert client.get("/poster/not-a-hash.png").status_code == 404


def test_signed_request_tokens_and_invalid_requests():
    client = TestClient(app.app)
    token = app.sign_request({"k": "movie", "n": "Dune", "y": "2021", "i": "tt1160419"})
    assert app.verify_request(token)["i"] == "tt1160419"
    assert app.verify_request(token + "x") is None
    assert client.request("GET", "/request/tampered.token").status_code == 400
    meta = client.get(f"/meta/movie/{app.REQUEST_PREFIX}{token}.json")
    assert meta.status_code == 200
    stream = client.get(f"/stream/movie/{app.REQUEST_PREFIX}{token}.json").json()["streams"]
    assert stream[0]["title"].startswith("Start download")
    fresh = stream[0]["externalUrl"].split("/request/", 1)[1]
    assert app.verify_request(fresh, max_age=60)["n"] == "Dune"


def test_cross_origin_mutation_is_blocked():
    client = TestClient(app.app)
    response = client.post("/update/apply", headers={"Origin": "https://evil.example"})
    assert response.status_code == 403


def test_health_does_not_leak_paths():
    client = TestClient(app.app)
    body = client.get("/health").json()
    assert body["ok"] is True
    assert "root" not in body
    assert "hidden" not in body


def test_subs_rejects_non_subtitle_files():
    client = TestClient(app.app)
    movie = client.get("/catalog/movie/shelf.json").json()["metas"][0]
    assert client.get(f"/subs/{movie['id']}/Dune.2021.mkv").status_code == 404


def test_magnet_builder_validates_hashes():
    assert app._magnet_from_stream({"infoHash": "bad hash"}) == ""
    magnet = app._magnet_from_stream({
        "infoHash": "a" * 40,
        "behaviorHints": {"filename": "Dune 2021 1080p.mkv"},
    })
    assert magnet.startswith("magnet:?xt=urn:btih:" + "a" * 40)
    assert "dn=Dune%202021%201080p.mkv" in magnet


def test_request_download_starts_and_reports_progress(monkeypatch):
    async def fake_resolve(payload):
        return "magnet:?xt=urn:btih:" + "b" * 40, "Dune 1080p"

    async def fake_rpc(method, params=None):
        if method == "aria2.addUri":
            assert params and params[0][0].startswith("magnet:?")
            return "0123456789abcdef"
        if method == "aria2.tellStatus":
            return {
                "gid": "0123456789abcdef",
                "status": "active",
                "totalLength": "1000",
                "completedLength": "400",
                "downloadSpeed": "2048",
                "errorMessage": "",
                "files": [{"path": "/media/Dune.mkv"}],
            }
        return None

    monkeypatch.setattr(app, "resolve_download", fake_resolve)
    monkeypatch.setattr(app, "aria2_rpc", fake_rpc)
    token = app.sign_request({"k": "movie", "n": "Dune", "y": "2021", "i": "tt1160419"})
    client = TestClient(app.app)
    page = client.get(f"/request/{token}")
    assert page.status_code == 200
    assert "Download started" in page.text
    assert "Dune" in page.text
    progress = client.get("/progress/0123456789abcdef.json").json()
    assert progress["bucket"] == "active"
    assert progress["percent"] == 40.0
    assert progress["name"] == "Dune.mkv"


def test_configure_accepts_bare_ip_and_host_port():
    client = TestClient(app.app)
    page = client.get("/configure", params={"server": "100.64.1.2:7020", "name": "Shelf"})
    assert page.status_code == 200
    assert "http://100.64.1.2:7020/c/" in page.text
    page = client.get("/configure", params={"server": "192.168.1.11:5000"})
    assert "http://192.168.1.11:5000/c/" in page.text
    page = client.get("/configure", params={"server": "ftp://evil"})
    assert "ftp://evil" not in page.text


def test_imdb_stream_plays_library_copy_or_fetches(monkeypatch):
    async def fake_cover(kind, title, year, key=None):
        return {"id": "tt1160419" if title == "Dune" else "", "poster": ""}

    async def fake_source(payload):
        return "magnet:?xt=urn:btih:" + "c" * 40, "x", {"infoHash": "C" * 40, "fileIdx": 2}

    queued = []

    async def fake_rpc(method, params=None):
        queued.append(method)
        return "0123456789abcdef"

    monkeypatch.setattr(app, "find_cover", fake_cover)
    monkeypatch.setattr(app, "best_source", fake_source)
    monkeypatch.setattr(app, "aria2_rpc", fake_rpc)
    client = TestClient(app.app)
    assert "tt" in client.get("/manifest.json").json()["resources"][2]["idPrefixes"]

    have = client.get("/stream/movie/tt1160419.json").json()["streams"]
    assert any(s.get("url", "").count("/play/") for s in have)

    missing = client.get("/stream/movie/tt0000001.json").json()["streams"]
    assert len(missing) == 1 and "/fetch/" in missing[0]["url"]
    fetch_path = missing[0]["url"].split("testserver", 1)[-1]
    first = client.get(fetch_path, follow_redirects=False)
    assert first.status_code == 302
    assert first.headers["location"] == app.LOCAL_STREAMER + "/" + "c" * 40 + "/2"
    again = client.get(fetch_path, follow_redirects=False)
    assert again.status_code == 302 and queued.count("aria2.addUri") == 1
    assert client.get("/fetch/forged.token", follow_redirects=False).status_code == 400
    assert client.get("/stream/series/tt1160419:1:1.json").json()["streams"] == []


def test_configure_offers_one_tap_account_install(monkeypatch):
    monkeypatch.setattr(app, "reachable_ips", lambda: [("Home network", "192.168.1.11"), ("Meshnet", "100.119.70.72")])
    client = TestClient(app.app)
    page = client.get("/configure", headers={"host": "192.168.1.11:7020"}).text
    assert "Use Home network" in page and "Use Meshnet" in page
    assert "100.119.70.72:7020" in page and "This address" not in page  # same as the home entry
    data = page.split('id="targets-data">', 1)[1].split("</script>", 1)[0]
    import json as _json
    targets = _json.loads(data)
    assert [t["label"] for t in targets] == ["Home network", "Meshnet"]
    assert targets[1]["url"].startswith("http://100.119.70.72:7020/c/")
    # the local manifest for the meshnet target carries meshnet URLs
    man = client.get(targets[1]["local"], headers={"host": "192.168.1.11:7020"}).json()
    assert man["id"] == "org.shelf.media" and man["logo"].startswith("http://100.119.70.72:7020/")


def test_bare_address_sends_browsers_to_settings():
    client = TestClient(app.app)
    res = client.get("/", headers={"accept": "text/html"}, follow_redirects=False)
    assert res.status_code == 302 and res.headers["location"].endswith("/configure")
    assert client.get("/", headers={"accept": "application/json"}).json()["configure"].endswith("/configure")


def test_reachable_ips_skips_containers(monkeypatch):
    sample = (
        "1: lo    inet 127.0.0.1/8 scope host lo\n"
        "3: wlan0    inet 192.168.1.11/24 brd 192.168.1.255 scope global wlan0\n"
        "4: docker0    inet 172.17.0.1/16 scope global docker0\n"
        "5: br-7f291cd9ebd2    inet 172.18.0.1/16 scope global br-7f\n"
        "9: nordlynx    inet 100.119.70.72/10 scope global nordlynx\n"
    )
    monkeypatch.setattr(app.subprocess, "run", lambda *a, **k: type("R", (), {"stdout": sample})())
    assert app.reachable_ips() == [("Home network", "192.168.1.11"), ("Meshnet", "100.119.70.72")]
