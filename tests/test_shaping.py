import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from shelf.aria2 import name_of, shape, summary  # noqa: E402


def test_single_file_uses_the_file_name():
    item = {"gid": "a", "status": "active", "files": [{"path": "/media/Movies_and_Shows/Film.mkv"}]}
    assert name_of(item) == "Film.mkv"


def test_torrent_uses_the_torrent_name():
    item = {"gid": "b", "status": "active", "bittorrent": {"info": {"name": "Show Pack"}}}
    assert name_of(item) == "Show Pack"


def test_multi_file_uses_the_folder():
    item = {
        "gid": "c",
        "status": "active",
        "files": [
            {"path": "/media/Movies_and_Shows/Show Pack/ep1.mkv"},
            {"path": "/media/Movies_and_Shows/Show Pack/ep2.mkv"},
        ],
    }
    assert name_of(item) == "Show Pack"


def test_missing_metadata_falls_back_to_the_link():
    item = {
        "gid": "d",
        "status": "error",
        "files": [{"path": "", "uris": [{"uri": "https://host/file.bin"}]}],
    }
    assert name_of(item) == "file.bin"


def test_shape_maps_status_to_bucket_and_percent():
    item = {
        "gid": "e",
        "status": "complete",
        "totalLength": "200",
        "completedLength": "50",
        "downloadSpeed": "10",
        "files": [{"path": "/media/Movies_and_Shows/x.bin"}],
    }
    shaped = shape(item)
    assert shaped["bucket"] == "done"
    assert shaped["percent"] == 25.0
    assert shaped["down"] == 10


def test_summary_counts_buckets():
    items = [{"bucket": "active"}, {"bucket": "active"}, {"bucket": "done"}, {"bucket": "failed"}]
    assert summary(items) == {"active": 2, "queued": 0, "done": 1, "failed": 1}


def test_metadata_stage_is_named_and_hidden_after_handoff():
    import asyncio
    from shelf.aria2 import Aria2

    meta = {"gid": "m1", "status": "active", "files": [{"path": "[METADATA]abc", "uris": [
        {"uri": "magnet:?xt=urn:btih:abc&dn=Big+Buck+Bunny"}]}]}
    assert name_of(meta) == "Big Buck Bunny"
    assert name_of({"gid": "m2", "files": [{"path": "[METADATA]abc", "uris": []}]}) == "Fetching torrent info"

    done_meta = {**meta, "status": "complete", "followedBy": ["r1"]}
    real = {"gid": "r1", "status": "active", "following": "m1", "files": [{"path": "/d/Bunny.mkv"}]}

    class Fake(Aria2):
        async def call(self, method, params=None):
            return {"aria2.tellActive": [real], "aria2.tellStopped": [done_meta]}.get(method, [])

    rows = asyncio.run(Fake(url="http://x", secret="s").collect())["items"]
    assert [r["gid"] for r in rows] == ["r1"]
