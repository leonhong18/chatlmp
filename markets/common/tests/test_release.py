"""The network release: pack a made-up build, fetch it over a local HTTP server and a file URL, and refuse tampered,
unsafe, enriched or unreleased assets, builds with replaced tables or no sources, and an install over the user's files.
Offline: the only server is one this module starts on 127.0.0.1. Every build, case, source and file here is invented."""
from __future__ import annotations

import functools
import gzip
import hashlib
import http.server
import io
import json
import os
import subprocess
import sys
import tarfile
import threading
from pathlib import Path

import numpy as np
import pytest

from chatlmp import config
from chatlmp_markets import release
from chatlmp_markets.release import ReleaseError, layout

EAST_FOLDERS = ("core",) + tuple(f"slices/{m}{s}" for m in ("pjm", "miso", "spp", "nyiso", "ieso") for s in ("", "-ac"))


@pytest.fixture(autouse=True)
def no_committed(tmp_path, monkeypatch) -> Path:
    """The packer's committed verification files read from an empty folder of this test's own (as an installed wheel
    has none), so no test depends on the checkout's `markets/<m>/verification.json`; a test adds its own there."""
    from chatlmp_markets.release import packer

    d = tmp_path / "committed"
    (d / "common" / "src" / "chatlmp_markets").mkdir(parents=True)
    monkeypatch.setattr(packer, "COMMITTED", d)
    return d


@pytest.fixture
def root(tmp_path, monkeypatch) -> Path:
    """`data_root()` in this test's own data directory, and no pins or builders left over from another test."""
    monkeypatch.setattr(config, "DATA", tmp_path / "data")
    monkeypatch.setattr(layout, "_REGISTERED", {})
    monkeypatch.setattr(layout, "_BUILDERS", {})
    monkeypatch.setattr(layout, "_BUILDER_SOURCES", {})
    monkeypatch.setattr(layout, "_USAGE", {})
    return release.data_root()


# an invented source a registered builder declares, under a licence that asks for a credit
CC_SOURCE = {"id": "invented-cc", "name": "Invented ratings table", "licence": "CC-BY-4.0",
             "attribution": "Invented Co-op, CC-BY-4.0", "url": "https://example.org/invented", "use": "line ratings"}


def _case(folder: Path, cid: str) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    np.savez_compressed(folder / "case.npz", bus=np.arange(26.0).reshape(2, 13))
    (folder / "case.json").write_text(json.dumps({"id": cid, "meta": {}}))
    (folder / "report.json").write_text(json.dumps({"buses": 2}))
    (folder / "dc_ties.csv").write_text("a,b\n")  # a build's other output: never packed


INPUTS = {"gpkg": {"file": "power.gpkg", "vintage": None}, "eia860": {"file": "eia8602025.zip", "vintage": "2025"},
          "eia861": {"file": "f8612025.zip", "vintage": "2025"}, "eia930": {"file": "EIA930_INTERCHANGE_2026_Jan_Jun.csv",
                                                                           "vintage": "2026"},
          "census_counties": {"file": "2024_Gaz_counties_national.zip", "vintage": "2024"}}


def fake_east(base: Path, *, enriched=(), with_key: bool = True, replaced=None) -> Path:
    d = base / "east"
    for rel in EAST_FOLDERS:
        _case(d / rel, rel)
    report = {"stages": ["core"], "osm_extract": "2026-10-08", "built": "2026-11-30", "inputs": INPUTS}
    if with_key:
        report["enriched"] = list(enriched)
        report["replaced"] = list(replaced or ())
    (d / "run_report.json").write_text(json.dumps(report))
    (d / "assignment").mkdir()
    (d / "assignment" / "evidence.parquet").write_bytes(b"not packed")
    return d


def fake_ercot(base: Path, *, sources=True) -> Path:
    d = base / "ercot"
    _case(d / "core", "ercot")
    (d / "core" / "ATTRIBUTION.txt").write_text("Invented Co-op, CC-BY-4.0\n")
    report = {"enriched": []}
    if sources:
        report["sources"] = [CC_SOURCE]
    (d / "report.json").write_text(json.dumps(report))
    return d


def _sha(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


def _listing(p: Path) -> list[str]:
    return sorted(str(q.relative_to(p)) for q in p.rglob("*")) if p.exists() else []


@pytest.fixture
def packed(tmp_path) -> tuple[Path, dict]:
    out = tmp_path / "dist"
    pins = release.pack({"east": fake_east(tmp_path / "build"), "west": None}, out, release="2026.11.30")
    return out, pins


@pytest.fixture
def server(packed):
    """The packed assets over HTTP on 127.0.0.1 (an ephemeral port, one thread)."""
    out, _ = packed
    handler = functools.partial(_Quiet, directory=str(out))
    httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    t = threading.Thread(target=httpd.serve_forever, daemon=True)
    t.start()
    yield f"http://127.0.0.1:{httpd.server_address[1]}"
    httpd.shutdown()
    httpd.server_close()


class _Quiet(http.server.SimpleHTTPRequestHandler):
    def log_message(self, *args):
        pass


# ---- pack ------------------------------------------------------------------------------------------------------------
def test_pack_writes_one_deterministic_asset_per_market_and_its_pins(tmp_path, packed):
    out, pins = packed
    assert set(pins["assets"]) == {"pjm", "miso", "nyiso", "ieso", "east"}
    assert set(pins["skipped"]) == {"spp", "caiso", "west", "ercot"}  # spp needs the West build too
    assert json.loads((out / "pins.json").read_text()) == pins
    pin = pins["assets"]["pjm"]
    tarball = out / pin["file"]
    assert pin["file"] == "chatlmp-network-pjm-2026.11.30.tar.gz"
    assert pin == {"file": pin["file"], "sha256": _sha(tarball), "bytes": tarball.stat().st_size}
    with tarfile.open(tarball) as tar:
        members = tar.getmembers()
        names = [m.name for m in members]
        assert names == sorted(names)
        assert set(names) == {"pjm", "pjm/ATTRIBUTION.md", "pjm/asset.json", "pjm/cases"} | {
            f"pjm/cases/{c}{f}" for c in ("pjm", "pjm-ac") for f in ("", "/case.npz", "/case.json", "/report.json")}
        assert all(m.mtime == 0 and m.uid == 0 and m.gid == 0 and m.uname == "" and m.gname == "" for m in members)
        info = json.loads(tar.extractfile("pjm/asset.json").read())
        attribution = tar.extractfile("pjm/ATTRIBUTION.md").read().decode()
        case = json.loads(tar.extractfile("pjm/cases/pjm/case.json").read())
        report = json.loads(tar.extractfile("pjm/cases/pjm/report.json").read())
    assert info["format"] == 1 and info["asset"] == "pjm" and info["release"] == "2026.11.30"
    assert info["built"] == "2026-11-30" and info["osm_extract"] == "2026-10-08" and info["licence"] == "ODbL-1.0"
    assert info["cases"] == {"pjm-osm": "cases/pjm", "pjm-ac-osm": "cases/pjm-ac"} and info["enriched"] == []
    # every file the asset holds, which a later fetch may replace and nothing else
    assert info["files"] == sorted(n.split("/", 1)[1] for n in names if n not in ("pjm", "pjm/asset.json") and
                                   not n.endswith(("/cases", "/pjm", "/pjm-ac")))
    # what the East build reads into the cases, with what each decides and its year; EIA-930 only checks the build
    assert [s["id"] for s in info["sources"]] == ["osm", "noaa-tiger", "eia-860", "eia-861", "census-gazetteer",
                                                  "chatlmp-tables-east"]
    assert all({"id", "name", "licence", "attribution", "url", "use", "vintage"} <= set(s) for s in info["sources"])
    assert info["sources"][-1]["url"] == layout.PROJECT_URL == "https://github.com/leonhong18/chatlmp"
    vintage = {s["id"]: s["vintage"] for s in info["sources"]}
    assert vintage["osm"] == "2026-10-08" and vintage["eia-860"] == "2025" and vintage["census-gazetteer"] == "2024"
    assert [s["id"] for s in info["checked_with"]] == ["eia-930"] and info["checked_with"][0]["vintage"] == "2026"
    assert "not for operational" in info["notice"] and "placeholder load" in info["notice"]
    assert "© OpenStreetMap contributors" in attribution and "https://opendatacommons.org/licenses/odbl/1-0/" in attribution
    assert "U.S. Energy Information Administration, Form EIA-860" in attribution and "U.S. Census Bureau" in attribution
    assert "Form EIA-860, Annual Electric Generator Report (2025)" in attribution
    assert "Used only to check the build" in attribution and "Generator, load and interchange" not in attribution
    assert "attribution only" not in attribution and "satisfies" not in attribution
    # the ODbL's produced-work notice is a duty, and its offer of an adapted database is stated (sections 4.3, 4.6)
    flat = attribution.replace("\n", " ")
    assert "must carry a notice that they contain information from OpenStreetMap" in flat
    assert "available under the ODbL 1.0" in flat and "offer their recipients that adapted database" in flat
    assert "should carry" not in flat and "sections 4.3 and 4.6" in flat
    # the East tables only, named by their files; and the Canada label's own sources
    assert "the Western outline" not in flat and "network/regions/operator_rules.csv" in flat
    assert "OpenStreetMap's boundary relations" in flat
    # EIA asks for the publication date: unrecorded here, so the page says where it is
    assert "EIA asks that a credit of its data include the publication date" in flat
    # a case taken out of the asset still carries the share-alike terms and the extract
    assert "Open Database License" in case["meta"]["terms"] and "2026-10-08" in case["meta"]["terms"]
    assert case["meta"]["osm_extract"] == "2026-10-08" and report["enriched"] == [] and report["buses"] == 2
    with gzip.open(out / pins["assets"]["east"]["file"]) as g, tarfile.open(fileobj=io.BytesIO(g.read())) as tar:
        assert json.loads(tar.extractfile("east/asset.json").read())["cases"] == {"east-osm": "cases/east"}
    again = release.pack({"east": tmp_path / "build" / "east"}, tmp_path / "dist2", release="2026.11.30")
    assert again["assets"] == pins["assets"]  # byte for byte the same
    # the build's own files are untouched: the stamps go into the asset only
    assert json.loads((tmp_path / "build" / "east" / "slices" / "pjm" / "case.json").read_text())["meta"] == {}


def test_no_source_is_an_iso():
    assert {s["licence"] for s in release.SOURCES} <= {"ODbL-1.0", "public-domain", "Apache-2.0"}
    credits = json.dumps([[s["id"], s["attribution"], s["url"]] for s in release.SOURCES]).lower()
    assert not any(w in credits for w in ("pjm", "miso", "caiso", "nyiso", "ieso", "ercot", "spp"))


def test_the_data_year_comes_from_eia_and_census_file_names():
    from chatlmp_markets.release import packer

    for name, year in [("eia8602025.zip", "2025"), ("f8612025.zip", "2025"), ("2024_Gaz_counties_national.zip", "2024"),
                       ("EIA930_INTERCHANGE_2026_Jan_Jun.csv", "2026"), ("power.gpkg", None), ("a_2025_2026.csv", None)]:
        assert layout.vintage(name) == year, name
    # a report that recorded the file but not its year still gets the year credited
    report = {"inputs": {"eia860": {"file": "eia8602025.zip", "vintage": None},
                         "eia930": {"file": "EIA930_INTERCHANGE_2025_Jul_Dec.csv, EIA930_INTERCHANGE_2026_Jan_Jun.csv"}}}
    assert packer._vintage(report, "eia-860", None) == "2025" and packer._vintage(report, "eia-930", None) == "2025, 2026"
    assert packer._vintage(report, "osm", "2026-10-08") == "2026-10-08" and packer._vintage({}, "eia-861", None) is None


def test_the_notice_says_what_the_cases_hold():
    for asset in ("pjm", "miso", "nyiso", "spp", "caiso", "ieso", "east", "west"):
        n = release.notice(asset)
        assert "placeholder load" in n and "EIA" in n and "not endorsed" in n or asset in ("east", "west")
        assert "generators from EIA" not in n
    assert "placeholder" not in release.notice("ercot") and "ATTRIBUTION.md" in release.notice("ercot")


def test_pack_refuses_a_build_with_a_replaced_table(tmp_path):
    east = fake_east(tmp_path / "build", replaced=["operator_rules"])
    with pytest.raises(ReleaseError, match="operator_rules") as e:
        release.pack({"east": east}, tmp_path / "dist", release="r1")
    assert e.value.kind == "enriched" and _listing(tmp_path / "dist") == []


def test_a_registered_build_must_name_its_sources(root, tmp_path):
    with pytest.raises(ReleaseError, match="names no sources") as e:
        release.pack({"ercot": fake_ercot(tmp_path / "a", sources=False)}, tmp_path / "dist", release="r1", assets=["ercot"])
    assert e.value.kind == "invalid" and _listing(tmp_path / "dist") == []
    with pytest.raises(ReleaseError):
        release.register_builder("ercot", lambda **k: None, sources=[{"id": "x"}])  # a source without its credit
    release.register_builder("ercot", lambda **k: None, sources=[CC_SOURCE])
    pins = release.pack({"ercot": fake_ercot(tmp_path / "b", sources=False)}, tmp_path / "dist", release="r1", assets=["ercot"])
    with tarfile.open(tmp_path / "dist" / pins["assets"]["ercot"]["file"]) as tar:
        names = tar.getnames()
        info = json.loads(tar.extractfile("ercot/asset.json").read())
        attribution = tar.extractfile("ercot/ATTRIBUTION.md").read().decode()
        case = json.loads(tar.extractfile("ercot/cases/ercot/case.json").read())
    assert [s["id"] for s in info["sources"]] == ["invented-cc"] and info["checked_with"] == []
    assert "Invented Co-op, CC-BY-4.0" in attribution and "used under CC-BY-4.0" in attribution
    assert "ercot/cases/ercot/ATTRIBUTION.txt" in names  # the build's own credits travel with its case
    assert case["meta"] == {}  # a registered builder's case is packed as it wrote it


def _verification_doc(publishable: bool = True, fingerprint: str = "0" * 64, market: str = "pjm") -> dict:
    """An invented verification document the verifier's schema accepts, measured on the case of `fingerprint`."""
    from chatlmp_markets.verify import schema as S

    checks = {c: S.not_measured(c, "invented") for c in S.CHECKS}
    doc = {"schema_version": S.SCHEMA_VERSION, "market": market, "name": market.upper(), "built": "2026-11-30T00:00:00Z",
           "case": {"id": "east-osm", "folder": "core", "fingerprint": fingerprint, "buses": 2, "branches": 1,
                    "generators": 0},
           "hour": None, "inputs": {}, "checks": checks, "labels": S.labels(checks), "publishable": publishable,
           "caveats": []}
    # the fields the verifier's current schema adds, each from its own helpers where it has one
    extra = {"label_meaning": S.meaning("PJM") if hasattr(S, "meaning") else "", "local_only": False,
             "notice": "An invented verification document, for this test only."}
    doc.update({k: v for k, v in extra.items() if k in S.JSON_SCHEMA["required"]})
    assert S.validate(doc) == [], S.validate(doc)  # the helper itself builds a document the verifier accepts
    return doc


def _core_fingerprint(east: Path) -> str:
    from chatlmp_markets.verify.caseio import fingerprint

    return fingerprint(east / "core")


def test_pack_takes_a_publishable_verification_of_these_builds_only(tmp_path):
    east = fake_east(tmp_path / "build")
    fp = _core_fingerprint(east)
    good, bad, other, wrong = (tmp_path / f"{n}.json" for n in ("good", "bad", "other", "wrong"))
    good.write_text(json.dumps(_verification_doc(fingerprint=fp)))
    bad.write_text(json.dumps(_verification_doc(publishable=False, fingerprint=fp)))
    other.write_text(json.dumps(_verification_doc()))  # measured on another build
    wrong.write_text(json.dumps(_verification_doc(fingerprint=fp, market="miso")))
    with pytest.raises(ReleaseError, match="not publishable"):
        release.pack({"east": east}, tmp_path / "dist", release="r1", assets=["pjm"], verification={"pjm": bad})
    (tmp_path / "broken.json").write_text("{}")
    with pytest.raises(ReleaseError, match="not a valid"):
        release.pack({"east": east}, tmp_path / "dist", release="r1", assets=["pjm"],
                     verification={"pjm": tmp_path / "broken.json"})
    with pytest.raises(ReleaseError, match="not packed here"):
        release.pack({"east": east}, tmp_path / "dist", release="r1", assets=["pjm"], verification={"miso": good})
    with pytest.raises(ReleaseError, match="measured another build"):
        release.pack({"east": east}, tmp_path / "dist", release="r1", assets=["pjm"], verification={"pjm": other})
    with pytest.raises(ReleaseError, match="the verification of 'miso', not of 'pjm'"):
        release.pack({"east": east}, tmp_path / "dist", release="r1", assets=["pjm"], verification={"pjm": wrong})
    assert _listing(tmp_path / "dist") == []  # every refusal comes before anything is written
    pins = release.pack({"east": east}, tmp_path / "dist", release="r1", assets=["pjm"], verification={"pjm": good})
    with tarfile.open(tmp_path / "dist" / pins["assets"]["pjm"]["file"]) as tar:
        assert json.loads(tar.extractfile("pjm/verification.json").read())["publishable"] is True
        info = json.loads(tar.extractfile("pjm/asset.json").read())
        attribution = tar.extractfile("pjm/ATTRIBUTION.md").read().decode()
    assert "verification.json" in info["files"] and "`verification.json` is the market's published" in attribution
    assert pins["verification"]["pjm"].startswith("packed: --verification pjm=")


def test_pack_carries_each_markets_committed_verification_of_this_build(tmp_path, no_committed):
    """With no --verification, a market asset gets the market's committed `markets/<m>/verification.json`, but only
    when it measured the builds packed: one of another build (a local build from other inputs) is left out, saying why."""
    east = fake_east(tmp_path / "build")
    for m, fp in (("pjm", _core_fingerprint(east)), ("miso", "0" * 64)):
        (no_committed / m).mkdir()
        (no_committed / m / "verification.json").write_text(json.dumps(_verification_doc(fingerprint=fp, market=m)))
    pins = release.pack({"east": east}, tmp_path / "dist", release="r1", assets=["pjm", "miso", "nyiso", "east"])
    assert pins["verification"]["pjm"] == "packed: the committed markets/pjm/verification.json"
    assert pins["verification"]["miso"].startswith("not packed: the committed markets/miso/verification.json "
                                                   "it measured another build")
    assert set(pins["verification"]) == {"pjm", "miso"}  # NYISO has none committed; the cores never get one
    names = {a: tarfile.open(tmp_path / "dist" / pins["assets"][a]["file"]).getnames() for a in ("pjm", "miso")}
    assert "pjm/verification.json" in names["pjm"] and "miso/verification.json" not in names["miso"]
    again = release.pack({"east": east}, tmp_path / "dist2", release="r1", assets=["pjm", "miso", "nyiso", "east"],
                         committed=False)
    assert again["verification"] == {} and again["assets"]["pjm"] != pins["assets"]["pjm"]


def test_a_packed_verification_gives_a_fetched_cases_notice_its_label(root, tmp_path, no_committed):
    """The packed layout end to end: the committed verification goes in at the asset's top, the asset is fetched, and
    the market's release case quotes its label (not "not measured"), as every other market's provider does."""
    from chatlmp_markets.release.cases import ReleaseCase
    from chatlmp_markets.verify import schema as S

    east = fake_east(tmp_path / "build")
    doc = _verification_doc(fingerprint=_core_fingerprint(east))
    (no_committed / "pjm").mkdir()
    (no_committed / "pjm" / "verification.json").write_text(json.dumps(doc))
    pins = release.pack({"east": east}, tmp_path / "dist", release="r1", assets=["pjm"])
    pin = pins["assets"]["pjm"]
    release.fetch("pjm", url=(tmp_path / "dist" / pin["file"]).as_uri(), sha256=pin["sha256"])
    assert (root / "pjm" / "verification.json").is_file()
    label = doc["labels"]["label"]
    assert label and S.labels(doc["checks"])["label"] == label
    for cid in ("pjm-osm", "pjm-ac-osm"):
        case = ReleaseCase(cid, "t", "d", asset="pjm", terms="invented terms")
        assert case.available() == (True, "")
        assert case.notice.startswith(release.notice("pjm"))
        assert f"Verification: {label}" in case.notice and not case.notice.endswith("not measured.")
        assert root / "pjm" / "verification.json" in case.sources()


@pytest.mark.parametrize("enriched, with_key", [(["pjm_bus_model"], True), ((), False)])
def test_pack_refuses_an_enriched_or_unknown_build(tmp_path, enriched, with_key):
    east = fake_east(tmp_path / "build", enriched=enriched, with_key=with_key)
    with pytest.raises(ReleaseError) as e:
        release.pack({"east": east}, tmp_path / "dist", release="r1")
    assert e.value.kind == "enriched"
    assert _listing(tmp_path / "dist") == []


def test_spp_packs_both_slices(tmp_path):
    west = tmp_path / "build" / "west"
    for rel in ("core", "slices/caiso", "slices/caiso-ac", "slices/spp-west", "slices/spp-west-ac"):
        _case(west / rel, rel)
    (west / "report.json").write_text(json.dumps({"enriched": [], "replaced": [], "core": {"osm_extract": "2026-10-08"}}))
    pins = release.pack({"east": fake_east(tmp_path / "build"), "west": west}, tmp_path / "dist", release="r1",
                        assets=["spp", "caiso"])
    with tarfile.open(tmp_path / "dist" / pins["assets"]["spp"]["file"]) as tar:
        info = json.loads(tar.extractfile("spp/asset.json").read())
    assert info["cases"] == {"spp-osm": "cases/spp", "spp-ac-osm": "cases/spp-ac", "spp-west-osm": "cases/spp-west",
                             "spp-west-ac-osm": "cases/spp-west-ac"}
    assert info["osm_extract"] == "2026-10-08"


# ---- fetch -----------------------------------------------------------------------------------------------------------
def test_fetch_over_http_and_a_file_url(root, packed, server):
    out, pins = packed
    pjm = pins["assets"]["pjm"]
    r = release.fetch("pjm", url=f"{server}/{pjm['file']}", sha256=pjm["sha256"])
    assert r["dir"] == str(root / "pjm") and r["sha256"] == pjm["sha256"] and r["bytes"] == pjm["bytes"]
    assert release.case_dir("pjm-osm") == root / "pjm" / "cases" / "pjm"
    assert (release.case_dir("pjm-osm") / "case.npz").is_file()
    assert release.asset_info("pjm")["release"] == "2026.11.30"
    assert release.case_dir("miso-osm") is None
    miso = pins["assets"]["miso"]
    release.fetch("miso", url=(out / miso["file"]).as_uri(), sha256=miso["sha256"])
    assert release.case_dir("miso-osm") == root / "miso" / "cases" / "miso"
    assert r["notice"] == release.notice("pjm") and r["attribution"] == str(root / "pjm" / "ATTRIBUTION.md")
    # the unpacked files carry the time they were unpacked, not the archive's 0
    assert min(p.stat().st_mtime for p in (root / "pjm").rglob("*")) > 1e9
    # a second fetch replaces the first in place and leaves nothing beside it; the asset's own files go with it
    (root / "pjm" / "ATTRIBUTION.md").write_text("edited")
    (root / "pjm" / "empty").mkdir()  # a folder with no file in it holds nothing to lose
    release.fetch("pjm", url=(out / pjm["file"]).as_uri(), sha256=pjm["sha256"])
    assert (root / "pjm" / "ATTRIBUTION.md").read_text() != "edited" and not (root / "pjm" / "empty").exists()
    assert sorted(p.name for p in root.iterdir()) == ["miso", "pjm"]
    # anything the asset did not write is the user's, at any depth (a verification result kept in a case folder, a
    # verification.json this asset did not pack, a package's inputs): the fetch refuses, naming it, rather than delete it
    for rel, named in [("cases/pjm/verification.json", "cases/pjm/verification.json"),
                       ("verification.json", "verification.json"), ("extract/mine.wkb", "extract/")]:
        mine = root / "pjm" / rel
        mine.parent.mkdir(parents=True, exist_ok=True)
        mine.write_bytes(b"the user's")
        with pytest.raises(ReleaseError) as e:
            release.fetch("pjm", url=(out / pjm["file"]).as_uri(), sha256=pjm["sha256"])
        assert e.value.kind == "unsafe" and f"holds {named}, which the asset installed there did not write" in str(e.value)
        assert named in e.value.fix and mine.read_bytes() == b"the user's"
        assert sorted(p.name for p in root.iterdir()) == ["miso", "pjm"]
        mine.unlink()
    release.fetch("pjm", url=(out / pjm["file"]).as_uri(), sha256=pjm["sha256"])  # moved out: the fetch goes ahead


def test_a_tampered_asset_is_refused_and_nothing_changes(root, packed, tmp_path):
    out, pins = packed
    pjm = pins["assets"]["pjm"]
    release.fetch("pjm", url=(out / pjm["file"]).as_uri(), sha256=pjm["sha256"])
    before = {p: p.read_bytes() for p in (root / "pjm").rglob("*") if p.is_file()}
    data = bytearray((out / pjm["file"]).read_bytes())
    data[len(data) // 2] ^= 0x01
    bad = tmp_path / "bad" / pjm["file"]
    bad.parent.mkdir()
    bad.write_bytes(bytes(data))
    with pytest.raises(ReleaseError) as e:
        release.fetch("pjm", url=bad.as_uri(), sha256=pjm["sha256"])
    assert e.value.kind == "checksum" and "does not match" in str(e.value)
    assert "check the --sha256 you gave" in e.value.fix  # a checksum the user typed is the likelier mistake
    assert sorted(p.name for p in root.iterdir()) == ["pjm"]
    assert {p: p.read_bytes() for p in (root / "pjm").rglob("*") if p.is_file()} == before
    # a pinned size is checked as it downloads: a longer file is refused before its checksum
    release.register_asset("pjm", {**pjm, "url": None})
    longer = tmp_path / "bad" / "longer.tar.gz"
    longer.write_bytes((out / pjm["file"]).read_bytes() + b"\0")
    with pytest.raises(ReleaseError, match="larger than"):
        release.fetch("pjm", url=longer.as_uri())
    assert sorted(p.name for p in root.iterdir()) == ["pjm"]


def _unreleased(monkeypatch) -> None:
    """`assets.json` as it was before a release: every pin empty (the shipped one is a published release's)."""
    doc = layout.shipped()
    empty = {**doc, "release": None, "base_url": None,
             "assets": {k: dict.fromkeys(layout.PIN_KEYS) for k in doc["assets"]}}
    monkeypatch.setattr(layout, "shipped", lambda: empty)


def test_the_shipped_pins_are_a_published_release():
    """Every asset of the layout is pinned to its file of one release, under that release's download address, with a
    sha256 and a size; the address is the project's own (GitHub's release downloads, the tag the release label)."""
    from chatlmp_markets.release.packer import asset_file

    shipped = layout.shipped()
    assert shipped["format"] == 1 and set(shipped["assets"]) == set(release.ASSETS)
    assert all(set(p) == {"file", "url", "sha256", "bytes"} for p in shipped["assets"].values())
    label = shipped["release"]
    assert isinstance(label, str) and layout.RELEASE.match(label) and layout.release_label() == label
    assert shipped["base_url"] == f"{layout.PROJECT_URL}/releases/download/{label}/"
    for name, pin in release.pins().items():
        assert pin["file"] == asset_file(name, label), name
        assert pin["url"] == shipped["base_url"] + pin["file"], name
        assert layout.SHA256.match(pin["sha256"]) and isinstance(pin["bytes"], int) and pin["bytes"] > 0, name


def test_an_unreleased_asset_is_refused_naming_build(root, monkeypatch):
    _unreleased(monkeypatch)
    for name in release.ASSETS:
        assert release.pins()[name]["sha256"] is None
        with pytest.raises(ReleaseError) as e:
            release.fetch(name)
        assert e.value.kind == "unreleased" and "markets build" in e.value.fix
    with pytest.raises(ReleaseError) as e:
        release.fetch("nowhere")
    assert e.value.kind == "unknown"
    assert _listing(root) == []


def test_a_build_that_records_no_extract_date_takes_the_date_packing_is_given(tmp_path):
    """A builder that records only the file it read ("GeoPackage <name>") gets the extract's date `--osm-extract` gives;
    a date the build's report records wins over it; with neither, the report's own words are kept."""
    def extract_of(build: Path, out: str, **kw) -> str | None:
        pins = release.pack({"ercot": build}, tmp_path / out, release="r1", assets=["ercot"], **kw)
        with tarfile.open(tmp_path / out / pins["assets"]["ercot"]["file"]) as tar:
            return json.loads(tar.extractfile("ercot/asset.json").read())["osm_extract"]

    ercot = fake_ercot(tmp_path / "b1")
    report = json.loads((ercot / "report.json").read_text())
    (ercot / "report.json").write_text(json.dumps({**report, "osm_extract": "GeoPackage invented.gpkg"}))
    assert extract_of(ercot, "d1", osm_extract="2026-10-08") == "2026-10-08"
    assert extract_of(ercot, "d2") == "GeoPackage invented.gpkg"
    (ercot / "report.json").write_text(json.dumps({**report, "osm_extract": "2026-09-01"}))
    assert extract_of(ercot, "d3", osm_extract="2026-10-08") == "2026-09-01"
    # a declared OpenStreetMap source with no vintage takes the extract's date, as the East and West builds' rows do
    osm = {"id": "osm", "name": "OpenStreetMap", "licence": "ODbL-1.0", "attribution": "© OpenStreetMap contributors",
           "url": "https://www.openstreetmap.org/copyright"}
    (ercot / "report.json").write_text(json.dumps({**report, "sources": [osm, CC_SOURCE],
                                                   "osm_extract": "GeoPackage invented.gpkg"}))
    pins = release.pack({"ercot": ercot}, tmp_path / "d4", release="r1", assets=["ercot"], osm_extract="2026-10-08")
    with tarfile.open(tmp_path / "d4" / pins["assets"]["ercot"]["file"]) as tar:
        sources = json.loads(tar.extractfile("ercot/asset.json").read())["sources"]
    assert [s.get("vintage") for s in sources] == ["2026-10-08", None]


def test_register_asset_adds_a_pin_fetch_uses(root, tmp_path):
    pins = release.pack({"ercot": fake_ercot(tmp_path / "build")}, tmp_path / "dist", release="r2", assets=["ercot"])
    pin = pins["assets"]["ercot"]
    release.register_asset("ercot", {**pin, "url": (tmp_path / "dist" / pin["file"]).as_uri()})
    assert release.pins()["ercot"]["sha256"] == pin["sha256"]
    r = release.fetch("ercot")
    assert r["cases"] == {"ercot-osm": "cases/ercot"}
    assert release.case_dir("ercot-osm") == root / "ercot" / "cases" / "ercot"
    with pytest.raises(ReleaseError):
        release.register_asset("ercot", {"sha256": "not hex"})


# ---- unsafe archives -------------------------------------------------------------------------------------------------
def _tar(path: Path, members: list[tuple[str, str, bytes | str]]) -> str:
    """A gzip tar of (name, kind, data or link target) members: its sha256."""
    with tarfile.open(path, "w:gz") as tar:
        for name, kind, data in members:
            ti = tarfile.TarInfo(name)
            if kind == "file":
                ti.size = len(data)
                tar.addfile(ti, io.BytesIO(data))
                continue
            ti.type = {"dir": tarfile.DIRTYPE, "sym": tarfile.SYMTYPE, "hard": tarfile.LNKTYPE,
                       "chr": tarfile.CHRTYPE, "fifo": tarfile.FIFOTYPE}[kind]
            if kind in ("sym", "hard"):
                ti.linkname = data
            tar.addfile(ti)
    return _sha(path)


ASSET_JSON = json.dumps({"format": 1, "asset": "pjm", "cases": {}}).encode()


@pytest.mark.parametrize("bad", [
    ("pjm/../x", "file", b"escape"),
    ("../x", "file", b"escape"),
    ("/pjm/x", "file", b"absolute"),
    ("pjm/link", "sym", "/etc/passwd"),
    ("pjm/rel-link", "sym", "../x"),
    ("pjm/hard", "hard", "pjm/asset.json"),
    ("pjm/dev", "chr", ""),
    ("pjm/fifo", "fifo", ""),
    ("other/x", "file", b"outside the top folder"),
    ("pjm/./x", "file", b"not normal"),
])
def test_an_unsafe_archive_is_refused(root, tmp_path, bad):
    root.mkdir(parents=True)
    (root / "keep").mkdir()
    path = tmp_path / "evil.tar.gz"
    sha = _tar(path, [("pjm", "dir", b""), ("pjm/asset.json", "file", ASSET_JSON), bad])
    with pytest.raises(ReleaseError) as e:
        release.fetch("pjm", url=path.as_uri(), sha256=sha)
    assert e.value.kind == "unsafe"
    assert _listing(root) == ["keep"]
    assert not (tmp_path / "x").exists() and not (tmp_path / "data" / "x").exists()


def test_an_archive_of_another_asset_is_refused(root, tmp_path):
    path = tmp_path / "miso.tar.gz"
    info = json.dumps({"format": 1, "asset": "miso", "cases": {}}).encode()
    sha = _tar(path, [("pjm", "dir", b""), ("pjm/asset.json", "file", info)])
    with pytest.raises(ReleaseError, match="not 'pjm'"):
        release.fetch("pjm", url=path.as_uri(), sha256=sha)
    assert _listing(root) == []
    # the whole archive under another asset's folder: named as that asset
    other = tmp_path / "ieso.tar.gz"
    sha = _tar(other, [("ieso", "dir", b""), ("ieso/asset.json", "file", info)])
    with pytest.raises(ReleaseError, match="the 'ieso' asset, not 'pjm'"):
        release.fetch("pjm", url=other.as_uri(), sha256=sha)
    assert _listing(root) == []


# ---- build -----------------------------------------------------------------------------------------------------------
def test_build_runs_a_registered_builder_and_installs_the_asset(root, tmp_path):
    seen = {}

    def ercot_builder(*, source, inputs, out, log):
        seen.update(source=source, inputs=inputs)
        _case(out / "core", "ercot")
        (out / "report.json").write_text(json.dumps({"enriched": []}))

    release.register_builder("ercot", ercot_builder, sources=[CC_SOURCE])
    osm = tmp_path / "my-extract.gpkg"
    osm.write_bytes(b"gpkg")
    r = release.build("ercot", source=osm, inputs="ercot.yaml", release="mine")
    assert seen == {"source": osm, "inputs": "ercot.yaml"}
    assert release.case_dir("ercot-osm") == root / "ercot" / "cases" / "ercot"
    assert release.asset_info("ercot")["release"] == "mine" and r["dir"] == str(root / "ercot")
    assert not list((root / ".build-ercot" / "release").glob("*.tar.gz"))  # the archive is unpacked, then removed


def test_build_refuses_an_enrichment_and_a_builder_that_enriches(root, tmp_path):
    osm = tmp_path / "my-extract.gpkg"
    osm.write_bytes(b"gpkg")
    with pytest.raises(ReleaseError) as e:
        release.build("pjm", source=osm, inputs="east.yaml", enrich={"pjm_bus_model": "x.csv"})
    assert e.value.kind == "enriched"

    def enriching(*, source, inputs, out, log):
        _case(out / "core", "ercot")
        (out / "report.json").write_text(json.dumps({"enriched": ["ercot_case"]}))

    release.register_builder("ercot", enriching)
    with pytest.raises(ReleaseError) as e:
        release.build("ercot", source=osm)
    assert e.value.kind == "enriched"
    assert not (root / "ercot").exists()


def _gpkg(path: Path, *, columns: bool = True) -> Path:
    """An invented GeoPackage with the four layers the builders read (empty), with or without the East's columns."""
    import sqlite3

    con = sqlite3.connect(path)
    con.execute("CREATE TABLE power_line (fid INTEGER, geom BLOB, osm_id INTEGER, voltage TEXT)")
    for t in ("power_substation_polygon", "power_substation_point"):
        con.execute(f"CREATE TABLE {t} (fid INTEGER, geom BLOB, osm_id INTEGER{', country TEXT' if columns else ''})")
    con.execute(f"CREATE TABLE power_plant (fid INTEGER, geom BLOB, osm_id INTEGER{', ref_eia TEXT' if columns else ''})")
    con.commit()
    con.close()
    return path


def test_build_refuses_a_source_the_builders_cannot_read(root, tmp_path, monkeypatch):
    from chatlmp_markets.release import builder as B

    pbf = tmp_path / "extract.osm.pbf"
    pbf.write_bytes(b"not read")
    with pytest.raises(ReleaseError, match="not a GeoPackage") as e:
        release.build("pjm", source=pbf, inputs="east.yaml")
    assert e.value.kind == "invalid" and "cannot yet be built from a public .osm.pbf" in e.value.fix
    bare = _gpkg(tmp_path / "bare.gpkg", columns=False)
    with pytest.raises(ReleaseError, match="power_plant.ref_eia"):
        release.build("pjm", source=bare, inputs="east.yaml")
    ran = []
    monkeypatch.setitem(B.BUILTIN, "west", lambda inputs, src, out, log: ran.append(src) or (_ for _ in ()).throw(
        ReleaseError("stop here", "missing")))
    with pytest.raises(ReleaseError, match="stop here"):
        release.build("caiso", source=bare, inputs="west.yaml")  # the West build needs the layers, not the columns
    assert ran == [bare]
    assert not (root / "pjm").exists() and not (root / "caiso").exists()


def test_the_west_builder_calls_the_west_build_module(tmp_path, monkeypatch):
    """`markets build caiso` reaches `network.west.build`'s `load_inputs` and `build` (the package re-exports a function
    named `build`, which the builder must not take for the module)."""
    import importlib

    from chatlmp_markets.network.west import build as what_the_package_exports
    from chatlmp_markets.release import builder as B

    WB = importlib.import_module("chatlmp_markets.network.west.build")  # the module (`import … as` would get the function)
    assert callable(what_the_package_exports) and not hasattr(what_the_package_exports, "load_inputs")

    seen = {}
    monkeypatch.setattr(WB, "load_inputs", lambda p: seen.setdefault("inputs", p) and WB.Sources(
        gpkg="x.gpkg", eia860="a", eia861="b", eia930=["c"], census_counties="d"))
    monkeypatch.setattr(WB, "build", lambda sources, out, *, enrich=None, log=print: seen.update(gpkg=sources.gpkg, out=out))
    B._west("west.yaml", tmp_path / "mine.gpkg", tmp_path / "out", print)
    assert seen == {"inputs": "west.yaml", "gpkg": str(tmp_path / "mine.gpkg"), "out": tmp_path / "out"}


def test_fetch_hints_skip_the_cores():
    from chatlmp_markets.release.commands import _next

    assert not any("--case east-osm" in s for s in _next({"east-osm": "cases/east"}))
    assert any("--case pjm-osm" in s for s in _next({"pjm-osm": "cases/pjm", "pjm-ac-osm": "cases/pjm-ac"}))


def test_parse_inputs():
    from chatlmp_markets.release.builder import parse_inputs

    assert parse_inputs([]) is None
    assert parse_inputs(["inputs.yaml"]) == "inputs.yaml"
    assert parse_inputs(["east=e.yaml", "west=w.yaml"]) == {"east": "e.yaml", "west": "w.yaml"}
    with pytest.raises(ReleaseError):
        parse_inputs(["e.yaml", "w.yaml"])


@pytest.mark.parametrize("asset, items", [("ercot", ["east=west.yaml"]), ("pjm", ["west=w.yaml"]),
                                          ("caiso", ["east=e.yaml", "west=w.yaml"])])
def test_build_refuses_inputs_for_a_build_the_asset_does_not_run(root, tmp_path, asset, items):
    """`--inputs BUILD=FILE` for a build the asset does not run would be ignored, and the build would go on without the
    file: refused before anything runs, naming the asset's own command."""
    from chatlmp_markets.release.builder import parse_inputs

    ran = []
    release.register_builder("ercot", lambda **k: ran.append(k), sources=[CC_SOURCE])
    osm = tmp_path / "my-extract.gpkg"
    osm.write_bytes(b"gpkg")
    with pytest.raises(ReleaseError, match="it would never be read") as e:
        release.build(asset, source=osm, inputs=parse_inputs(items))
    assert e.value.kind == "invalid" and f"markets build {asset}" in e.value.fix
    assert ran == [] and not (root / asset).exists() and not (root / f".build-{asset}").exists()


def test_build_records_the_extract_date_it_is_given(root, tmp_path):
    def ercot_builder(*, source, inputs, out, log):
        _case(out / "core", "ercot")
        (out / "report.json").write_text(json.dumps({"enriched": []}))

    release.register_builder("ercot", ercot_builder, sources=[CC_SOURCE])
    osm = tmp_path / "my-extract.gpkg"
    osm.write_bytes(b"gpkg")
    with pytest.raises(ReleaseError, match="YYYY-MM-DD"):
        release.build("ercot", source=osm, osm_extract="last week")
    r = release.build("ercot", source=osm, osm_extract="2026-10-08")
    assert r["osm_extract"] == "2026-10-08" == release.asset_info("ercot")["osm_extract"]
    assert r["verification"] == "none committed for this asset"
    r = release.build("ercot", source=osm)
    assert r["osm_extract"] is None  # not recorded, and the result says so


def test_a_local_build_never_deletes_a_file_the_asset_did_not_write(root, tmp_path):
    """A rebuild replaces the asset folder; a verification result the user's own run kept inside it (in a case folder,
    as ERCOT's verify once did) is refused by name and kept, and a folder of an asset packed before `asset.json`
    listed its files is held to the asset format."""
    def ercot_builder(*, source, inputs, out, log):
        _case(out / "core", "ercot")
        (out / "report.json").write_text(json.dumps({"enriched": []}))

    release.register_builder("ercot", ercot_builder, sources=[CC_SOURCE])
    osm = tmp_path / "my-extract.gpkg"
    osm.write_bytes(b"gpkg")
    release.build("ercot", source=osm)
    mine = root / "ercot" / "cases" / "ercot" / "verification.json"
    mine.write_text('{"market": "ercot", "summary": "my own run"}')
    with pytest.raises(ReleaseError, match="cases/ercot/verification.json") as e:
        release.build("ercot", source=osm)
    assert e.value.kind == "unsafe" and mine.read_text() == '{"market": "ercot", "summary": "my own run"}'
    # an asset of the earlier format (no `files`): its packed files are known by the format, and anything else refused
    info = json.loads((root / "ercot" / "asset.json").read_text())
    (root / "ercot" / "asset.json").write_text(json.dumps({k: v for k, v in info.items() if k != "files"}))
    from chatlmp_markets.release.unpack import foreign

    assert foreign(root / "ercot", "ercot") == ["cases/ercot/verification.json"]
    mine.unlink()
    assert foreign(root / "ercot", "ercot") == []
    release.build("ercot", source=osm)


def test_the_cores_carry_the_builds_network_checks(root, tmp_path, monkeypatch):
    """The `east` asset carries the East build's N1-N4 checks for each East market (`network-checks/<m>.json`, the
    build's own day as their date, so packing stays deterministic), where `layout.network_checks_file` finds them once
    the asset is in place; a market none of whose checks could be measured is left out."""
    from chatlmp_markets.network import checks as NC

    def invented_checks(east, west):  # INVENTED: N1 measured for PJM, nothing for MISO
        def doc(m, measured):
            n = {c: NC.not_measured(c, "invented") for c in NC.NAMES}
            if measured:
                n["N1"] = NC.entry("N1", "pass", 0.95, {"invented": True})
            return {"schema_version": 1, "market": m, "built": "clock time", "source": "network build",
                    "cases": NC.cases_measured(m, east, west), "checks": n}
        return {"pjm": doc("pjm", True), "miso": doc("miso", False)}

    monkeypatch.setattr(NC, "market_checks", invented_checks)
    east = fake_east(tmp_path / "build")
    pins = release.pack({"east": east}, tmp_path / "dist", release="r1", assets=["east", "pjm"])
    with tarfile.open(tmp_path / "dist" / pins["assets"]["east"]["file"]) as tar:
        names = tar.getnames()
        doc = json.loads(tar.extractfile("east/network-checks/pjm.json").read())
        attribution = tar.extractfile("east/ATTRIBUTION.md").read().decode()
    assert "east/network-checks/miso.json" not in names and doc["built"] == "2026-11-30"
    assert doc["checks"]["N1"]["status"] == "pass" and doc["cases"]["east-osm"]["measured_here"] is True
    assert "network-checks/<market>.json` (pjm)" in attribution
    with tarfile.open(tmp_path / "dist" / pins["assets"]["pjm"]["file"]) as tar:
        assert not any("network-checks" in n for n in tar.getnames())  # a market asset holds none
    again = release.pack({"east": east}, tmp_path / "dist2", release="r1", assets=["east"])
    assert again["assets"]["east"] == pins["assets"]["east"]  # byte for byte the same
    assert layout.network_checks_file("pjm") is None
    pin = pins["assets"]["east"]
    release.fetch("east", url=(tmp_path / "dist" / pin["file"]).as_uri(), sha256=pin["sha256"])
    assert layout.network_checks_file("pjm") == root / "east" / "network-checks" / "pjm.json"
    assert layout.network_checks_file("miso") is None and layout.network_checks_file("caiso") is None
    assert layout.network_checks_file("ercot") is None and layout.network_checks_file("east") is None


def test_credits_carry_the_licence_address_and_the_dates_given(tmp_path):
    from chatlmp_markets.release import packer

    assert packer.cc_uri("CC-BY-4.0") == "https://creativecommons.org/licenses/by/4.0/"
    assert packer.cc_uri("CC-BY-SA-4.0") == "https://creativecommons.org/licenses/by-sa/4.0/"
    assert packer.cc_uri("ODbL-1.0") is None
    text = packer.attribution("ercot", "r1", [CC_SOURCE])
    assert ("Invented ratings table is used under CC-BY-4.0: Invented Co-op, CC-BY-4.0 (the licence: "
            "https://creativecommons.org/licenses/by/4.0/).") in text
    # a credit that already gives the address is not given it twice in its CC-BY sentence
    cited = {**CC_SOURCE, "attribution": "Invented Co-op, CC-BY-4.0 (https://creativecommons.org/licenses/by/4.0/)"}
    once = packer.attribution("ercot", "r1", [cited])
    assert ("Invented ratings table is used under CC-BY-4.0: Invented Co-op, CC-BY-4.0 "
            "(https://creativecommons.org/licenses/by/4.0/).") in once and "(the licence:" not in once
    east = fake_east(tmp_path / "build")
    with pytest.raises(ReleaseError, match="YYYY-MM-DD"):
        release.pack({"east": east}, tmp_path / "d0", release="r1", assets=["pjm"], published={"eia-860": "June"})
    with pytest.raises(ReleaseError, match="no build packed here reads"):
        release.pack({"east": east}, tmp_path / "d0", release="r1", assets=["pjm"], vintages={"nowhere": "2025"})
    pins = release.pack({"east": east}, tmp_path / "d1", release="r1", assets=["pjm"],
                        published={"eia-860": "2026-01-02", "eia-861": "2026-01-03", "eia-930": "2026-01-04"},
                        vintages={"noaa-tiger": "2025"})
    with tarfile.open(tmp_path / "d1" / pins["assets"]["pjm"]["file"]) as tar:
        info = json.loads(tar.extractfile("pjm/asset.json").read())
        attribution = tar.extractfile("pjm/ATTRIBUTION.md").read().decode()
    got = {s["id"]: s for s in [*info["sources"], *info["checked_with"]]}
    assert got["eia-860"]["published"] == "2026-01-02" and got["noaa-tiger"]["vintage"] == "2025"
    assert "Form EIA-860, published 2026-01-02" in attribution
    assert "EIA asks that a credit" not in attribution  # every EIA source has its date
    # a month or a year where no exact day is on record, said so; a day that is no date is refused
    for bad in ("2026-13", "2026-02-40", "26", "2026/01"):
        with pytest.raises(ReleaseError, match="YYYY-MM-DD"):
            release.pack({"east": east}, tmp_path / "d0", release="r1", assets=["pjm"], published={"eia-860": bad})
    pins = release.pack({"east": east}, tmp_path / "d2", release="r1", assets=["pjm"],
                        published={"eia-860": "2026", "eia-861": "2026-10-07", "eia-930": "2026-11"})
    with tarfile.open(tmp_path / "d2" / pins["assets"]["pjm"]["file"]) as tar:
        attribution = tar.extractfile("pjm/ATTRIBUTION.md").read().decode()
    assert "Form EIA-860, published 2026 |" in attribution and "Form EIA-861, published 2026-10-07" in attribution
    assert "Where the table gives only a year or a month, no exact day was on record" in attribution


def test_an_asset_of_both_builds_lists_both_tables_and_the_wests_renamed_converters(tmp_path):
    west = tmp_path / "build" / "west"
    for rel in ("core", "slices/caiso", "slices/caiso-ac", "slices/spp-west", "slices/spp-west-ac"):
        _case(west / rel, rel)
    (west / "report.json").write_text(json.dumps({"enriched": [], "replaced": [], "core": {"osm_extract": "2026-10-08"}}))
    pins = release.pack({"east": fake_east(tmp_path / "build"), "west": west}, tmp_path / "dist", release="r1",
                        assets=["spp", "caiso"])
    for asset, tables in (("spp", ["chatlmp-tables-east", "chatlmp-tables-west"]), ("caiso", ["chatlmp-tables-west"])):
        with tarfile.open(tmp_path / "dist" / pins["assets"][asset]["file"]) as tar:
            info = json.loads(tar.extractfile(f"{asset}/asset.json").read())
        ids = [s["id"] for s in info["sources"]]
        assert [i for i in ids if i.startswith("chatlmp-tables")] == tables
        osm = next(s for s in info["sources"] if s["id"] == "osm")
        assert 'writes "DC" for "HVDC"' in osm["use"]
        assert ("boundary relations" in osm["use"]) == (asset == "spp")  # the East build's country label


# ---- the command line and the ops ------------------------------------------------------------------------------------
def _env(tmp_path: Path) -> dict:
    return {**os.environ, "CHATLMP_DATA": str(tmp_path / "data"), "CHATLMP_AGENT_DATA": str(tmp_path / "agent"),
            "CHATLMP_PLUGINS": "", "CHATLMP_SETTINGS": ""}


def test_module_command_line(tmp_path):
    build = tmp_path / "build"
    fake_east(build)
    py = [sys.executable, "-m", "chatlmp_markets.release"]
    pack = [*py, "pack", "--build", str(build), "--out", str(tmp_path / "dist"), "--release", "r9", "--asset", "ieso"]
    p = subprocess.run(pack, env=_env(tmp_path), capture_output=True, text=True, timeout=120)
    # a release credits EIA with the publication date EIA asks for: refused without it, naming each form
    assert p.returncode == 2 and "eia-860, eia-861, eia-930: no publication date" in p.stderr, p.stderr
    assert "--published eia-860=YYYY-MM-DD" in p.stderr and not (tmp_path / "dist").exists()
    dates = [a for s in ("eia-860", "eia-861", "eia-930") for a in ("--published", f"{s}=2026-01-02")]
    p = subprocess.run([*pack, *dates], env=_env(tmp_path), capture_output=True, text=True, timeout=120)
    assert p.returncode == 0, p.stderr
    pin = json.loads(p.stdout)["assets"]["ieso"]
    p = subprocess.run([*py, "fetch", "ieso", "--url", (tmp_path / "dist" / pin["file"]).as_uri(), "--sha256",
                        pin["sha256"]], env=_env(tmp_path), capture_output=True, text=True, timeout=120)
    assert p.returncode == 0, p.stderr
    p = subprocess.run([*py, "status"], env=_env(tmp_path), capture_output=True, text=True, timeout=120)
    rows = {r["asset"]: r for r in json.loads(p.stdout)}
    assert rows["ieso"]["installed"] and rows["ieso"]["release"] == "r9" and not rows["pjm"]["installed"]
    # a download that fails (here a mirror's missing file, so nothing reaches the network) leaves nothing behind
    missing = (tmp_path / "mirror" / "chatlmp-network-pjm-r9.tar.gz").as_uri()
    p = subprocess.run([*py, "fetch", "pjm", "--url", missing, "--sha256", "0" * 64], env=_env(tmp_path),
                       capture_output=True, text=True, timeout=120)
    assert p.returncode == 4 and "error:" in p.stderr, p.stderr
    assert not (tmp_path / "data" / "markets" / "pjm").exists()


def test_module_command_line_loads_the_plug_ins_that_register_an_asset(tmp_path):
    """`python -m chatlmp_markets.release pack` packs a package's own asset with the sources its plug-in registered (as
    ERCOT's does); with no plug-in loaded the same build names no sources and is refused."""
    plug = tmp_path / "plug"
    plug.mkdir()
    (plug / "tp_release_plug.py").write_text(
        "from chatlmp.plugins import Plugin\nfrom chatlmp_markets import release\n"
        f"release.register_builder('ercot', lambda **kw: None, sources=[{CC_SOURCE!r}])\n"
        "PLUGIN = Plugin(name='tp-release-plug')\n")
    build = fake_ercot(tmp_path / "build", sources=False)
    pack = [sys.executable, "-m", "chatlmp_markets.release", "pack", "--build", f"ercot={build}", "--out",
            str(tmp_path / "dist"), "--release", "r1", "--asset", "ercot"]
    env = {**_env(tmp_path), "PYTHONPATH": str(plug)}
    p = subprocess.run(pack, env=env, capture_output=True, text=True, timeout=120)
    assert p.returncode == 2 and "the ercot build names no sources" in p.stderr, p.stderr
    p = subprocess.run(pack, env={**env, "CHATLMP_PLUGINS": "tp_release_plug"}, capture_output=True, text=True,
                       timeout=120)
    assert p.returncode == 0, p.stderr
    with tarfile.open(tmp_path / "dist" / json.loads(p.stdout)["assets"]["ercot"]["file"]) as tar:
        info = json.loads(tar.extractfile("ercot/asset.json").read())
    assert [s["id"] for s in info["sources"]] == ["invented-cc"]


def test_ops_register_and_refuse_an_unreleased_asset(tmp_path):
    code = """
import json, sys
import chatlmp_markets.release.commands
from chatlmp.agent import ops
from chatlmp.agent.cli import main
for name in ("markets.fetch", "markets.build"):
    op = ops.get(name)
    assert op.side_effects and not op.mcp and op.examples and op.next, name
    # it writes the asset folder: every request is its own run, stamped with where it writes (never a cached answer)
    assert op.per_request and op.hash_extra is not None, name
    inp = op.input(id="pjm", source="none.gpkg") if name == "markets.build" else op.input(id="pjm")
    a, b = op.hash_extra(inp), op.hash_extra(inp)
    assert a["root"].endswith("markets") and a["at"] != b["at"], (name, a, b)
# the pins as before a release (every one empty), so the refusal is the op's, and nothing reaches the network
from chatlmp_markets.release import layout
doc = layout.shipped()
empty = {**doc, "assets": {k: dict.fromkeys(layout.PIN_KEYS) for k in doc["assets"]}}
layout.shipped = lambda: empty
sys.exit(main(["markets", "fetch", "pjm"]))
"""
    p = subprocess.run([sys.executable, "-c", code], env=_env(tmp_path), capture_output=True, text=True, timeout=300)
    assert p.returncode == 4, p.stdout + p.stderr
    err = json.loads(p.stdout)["error"]
    assert err["code"] == "unavailable" and "markets build" in err["fix"]
