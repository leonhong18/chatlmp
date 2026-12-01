"""The basemap archive's range route (`GET /tiles/basemap.pmtiles`) streams what it sends.

The route is an unguarded GET (a page on any origin may request it: a `<video src>` sends `Range: bytes=0-`), and it
read the whole requested range into memory before answering, so every such request held as much of the archive as it
asked for (hundreds of MB for the real archive). It now reads the range in chunks as it sends them. A malformed
suffix range (`bytes=-`) answered 500.
"""
from __future__ import annotations

import asyncio
import os
import tracemalloc

import pytest

SIZE = 16 * 1024 * 1024


@pytest.fixture
def archive(tmp_path, monkeypatch):
    from chatlmp.api import app as A

    p = tmp_path / "basemap.pmtiles"
    with open(p, "wb") as fh:
        fh.write(b"PMTiles\x03")
        fh.write(os.urandom(SIZE - 8))
    monkeypatch.setattr(A, "basemap_path", lambda: p)
    return p


def _get(headers: dict) -> tuple[int, dict, int, int]:
    """One request through the ASGI app, its body counted and dropped as it arrives: (status, headers, bytes, the peak
    of memory the request allocated)."""
    from chatlmp.api.app import app

    scope = {"type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1", "method": "GET", "scheme": "http",
             "path": "/tiles/basemap.pmtiles", "raw_path": b"/tiles/basemap.pmtiles", "query_string": b"",
             "root_path": "", "server": ("127.0.0.1", 8770), "client": ("127.0.0.1", 50000),
             "headers": [(k.lower().encode(), v.encode()) for k, v in {"host": "127.0.0.1:8770", **headers}.items()]}
    got = {"status": 0, "headers": {}, "bytes": 0, "asked": False}

    async def receive():  # the request once, then nothing until the client goes away (as a server's receive does)
        if not got["asked"]:
            got["asked"] = True
            return {"type": "http.request", "body": b"", "more_body": False}
        await asyncio.Event().wait()

    async def send(msg):
        if msg["type"] == "http.response.start":
            got["status"] = msg["status"]
            got["headers"] = {k.decode(): v.decode() for k, v in msg["headers"]}
        elif msg["type"] == "http.response.body":
            got["bytes"] += len(msg.get("body", b""))

    tracemalloc.start()
    try:
        tracemalloc.reset_peak()
        asyncio.run(app(scope, receive, send))
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    return got["status"], got["headers"], got["bytes"], peak


def test_a_whole_archive_range_is_streamed_not_read_into_memory(archive):
    """What a cross-site `<video src>` sends: the whole archive, which must not sit in the API's memory at once."""
    status, headers, n, peak = _get({"range": "bytes=0-", "sec-fetch-site": "cross-site", "sec-fetch-dest": "video",
                                     "origin": "https://example.org"})
    assert status == 206 and n == SIZE and headers["content-range"] == f"bytes 0-{SIZE - 1}/{SIZE}"
    assert peak < SIZE // 4, f"the request held {peak / 1e6:.1f} MB of a {SIZE / 1e6:.0f} MB archive"


def test_ranges_still_answer_byte_for_byte(archive):
    from fastapi.testclient import TestClient

    from chatlmp.api.app import app

    data = archive.read_bytes()
    c = TestClient(app, base_url="http://127.0.0.1")
    for rng, want in (("bytes=0-99", data[:100]), ("bytes=100-", data[100:]), ("bytes=-50", data[-50:]),
                      (f"bytes=5-{SIZE * 2}", data[5:])):
        r = c.get("/tiles/basemap.pmtiles", headers={"Range": rng})
        assert r.status_code == 206 and r.content == want, rng
        assert int(r.headers["content-length"]) == len(want)
    assert c.get("/tiles/basemap.pmtiles", headers={"Range": f"bytes={SIZE}-"}).status_code == 416
    assert c.head("/tiles/basemap.pmtiles", headers={"Range": "bytes=0-9"}).status_code == 206


def test_a_malformed_suffix_range_is_refused_not_an_error(archive):
    from fastapi.testclient import TestClient

    from chatlmp.api.app import app

    c = TestClient(app, base_url="http://127.0.0.1")
    for rng in ("bytes=-", "bytes=-0"):
        assert c.get("/tiles/basemap.pmtiles", headers={"Range": rng}).status_code == 416, rng
