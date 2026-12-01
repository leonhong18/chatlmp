"""The public ERCOT package offline, on invented fixtures only (no ERCOT, EIA or OSM file is read)."""
from __future__ import annotations

import json
import re
import subprocess
import sys
from pathlib import Path

import numpy as np
import pandas as pd
import pytest
import shapely

PKG = Path(__file__).resolve().parents[1]
REPO = PKG.parents[1]


def test_plugin_registers_the_case_and_nothing_of_a_market_in_the_core():
    from chatlmp_market_ercot.case import CASE_ID, ErcotPublicProvider
    from chatlmp_market_ercot.plugin import PLUGIN

    assert PLUGIN.name == "ercot-osm" and [p.id for p in PLUGIN.cases] == [CASE_ID] == ["ercot-osm"]
    ok, why = ErcotPublicProvider(Path("/nonexistent-build")).available()
    assert not ok and "build" in why


@pytest.mark.parametrize("published", [True, False])
def test_the_missing_case_reason_follows_the_pins(monkeypatch, published):
    """Not the real `assets.json`: with the `ercot` pin filled in (`release.cases.released`) the reason says to fetch the
    asset or build it; without one, that no ERCOT asset is published, so build it."""
    from chatlmp_markets.release import cases as release_cases

    from chatlmp_market_ercot.case import ErcotPublicProvider

    monkeypatch.setattr(release_cases, "released", lambda asset: published and asset == "ercot")
    ok, why = ErcotPublicProvider(Path("/nonexistent-build")).available()
    assert not ok and "python -m chatlmp_market_ercot inputs" in why and "docs/markets/ercot.md" in why, why
    if published:
        assert "run `chatlmp markets fetch ercot` (the published data release), or build it" in why, why
        assert "not published" not in why and "no ERCOT asset" not in why, why
    else:
        assert "no ERCOT asset is published yet, so build it" in why and "markets fetch" not in why, why


def test_entry_point_is_declared():
    text = (PKG / "pyproject.toml").read_text()
    assert 'ercot-osm = "chatlmp_market_ercot.plugin"' in text


def test_ba_hour_reads_an_invented_eia930_file(tmp_path):
    from chatlmp_market_ercot import load as LD

    # INVENTED: two hours of an EIA-930-shaped BALANCE file (made-up numbers)
    cols = ["Balancing Authority", "Data Date", "Hour Number", "Local Time at End of Hour", "UTC Time at End of Hour",
            "Demand Forecast (MW)", "Demand (MW)", "Net Generation (MW)", "Total Interchange (MW)",
            "Net Generation (MW) from Wind without Integrated Battery Storage",
            "Net Generation (MW) from Solar without Integrated Battery Storage"]
    rows = [["ERCO", "07/02/2026", 17, "", "", 61000, "60,000", "60,500", 500, "9,000", "12,000"],
            ["ERCO", "07/02/2026", 18, "", "", 62000, "", "", "", "", ""],
            ["OTHR", "07/02/2026", 17, "", "", 1, 2, 3, 4, 5, 6]]
    pd.DataFrame(rows, columns=cols).to_csv(tmp_path / "EIA930_BALANCE_2026_Jul_Dec.csv", index=False)
    h = LD.ba_hour(tmp_path, "2026-07-02", 17)
    assert (h["demand_mw"], h["wind_mw"], h["solar_mw"], h["interchange_mw"]) == (60000.0, 9000.0, 12000.0, 500.0)
    with pytest.raises(ValueError, match="no ERCO demand"):
        LD.ba_hour(tmp_path, "2026-07-02", 18)  # forecast only: refused, never a NaN load
    with pytest.raises(FileNotFoundError):
        LD.ba_hour(tmp_path, "2026-01-02", 17)


def _grid():
    # INVENTED: a 3 x 3 grid of buses 10 km apart (metres), kV alternating, all at stations
    xs, ys = np.meshgrid(np.arange(3) * 10_000.0, np.arange(3) * 10_000.0)
    x, y = xs.ravel(), ys.ravel()
    kv = np.array([345.0, 138.0, 69.0] * 3)
    return x, y, kv, np.ones(9, bool)


def test_allocate_spreads_demand_by_county_weight_and_capacity():
    from chatlmp_market_ercot import load as LD

    x, y, kv, st = _grid()
    left = shapely.box(-5_000, -5_000, 12_000, 25_000)
    right = shapely.box(12_000, -5_000, 25_000, 25_000)
    counties = pd.DataFrame({"ercot": [True, True, False], "ercot_mwh": [3.0, 1.0, 0.0], "x": [0.0, 20_000.0, 0.0],
                             "y": [0.0, 0.0, 0.0], "cell": [left, right, None]})
    cap = np.arange(1.0, 10.0) * 1000.0  # MVA at each bus: enough that no bus reaches its cap
    pd_, rep = LD.allocate(1000.0, x, y, kv, st, counties, weight=cap)
    assert rep["mw_spilled_to_neighbours"] == 0
    assert pd_.sum() == pytest.approx(1000.0) and rep["allocated_mw"] == pytest.approx(1000.0)
    assert pd_[kv > LD.LOAD_KV_MAX].sum() == 0  # no load at 345 kV
    in_left = np.array([shapely.contains(left, shapely.Point(a, b)) for a, b in zip(x, y)])
    assert pd_[in_left].sum() == pytest.approx(750.0)  # 3 of 4 parts of the sales
    loaded = in_left & (kv <= 138)
    assert np.allclose(pd_[loaded] / pd_[loaded].sum(), cap[loaded] / cap[loaded].sum())


def test_hint_lines_are_optional():
    from chatlmp_market_ercot import network as N

    assert N.hifld_lines(None) is None
    assert N.Extras().hifld is None


def test_nulls_read_as_none():
    from chatlmp_market_ercot.network import _nulls_as_none

    df = pd.DataFrame({"operator": pd.array(["Oncor", None], dtype="string"), "n": [1, 2]})
    out = _nulls_as_none(df)
    assert out["operator"].tolist() == ["Oncor", None] and out["n"].tolist() == [1, 2]


def test_verification_file_fits_the_shared_schema():
    """The committed figures are a valid shared `verification.json`: every check measured or named not measured, the
    label computed from the statuses, and S2's synthetic compensation never a plain pass."""
    from chatlmp_markets.verify import schema as SC

    v = json.loads((PKG / "verification.json").read_text())
    assert SC.validate(v) == []
    assert v["schema_version"] == SC.SCHEMA_VERSION == 2  # written by this verifier, never left at an older version
    assert v["market"] == "ercot" and v["case"]["id"] == "ercot-osm"
    s2 = v["checks"]["S2"]
    if "with_synthetic_compensation" in s2["figures"]:
        s = s2["figures"]["with_synthetic_compensation"]
        if s.get("in_band"):  # the schema's qualified status, never a pass, and named in the labels
            assert s2["status"] == SC.COMPENSATED and "synthetic" in s2["reason"]
            assert s2["figures"]["compensation"]["mvar"] == s["mvar"]
            assert any(q.startswith("S2:") for q in v["labels"]["qualified"]) and "S2" in v["labels"]["blocking"]
        # one shunt count in the file: the caveat states S2's figures
        assert any(f"{s['mvar']:,.0f} MVAr at {s['buses']:,} buses" in c for c in v["caveats"])
    # ratios and counts only: no OpenStreetMap length totals or names in the committed file
    n1, n2, n3 = (v["checks"][k].get("figures") or {} for k in ("N1", "N2", "N3"))
    assert not {"model_ckm", "osm_ckm"} & set(n1) and "miles" not in n2 and "left_out" not in n3
    if any("Form 1" in c for c in v["caveats"]):
        assert v["inputs"]["pudl"]["licence"] == "CC-BY-4.0"


def test_verification_file_says_what_its_labels_mean_and_what_holds_by_construction():
    """What the label means is beside it; checks that cannot fail say so; S1 can fail; the DC-OPF never reads as plain
    'Optimal' with limits relaxed; every input the run read is pinned by content."""
    from chatlmp_market_ercot.verify import LABEL_MEANING, P1_BAR, YARDSTICK

    v = json.loads((PKG / "verification.json").read_text())
    assert v["label_meaning"] == LABEL_MEANING and v["caveats"][0] == LABEL_MEANING
    assert "does not mean its topology, impedances, ratings, flows or prices match ERCOT's" in LABEL_MEANING
    # the notice names the sources and what the case is not; the file is publishable (no price comparison in it)
    assert "OpenStreetMap" in v["notice"] and "EIA" in v["notice"] and "not endorsed by ERCOT" in v["notice"]
    assert v["local_only"] is False and v["publishable"] is True
    c = v["checks"]
    # every pass the case's construction guarantees carries `by_construction` on its entry, and the label lists them
    held = {k for k, e in c.items() if e.get("by_construction")}
    assert held == set(v["labels"]["by_construction"]) and all(c[k]["status"] == "pass" for k in held)
    for cid in ("L1", "L2"):
        if c[cid]["status"] == "pass":
            assert c[cid]["by_construction"].startswith("yes")
    for cid in ("N3", "S1"):  # partly: N3's pairs by latitude, S1's balance and island
        if c[cid]["status"] == "pass":
            assert c[cid]["by_construction"].startswith("partly"), cid
    s1 = c["S1"]["figures"]
    if c["S1"]["status"] != "not_measured":
        assert {"islands", "balance_before_reference_mw", "max_branch_angle_deg"} <= set(s1)
        assert "angle" in c["S1"]["bar"] and "before the reference bus" in c["S1"]["bar"]
    s3 = c["S3"]["figures"]
    if s3.get("violated_branches"):
        assert "relaxed" in s3["status"] and s3["status"] != "Optimal"
    assert "DC-OPF" not in c["L2"]["name"] or "fixed" in c["L2"]["name"]
    # P1's bar states its thresholds, the shared ones, here and in what the label means
    assert f"{P1_BAR['correlation']:.2f}" in c["P1"]["bar"] and "0.70" in LABEL_MEANING
    # N2's yardstick is cited with its edition and where it is published
    assert c["N2"]["figures"]["yardstick"] == YARDSTICK and "2024" in YARDSTICK["source"] and YARDSTICK["url"]
    for k, inp in v["inputs"].items():  # pinned by content, credited, named only (never a path)
        assert "sha256" in inp or "content_sha256" in inp or k == "pudl", k
        assert inp.get("licence") and inp.get("credit"), k
        assert "/" not in inp["file"], inp
    assert v["inputs"]["pudl"]["licence"] == "CC-BY-4.0" and "PUDL" in v["inputs"]["pudl"]["credit"]
    assert "verify" in v["reproduce"]["command"]


def _tiny_case(folder: Path, hour: int = 17) -> Path:
    """INVENTED: a one-bus case in the build's layout (enough for the fingerprint and the notice)."""
    folder.mkdir(parents=True, exist_ok=True)
    np.savez_compressed(folder / "case.npz", bus=np.zeros((1, 13)) + hour)
    (folder / "case.json").write_text(json.dumps({"bus_name": ["invented"], "report": {"hour": {"hour_ending": hour}}}))
    return folder


@pytest.fixture
def data(tmp_path, monkeypatch):
    """The data directory and this package's folder inside tmp_path (the shared layer reads `config.DATA` per call)."""
    from chatlmp import config

    from chatlmp_market_ercot import paths

    d = tmp_path / "data"
    d.mkdir()
    monkeypatch.setattr(config, "DATA", d)
    monkeypatch.setattr(paths, "OUT", d / "market-ercot")
    monkeypatch.setattr(paths, "EXTRACT", d / "market-ercot" / "extract")
    return d


def _verification_of(folder: Path, label: str = "matched") -> dict:
    from chatlmp_markets.verify.caseio import fingerprint

    return {"market": "ercot", "case": {"fingerprint": fingerprint(folder)}, "summary": "invented summary",
            "labels": {"label": label, "blocking": ["S2"]}}


def test_case_lists_show_the_notice_before_the_case_is_loaded(data):
    """The notice quotes the user's own verification, read from outside every asset, and only while it describes the
    case that is open; it says every shunt is synthetic and, for a package build, where its sources are listed."""
    from chatlmp.cases import notice_of

    from chatlmp_market_ercot.case import MATCHED_MEANS, OWN_ATTRIBUTION, SHUNTS_NOTE, ErcotPublicProvider, \
        verification_file

    case = _tiny_case(data / "market-ercot")
    out = verification_file()
    assert out.parent == data / "markets" / "verification" and out.name == "ercot.json"
    assert "Verification: not measured." in notice_of(ErcotPublicProvider(case))
    out.parent.mkdir(parents=True)
    out.write_text(json.dumps(_verification_of(case)))
    n = notice_of(ErcotPublicProvider(case))
    assert "not endorsed by ERCOT" in n and "planning, investment" in n and "Verification: matched" in n
    assert MATCHED_MEANS in n and SHUNTS_NOTE in n
    assert OWN_ATTRIBUTION in n and "ATTRIBUTION.md" not in n  # a package build writes no asset's ATTRIBUTION.md
    _tiny_case(case, hour=8)  # rebuilt at another hour: the verification no longer describes it
    assert "not measured for this build" in notice_of(ErcotPublicProvider(case))
    assert "Verification: not measured." in notice_of(ErcotPublicProvider(data / "unbuilt"))
    # a price comparison goes to its own file, which no notice quotes
    assert verification_file(local=True).name == "ercot-local.json"


def test_an_installed_assets_notice_reads_its_packed_verification(data):
    from chatlmp.cases import notice_of

    from chatlmp_market_ercot.case import ErcotPublicProvider

    asset = data / "markets" / "ercot"
    case = _tiny_case(asset / "cases" / "ercot")
    (asset / "asset.json").write_text(json.dumps({"cases": {"ercot-osm": "cases/ercot"}}))
    (asset / "ATTRIBUTION.md").write_text("invented")
    (asset / "verification.json").write_text(json.dumps(_verification_of(case, "matched")))
    n = notice_of(ErcotPublicProvider(case))
    assert "Verification: matched" in n and "ATTRIBUTION.md" in n


def test_ercot_osm_opens_the_case_written_last(data, monkeypatch):
    """An installed asset and this package's own build: `ercot-osm` opens whichever was written last, and `build`
    says which, naming the folder."""
    import os

    from chatlmp_market_ercot import case as C
    from chatlmp_market_ercot import paths
    from chatlmp_market_ercot.__main__ import _opens

    own = _tiny_case(paths.OUT)
    asset = _tiny_case(data / "markets" / "ercot" / "cases" / "ercot")
    monkeypatch.setattr(C, "asset_case_dir", lambda: asset)
    os.utime(own / "case.json", ns=(1_000_000_000, 1_000_000_000))
    assert C.default_dir() == asset and C.ErcotPublicProvider().dir == asset
    msg = _opens(own)
    assert msg.startswith("note:") and str(asset) in msg and "--out" in msg
    os.utime(asset / "case.json", ns=(500_000_000, 500_000_000))  # the package's build is now the newer one
    assert C.default_dir() == own and _opens(own) == f"ercot-osm opens this build ({own})"
    (own / "case.npz").unlink()  # an incomplete build is never opened
    assert C.default_dir() == asset
    monkeypatch.setattr(C, "asset_case_dir", lambda: None)
    assert C.default_dir() == paths.OUT


def test_extract_is_described_by_content_not_bytes(tmp_path):
    from chatlmp_market_ercot import paths

    pd.DataFrame({"a": [1, 2, 3]}).to_parquet(tmp_path / "lines.parquet")
    (tmp_path / "texas.wkb").write_bytes(shapely.box(0, 0, 1, 1).wkb)
    d = paths.describe_extract(tmp_path)
    assert d["lines.parquet"] == {"rows": 3} and len(d["texas.wkb"]["sha256"]) == 64
    assert str(tmp_path) not in json.dumps(d)


def test_own_data_lies_outside_the_folder_a_fetch_replaces():
    from chatlmp.config import DATA

    from chatlmp_market_ercot import paths

    asset = DATA / "markets" / "ercot"
    for p in (paths.OUT, paths.EXTRACT):
        assert asset not in (p, *p.parents), p


@pytest.mark.parametrize("with_p1", [False, True])
def test_a_written_verification_document_fits_the_shared_schema(tmp_path, with_p1):
    """`shared_document` on an invented build: it validates as the current schema version, carries the release's
    notice, and is local only (and not publishable) exactly when P1 has a result."""
    import types

    from chatlmp_markets.release import notice
    from chatlmp_markets.verify import schema as SC
    from chatlmp_market_ercot.verify import shared_document

    out = tmp_path / "build"  # INVENTED: a one-bus case in the build's layout
    out.mkdir()
    np.savez_compressed(out / "case.npz", bus=np.zeros((1, 13)))
    (out / "case.json").write_text(json.dumps({"id": "ercot-osm", "meta": {}}))
    checks = {cid: {"what": f"invented {cid}", "status": "not measured: invented fixture"} for cid in SC.CHECKS}
    checks["N2"] = {"what": "invented circuit-km ratio", "ratio": 0.9, "pass": True}
    checks["N4"] = {"what": "invented county count", "ercot_counties": 3, "reported": True}
    if with_p1:  # INVENTED: one hour compared on the user's machine, as `verify --prices` writes it
        checks["P1"] = {"what": "invented price comparison", "reported": True, "hours_compared": 1, "local_only": True,
                        "correlation": 0.5}
    rep = {"hour": {"date": "2026-10-10", "hour_ending": 17, "utc_end": "10/10/2026 10:00:00 PM"}}
    doc = shared_document(checks, types.SimpleNamespace(nb=1, nl=0, ng=0), out, rep, "invented summary", {})
    plain = json.loads(json.dumps(doc, default=str))
    assert plain["schema_version"] == SC.SCHEMA_VERSION and SC.validate(plain) == []
    assert plain["notice"] and plain["notice"] != notice("ercot")  # names its sources, as the shared verifier's do
    assert "ATTRIBUTION.md" not in plain["notice"] and "not endorsed by ERCOT" in plain["notice"]
    assert plain["local_only"] is with_p1 and plain["publishable"] is not with_p1
    p1 = plain["checks"]["P1"]
    assert p1["status"] == "not_measured" and p1["reason"]  # one hour: the bar needs 24, the shared rule
    if with_p1:
        assert p1["value"] == 0.5 and p1["figures"]["local_only"] is True and "24" in p1["reason"]
        assert p1["reason"].startswith("1 distinct hour(s) compared")


def test_passes_by_construction_reach_the_labels_and_compensated_ac_is_qualified(tmp_path):
    """A pass the case's construction guarantees carries `by_construction` on its entry, so the label lists it (the
    committed file once listed none); S2 within the band only with the synthetic shunts is the schema's qualified
    status, never a pass and never a plain fail; ERCOT's own bars carry no fine print of the shared ones; P1's bar is
    the shared one."""
    import types

    from chatlmp_markets.verify import schema as SC
    from chatlmp_market_ercot import verify as V

    out = _tiny_case(tmp_path / "build")
    checks = {cid: {"what": f"invented {cid}", "status": "not measured: invented fixture"} for cid in SC.CHECKS}
    checks["N2"] = {"what": "invented", "ratio": 0.9, "pass": True}
    checks["N3"] = {"what": "invented", "share": 1.0, "pass": True, "by_construction": "partly: invented"}
    checks["L1"] = {"what": "invented", "model_load_mw": 10.0, "pass": True, "by_construction": "yes: invented"}
    checks["L2"] = {"what": "invented", "model_export_mw": 1.0, "pass": True, "by_construction": "yes: invented"}
    checks["S1"] = {"what": "invented", "islands": 1, "balance_before_reference_mw": 0.0, "max_branch_angle_deg": 5.0,
                    "pass": True, "by_construction": "partly: invented"}
    checks["S2"] = {"what": "invented", "qualified": True, "status": "AC converges with synthetic reactive compensation",
                    "without_compensation": {"buses_below_0_9": 3, "vm_min": 0.85},
                    "with_synthetic_compensation": {"vm_min": 0.95, "vm_max": 1.05, "mvar": 10.0, "buses": 2},
                    "compensation": {"mvar": 10.0, "buses": 2}, "by_construction": "partly: invented"}
    checks["S3"] = {"what": "invented", "violated_branches": 2, "status": "Optimal only with 2", "pass": False}
    rep = {"hour": {"date": "2026-10-10", "hour_ending": 17, "utc_end": "10/10/2026 10:00:00 PM"}}
    doc = V.shared_document(checks, types.SimpleNamespace(nb=1, nl=0, ng=0), out, rep, "invented", {})
    assert SC.validate(json.loads(json.dumps(doc, default=str))) == []
    e, lab = doc["checks"], doc["labels"]
    assert lab["by_construction"] == ["N3", "L1", "L2", "S1"] and e["L1"]["by_construction"] == "yes: invented"
    assert "by_construction" not in e["L1"]["figures"] and e["S2"]["figures"]["by_construction"] == "partly: invented"
    assert e["S2"]["status"] == SC.COMPENSATED and lab["qualified"] == [f"S2: {SC.STATUS_TEXT[SC.COMPENSATED]}"]
    assert "S2" in lab["blocking"] and "S2" not in lab["failing"] and lab["failing"] == ["S3"]
    assert any("L1, L2 wholly; N3, S1 in part" in c for c in doc["caveats"])
    for cid in ("L2", "S1", "P1"):  # ERCOT's own bar: the shared bar's fine print does not describe it
        assert e[cid]["bar"] == V.OWN[cid][1] and e[cid].get("bar_detail") == V.OWN_DETAIL.get(cid), cid
    assert e["N1"].get("bar_detail") == V.OWN_DETAIL["N1"] and "share of ERCOT's" in V.OWN_DETAIL["L2"]
    assert V.P1_BAR == SC.P1_BAR and "0.70" in e["P1"]["bar"]


def test_l2_takes_the_shared_band_and_gives_the_gap_as_a_share_of_demand():
    """L2's band is the shared verifier's: the greater of 10% of EIA-930's net interchange and 1% of ERCOT's EIA-930
    demand (so an interchange near zero never leaves a band of a few MW), with the gap as a share of that demand."""
    from chatlmp_markets.verify import checks as CK
    from chatlmp_markets.verify import schema as SC
    from chatlmp_market_ercot import verify as V

    assert (V.BARS["L2_tol"], V.BARS["L2_demand_floor"]) == (CK.L2_TOLERANCE, CK.L2_LOAD_FLOOR)
    small = V.l2_entry(456.0, 456.0, 71638.0)  # INVENTED figures shaped like an hour's
    assert small["pass"] and small["tolerance_mw"] == 716.4 and small["tolerance_rule"] == "1% of the area's demand"
    assert small["gap_mw"] == 0.0 and small["gap_share_of_demand"] == 0.0
    off = V.l2_entry(1256.0, 456.0, 71638.0)
    assert not off["pass"] and off["gap_share_of_demand"] == round(800.0 / 71638.0, 4)
    why = V._reason("L2", off)
    assert "800 MW gap" in why and "of ERCOT's demand" in why and "allows 716 MW" in why
    large = V.l2_entry(20000.0, 20000.0, 71638.0)
    assert large["tolerance_mw"] == 2000.0 and large["tolerance_rule"] == "10% of the net interchange"
    own = V.OWN["L2"][1]
    assert "10% of EIA-930's" in own and "1% of ERCOT's EIA-930 demand where that is larger" in own
    assert SC.BARS["L2"].startswith("net interchange within 10% of EIA-930's for the chosen hour, or within 1%")


def test_extract_tables_are_pinned_by_their_rows_not_their_bytes(tmp_path):
    """The same rows written in another order, row-group size or compression hash alike; another row does not."""
    from chatlmp_market_ercot.verify import content_sha256

    df = pd.DataFrame({"osm_id": [3, 1, 2], "voltage": ["345000", None, "138000"], "wkb": ["00ab", "00cd", "00ef"]})
    df.to_parquet(tmp_path / "a.parquet", index=False)
    df.iloc[::-1].to_parquet(tmp_path / "b.parquet", index=False, compression="gzip", row_group_size=1)
    assert (tmp_path / "a.parquet").read_bytes() != (tmp_path / "b.parquet").read_bytes()
    a, b = content_sha256(tmp_path / "a.parquet"), content_sha256(tmp_path / "b.parquet")
    assert a == b and a[1] == 3
    df.assign(voltage=["345000", "69000", "138000"]).to_parquet(tmp_path / "c.parquet", index=False)
    assert content_sha256(tmp_path / "c.parquet")[0] != a[0]


def test_verify_measures_against_the_extract_the_case_was_built_from(data, tmp_path):
    from chatlmp_market_ercot import paths
    from chatlmp_market_ercot.verify import find_extract

    def extract(folder: Path, rows: int) -> Path:  # INVENTED: an extract's tables and outline
        folder.mkdir(parents=True)
        for f in ("lines", "substations", "plants"):
            pd.DataFrame({"a": range(rows)}).to_parquet(folder / f"{f}.parquet")
        (folder / "texas.wkb").write_bytes(shapely.box(0, 0, 1, 1).wkb)
        return folder

    build = tmp_path / "build"
    mine = extract(build / "extract", 3)
    rep = {"inputs": {"extract": paths.describe_extract(mine)}}
    assert find_extract(build / "core", rep) == (mine, "")  # beside the release build's core/
    other = extract(tmp_path / "other", 4)
    got, why = find_extract(build / "core", rep, other)
    assert got is None and "not the one the case was built from" in why
    made = extract(data / "markets" / ".build-ercot" / "ercot" / "extract", 3)  # `markets build ercot`'s build folder
    asset_case = data / "markets" / "ercot" / "cases" / "ercot"
    assert find_extract(asset_case, rep) == (made, "")
    got, why = find_extract(tmp_path / "elsewhere" / "core", {"inputs": {"extract": {"lines.parquet": {"rows": 9}}}})
    assert got is None and "--extract" in why


def test_price_files_are_checked_before_anything_is_solved(tmp_path, monkeypatch, capsys):
    from chatlmp_market_ercot import verify as V
    from chatlmp_market_ercot.__main__ import main

    def never(**k):
        raise AssertionError("verify ran although a price file is missing")

    monkeypatch.setattr(V, "verify", never)
    assert main(["verify", "--out", str(tmp_path), "--prices", str(tmp_path / "gone.csv")]) == 4
    err = json.loads(capsys.readouterr().out)["error"]
    assert err["code"] == "missing" and "gone.csv" in err["message"] and "build the case" not in err["fix"]
    seen = {}
    monkeypatch.setattr(V, "verify", lambda **k: seen.update(k) or {"publishable": True})
    assert main(["verify", "--out", str(tmp_path), "--write", str(tmp_path / "v.json")]) == 0
    assert seen["write_to"] == tmp_path / "v.json"


def test_a_price_file_without_the_cases_hour_is_named_with_the_days_it_covers():
    import datetime as dt

    from chatlmp_market_ercot.verify import _p1_why

    # INVENTED: prices for two days, none for the case's hour
    pub = pd.DataFrame({"date": [dt.date(2026, 9, 1), dt.date(2026, 9, 2)], "he": [17, 17], "point": ["HB_NORTH"] * 2,
                        "price": [20.0, 21.0]})
    why = _p1_why(pub, "2026-10-10", 17, {})
    assert "no price for 2026-10-10 HE17" in why and "2026-09-01 to 2026-09-02" in why
    assert "fewer than three hubs" in _p1_why(pub, "2026-09-01", 17, {"skipped": {"HB_PAN": "invented"}})


def test_inputs_lists_the_optional_files_and_the_folder_ercot_osm_opens(data, monkeypatch, capsys):
    from chatlmp_market_ercot import paths
    from chatlmp_market_ercot.__main__ import main

    monkeypatch.setattr(paths, "EIA930", data / "eia930")  # none there: both six-month files are listed missing
    assert main(["inputs"]) == 1
    out = json.loads(capsys.readouterr().out)
    optional = {Path(o["file"]).name: o for o in out["optional"]}
    assert set(optional) == {paths.POPULATION.name, paths.PUDL.name}
    assert "not matched" in optional[paths.POPULATION.name]["without"] and optional[paths.PUDL.name]["get"]
    assert out["ercot_osm_opens"] == str(paths.OUT)
    interchange = [m for m in out["missing"] if "EIA930_INTERCHANGE" in m]
    assert interchange and "INTERCHANGE file" in interchange[0] and "BALANCE" not in interchange[0]


def test_a_build_without_the_outline_says_how_to_make_it(data, tmp_path, capsys):
    """The package's own build takes no --inputs: a missing Texas outline is named with the command that makes it,
    before anything is cut from the OpenStreetMap file."""
    from chatlmp_market_ercot.__main__ import main

    assert main(["build", "--source", str(tmp_path / "never-read.osm.pbf")]) == 4
    err = json.loads(capsys.readouterr().out)["error"]
    assert "texas.wkb" in err["message"] and "chatlmp_market_ercot outline" in err["fix"] and "--inputs" not in err["fix"]


def test_build_files_are_readable_by_others(tmp_path):
    from chatlmp_market_ercot.build import _write

    _write(tmp_path / "case.json", lambda p: p.write_text("{}"))
    assert (tmp_path / "case.json").stat().st_mode & 0o777 == 0o644


def test_a_verifier_fault_is_not_blamed_on_the_price_files(tmp_path, monkeypatch, capsys):
    from chatlmp_market_ercot import verify as V
    from chatlmp_market_ercot.__main__ import main

    def faulty(**k):
        raise V.DocumentError("ERCOT's verification document does not fit the shared schema: missing 'x'")

    monkeypatch.setattr(V, "verify", faulty)
    assert main(["verify", "--out", str(tmp_path)]) == 1
    err = json.loads(capsys.readouterr().out)["error"]
    assert err["code"] == "internal" and "--prices" not in err["fix"] and "verifier" in err["fix"]

    def unreadable(**k):
        raise ValueError("invented: an unreadable case")

    monkeypatch.setattr(V, "verify", unreadable)
    assert main(["verify", "--out", str(tmp_path)]) == 2
    assert "--prices" not in json.loads(capsys.readouterr().out)["error"]["fix"]


def test_cli_errors_are_json_with_a_fix(tmp_path, capsys):
    from chatlmp_market_ercot.__main__ import main

    assert main(["verify", "--out", str(tmp_path / "unbuilt")]) == 4
    err = json.loads(capsys.readouterr().out)["error"]
    assert err["code"] == "missing" and "build" in err["fix"]
    assert main(["outline", str(tmp_path / "no-such.zip")]) == 2
    assert json.loads(capsys.readouterr().out)["error"]["code"] == "invalid"


def test_case_terms_credit_the_optional_inputs_the_build_used():
    from chatlmp_market_ercot.case import FORM1_CREDIT, POPULATION_CREDIT, TERMS, terms

    assert terms({}) == TERMS
    both = terms({"inputs": {"population": "co-est.csv"}, "line_ratings": {"ratings": {"alpha": {345.0: 1.0}}}})
    assert POPULATION_CREDIT in both and FORM1_CREDIT in both and "CC-BY-4.0" in both
    assert FORM1_CREDIT not in terms({"line_ratings": {"status": "not used"}})


# Generic checks only: no absolute home path or file URL. A list of words that must never appear (names of private
# work, say) is not kept in this repository: point CHATLMP_PRIVATE_WORDS at a file outside it, one regular expression
# per line, and this test checks those too.
GENERIC = re.compile("|".join(re.escape(p) for p in ("/" + "Users/", "/" + "home/", "file" + "://")), re.I)  # as the
# core's tests/test_no_private_paths.py builds them, so this file's own text is not a hit there


def _public_files() -> list[Path]:
    files = [p for p in PKG.rglob("*") if p.is_file() and ".venv" not in p.parts and "__pycache__" not in p.parts
             and p.suffix in (".py", ".md", ".toml", ".json", ".txt")]
    page = REPO / "docs" / "markets" / "ercot.md"
    return files + ([page] if page.is_file() else [])


def _hits(pattern: re.Pattern) -> list[str]:
    return [f"{p.relative_to(REPO)}:{i}" for p in _public_files() for i, line in enumerate(p.read_text().splitlines(), 1)
            if pattern.search(line) and p.name != Path(__file__).name]


def test_public_files_name_no_home_path_or_file_url():
    assert not _hits(GENERIC), _hits(GENERIC)


def test_public_files_name_no_word_of_the_private_list():
    import os

    listed = os.environ.get("CHATLMP_PRIVATE_WORDS")
    if not listed or not Path(listed).is_file():
        pytest.skip("CHATLMP_PRIVATE_WORDS names no file: the private word list lives outside the repository")
    words = [w.strip() for w in Path(listed).read_text().splitlines() if w.strip() and not w.startswith("#")]
    pattern = re.compile("|".join(f"(?:{w})" for w in words), re.I)
    assert not _hits(pattern), _hits(pattern)


def test_the_core_alone_does_not_list_it(tmp_path):
    """With plug-ins switched off the core names no market (the core's hygiene tests hold the rest)."""
    code = "from chatlmp import plugins; print(plugins.names())"
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True,
                         env={"CHATLMP_PLUGINS": "", "CHATLMP_DATA": str(tmp_path), "PATH": "/usr/bin:/bin",
                              "HOME": str(tmp_path)}, timeout=120)
    assert out.returncode == 0, out.stderr
    assert out.stdout.strip() == "[]"
