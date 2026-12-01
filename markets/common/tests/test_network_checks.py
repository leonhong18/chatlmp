"""The network build's N1-N4 report (`network.checks`) on small invented builds written in tmp_path: every status it
gives (pass, fail, not_measured, reported; never not_applicable), the 1% small-class rule, SPP's West figures, a missing input,
the atomic write and the CLI. Every figure, pair and yardstick source here is invented. The names and bars are held to
the verifier's schema where that module is installed."""
from __future__ import annotations

import json
from pathlib import Path

import pandas as pd
import pytest
from chatlmp_markets.network import checks as C

N1_COLS = ["area", "class", "network_route_km", "raw_osm_route_km", "route_ratio", "network_circuit_km",
           "raw_osm_circuit_km", "circuit_ratio"]


def _n1_rows(area: str, classes: list[tuple[str, float, float]]) -> list[dict]:
    rows = [{"area": area, "class": c, "network_route_km": n, "raw_osm_route_km": r, "route_ratio": round(n / r, 3),
             "network_circuit_km": n, "raw_osm_circuit_km": r, "circuit_ratio": round(n / r, 3)} for c, n, r in classes]
    n, r = sum(x[1] for x in classes), sum(x[2] for x in classes)
    rows.append({"area": area, "class": "all", "network_route_km": n, "raw_osm_route_km": r,
                 "route_ratio": round(n / r, 3), "network_circuit_km": n, "raw_osm_circuit_km": r,
                 "circuit_ratio": round(n / r, 3)})
    return rows


def _pairs(rows: list[tuple[str, str, str]]) -> pd.DataFrame:
    return pd.DataFrame([{"pair": p, "status": s, "ties": 0 if s == "published-only" else 3, "strong_ties": 1,
                          "kvs": "345", "published_in": "" if s == "model-only" else "EIA-930",
                          "mean_abs_mw": 100.0, "note": note} for p, s, note in rows])


@pytest.fixture()
def east(tmp_path):
    d = tmp_path / "east"
    (d / "gate").mkdir(parents=True)
    (d / "assignment").mkdir()
    n1 = (
        # PJM: 765 kV is 0.5% of raw OSM and absent from the network: listed, not judged
        _n1_rows("PJM", [("765", 0.0, 5.0), ("345", 400.0, 405.0), ("138", 590.0, 590.0)])
        # MISO: 138 kV holds 20% of raw OSM at 0.80: a fail
        + _n1_rows("MISO", [("345", 800.0, 800.0), ("138", 160.0, 200.0)])
        # SPP: 230 kV at exactly 1% of raw OSM is judged, and fails
        + _n1_rows("SPP", [("345", 990.0, 990.0), ("230", 5.0, 10.0)])
        + _n1_rows("NYISO", [("345", 500.0, 510.0)])
        + _n1_rows("IESO", [("500", 300.0, 300.0), ("230", 700.0, 690.0)])
    )
    pd.DataFrame(n1, columns=N1_COLS).to_csv(d / "gate" / "n1.csv", index=False)
    yard = pd.DataFrame([
        # raw OSM rows in older polygons: never yardsticks, whatever their ratio
        ("PJM", "all", "circuit_km", 2000.0, 1000.0, 0.5, "raw OSM circuit-km in the operator's polygon"),
        ("SPP", "345", "route_km", 2000.0, 990.0, 0.495, "raw OSM route-km table"),
        # invented official figures: the numbers and the publications they name are made up
        ("SPP", "all", "circuit_km", 1250.0, 1000.0, 0.8, "Invented official figure A"),
        ("NYISO", "345", "circuit_km", 550.0, 500.0, 0.909, "Invented official table B"),
        ("NYISO", "115", "circuit_km", 100.0, 120.0, 1.2, "INVENTED OFFICIAL TABLE B"),
        ("IESO", "100-500", "circuit_km", 1050.0, 1000.0, 0.952, "Invented official report C circuit-km"),
        # a working annotation (a parenthesised note citing a section) is dropped from the published source
        ("IESO", "230", "circuit_km", 100.0, 100.0, 1.0, "Invented official figure D (invented note §9: invented)"),
    ], columns=["market", "class", "metric", "yardstick", "measured", "ratio", "source"])
    yard["low"], yard["high"], yard["ok"] = 0.75, 1.1, True
    yard.to_csv(d / "gate" / "yardsticks.csv", index=False)
    pjm = [(f"N{i}/PJM", "both", "") for i in range(10)]
    miso = [(f"MISO/M{i}", "both", "") for i in range(9)] + [("MISO/X", "published-only", "modelled as one yard")]
    spp = [(f"S{i}/SPP", "both", "") for i in range(9)] + [("SPP/Z", "published-only", "")]
    nyiso = [("NYISO/PJM", "both", ""), ("NYISO/Q", "model-only", "a tie nothing publishes")]
    ieso = [("IESO/NYISO", "both", ""), ("IESO/MHEB", "model-only", "both Canadian")]
    _pairs(pjm + miso + spp + nyiso + ieso).to_csv(d / "gate" / "pairs_vs_published.csv", index=False)
    dec = pd.DataFrame(
        [("station", "PJM", "operator")] * 5 + [("station", "PJM", "record")] * 2 + [("plant-tie", "PJM", "curated")]
        + [("unmapped-station", "PJM", "polygon")] + [("station", "PJM", "graph")]
        + [("junction", "PJM", "operator")] * 50  # not a station: never counted
        + [("station", "MISO", "polygon")] * 4 + [("station", "SPP", "operator")] + [("station", "NYISO", "graph")]
        + [("station", "IESO", "operator")],
        columns=["kind", "area", "tier"])
    dec["key"] = [f"k{i}" for i in range(len(dec))]
    dec.to_parquet(d / "assignment" / "decisions.parquet")
    return d


@pytest.fixture()
def west(tmp_path):
    d = tmp_path / "west"
    d.mkdir()
    cov = {"route_km_by_class_in_seed": {
        # CISO: 345 kV is 0.2% of raw OSM at 0.5: listed, not judged
        "CISO": {"network": {"500": 990.0, "345": 1.0, "230": 980.0}, "raw_osm_ac_tagged": {"500": 1000.0, "345": 2.0, "230": 1000.0}},
        "WACM+WAUW": {"network": {"345": 400.0, "230": 300.0}, "raw_osm_ac_tagged": {"345": 500.0, "230": 300.0}},
    }}
    (d / "coverage.json").write_text(json.dumps(cov))
    generic = "published interchange with no tie found: a scheduled path over a third BA, or a line the map lacks"
    ties = pd.DataFrame([
        ("AZPS", "CISO", 3, True, True, "match", ""),
        ("BANC", "CISO", 9, True, True, "match", ""),
        ("CISO", "LDWP", 4, True, True, "short", "ties carry less than the p99 flow"),
        ("BPAT", "CISO", 0, True, True, "missing_in_network", generic),
        ("CISO", "GRID", 0, True, True, "missing_in_network", "GRID is a generation-only BA: its flows are schedules"),
        ("CISO", "EPE", 0, True, False, "inactive", ""),
        ("CISO", "NEVP", 2, False, False, "not_published", "ties in the network with no published pair"),
        ("PSCO", "SWPW", 50, True, True, "match", ""),
        ("SWPW", "WALC", 0, True, True, "missing_in_network", generic),
    ], columns=["area_a", "area_b", "ties", "published", "active", "status", "note"])
    ties.to_csv(d / "tie_check.csv", index=False)
    pd.DataFrame([("s1", "CISO", "record"), ("s2", "CISO", "polygon"), ("s3", "CISO", "polygon"),
                  ("s4", "CISO", "operator"), ("s5", "WACM", "operator"), ("s6", "WAUW", "polygon"),
                  ("s7", "BPAT", "operator")], columns=["station", "area", "tier"]).to_csv(d / "assignment.csv", index=False)
    return d


def _status(docs, m):
    return {cid: c["status"] for cid, c in docs[m]["checks"].items()}


def test_names_and_bars_match_the_verifier():
    schema = pytest.importorskip("chatlmp_markets.verify.schema")
    for cid in C.NAMES:
        assert C.NAMES[cid] == schema.CHECKS[cid]
        assert C.BARS[cid] == schema.BARS[cid]
    assert set(C.STATUSES) == set(schema.STATUSES)


def test_east_statuses(east):
    docs = C.market_checks(east, None)
    assert list(docs) == ["pjm", "miso", "spp", "nyiso", "ieso"]
    # no official figure on hand is not measured, never "not applicable" (which the verifier counts as a pass)
    assert _status(docs, "pjm") == {"N1": "pass", "N2": "not_measured", "N3": "pass", "N4": "reported"}
    assert _status(docs, "miso") == {"N1": "fail", "N2": "not_measured", "N3": "pass", "N4": "reported"}
    assert _status(docs, "spp") == {"N1": "fail", "N2": "fail", "N3": "fail", "N4": "reported"}
    assert _status(docs, "nyiso") == {"N1": "pass", "N2": "pass", "N3": "pass", "N4": "reported"}
    assert _status(docs, "ieso") == {"N1": "pass", "N2": "pass", "N3": "not_measured", "N4": "reported"}
    for doc in docs.values():
        for cid, c in doc["checks"].items():
            assert c["id"] == cid and c["name"] == C.NAMES[cid] and c["bar"] == C.BARS[cid]
            if c["status"] in ("pass", "fail", "reported"):
                assert c["value"] is not None
            if c["status"] in ("fail", "not_measured", "not_applicable"):
                assert c["reason"].strip()
            assert c["status"] != "not_applicable"
            assert c["figures"]["by_construction"] is False and c["figures"]["limits"] == C.LIMITS[cid]
    assert "cannot see what OpenStreetMap itself lacks" in docs["pjm"]["checks"]["N1"]["figures"]["limits"]
    # each document names the cases it measured, by their case.npz checksum (the fixture builds have none: None): the
    # market's own and the core of its build, which `markets verify` measures by default
    assert set(docs["pjm"]["cases"]) == {"east-osm", "pjm-osm", "pjm-ac-osm"}
    assert docs["pjm"]["cases"]["pjm-osm"] == {"build": "east", "folder": "slices/pjm", "case_npz_sha256": None,
                                               "measured_here": True}
    assert docs["pjm"]["cases"]["east-osm"] == {"build": "east", "folder": "core", "case_npz_sha256": None,
                                                "measured_here": True}
    # no West build given: its cases and its core are not listed
    assert set(docs["spp"]["cases"]) == {"east-osm", "spp-osm", "spp-ac-osm"}
    assert "N3 cannot pass for this market" in docs["ieso"]["checks"]["N3"]["reason"]


def test_n1_small_classes_are_listed_not_judged(east):
    docs = C.market_checks(east, None)
    pjm = docs["pjm"]["checks"]["N1"]
    assert pjm["figures"]["ignored_small_classes"] == ["765"] and pjm["figures"]["failing"] == []
    assert pjm["value"] == pytest.approx(990 / 1000, abs=1e-3)
    miso = docs["miso"]["checks"]["N1"]
    assert miso["figures"]["failing"] == ["138"] and "138 kV at 0.8" in miso["reason"]
    spp = docs["spp"]["checks"]["N1"]
    assert spp["figures"]["ignored_small_classes"] == [] and spp["figures"]["failing"] == ["230"]


def test_n2_reads_only_official_rows(east):
    docs = C.market_checks(east, None)
    assert docs["pjm"]["checks"]["N2"]["reason"] == C.NO_OFFICIAL and "not 'not applicable'" in C.NO_OFFICIAL
    spp = docs["spp"]["checks"]["N2"]
    assert [r["metric"] for r in spp["figures"]["rows"]] == ["circuit_km"]
    assert spp["value"] == pytest.approx(0.8) and "all circuit_km" in spp["figures"]["failing"]
    assert spp["figures"]["rows"][0]["source"] == "Invented official figure A"
    nyiso = docs["nyiso"]["checks"]["N2"]
    assert len(nyiso["figures"]["rows"]) == 2 and nyiso["value"] == pytest.approx(500 / 550, abs=1e-3)
    # a working annotation citing a section is dropped from the source as published
    ieso = [r["source"] for r in docs["ieso"]["checks"]["N2"]["figures"]["rows"]]
    assert "Invented official figure D" in ieso and not any("§" in s for s in ieso)
    # every row carries its citation; an invented publication has none in the package's table, and the row says so
    for m in ("spp", "nyiso", "ieso"):
        for r in docs[m]["checks"]["N2"]["figures"]["rows"]:
            assert {"document", "edition", "url"} <= set(r) and r["document"] is None
            assert r["citation_note"] == C.NO_CITATION


def test_n2_rows_cite_their_publication_from_the_package_s_own_table():
    """The citation comes from the copy (`network/yardsticks.csv`), never from the build's working files: each
    publication behind an official figure, with its edition and URL, or a note saying what the copy does not record."""
    ieso = C.cite("IESO", "Hydro One 2023 MD&A official circuit-km")
    assert ieso["document"].startswith("Hydro One Limited, Management's Discussion and Analysis for the years ended")
    assert ieso["edition"] == "year-end 2023, information as of February 12, 2024"
    assert ieso["url"] == "https://www.hydroone.com/investorrelations/Reports/2023%20YE%20HOL%20MDA.pdf"
    nyiso = C.cite("NYISO", "NYISO Gold Book 2026 Table VI-2")
    assert nyiso["document"] == "NYISO Gold Book 2026, Table VI-2" and nyiso["url"] is None
    assert "no URL and no publication date" in nyiso["citation_note"]  # not on disk: said, never invented
    spp = C.cite("SPP", "SPP Fast Facts official 72979 mi")
    assert spp["url"] == "https://www.spp.org/about-us/fast-facts/" and "October 2026" in spp["edition"]
    assert C.cite("PJM", "SPP Fast Facts official 72979 mi")["document"] is None  # another market's publication
    for d in C.yardstick_documents():
        assert d["market"] in C.EAST_MARKETS.values() and d["match"].lower() in C.OFFICIAL
        assert d["document"] and d["edition"] and (d["url"].startswith("https://") or "no URL" in d["note"])


def test_the_yardstick_table_restates_the_committed_sources_pages():
    """Each citation is the one the market package's own sources page (or parameter table) records."""
    root = Path(__file__).resolve().parents[3] / "markets"
    by = {d["market"]: d for d in C.yardstick_documents()}
    ieso = (root / "ieso" / "docs" / "sources.md").read_text(encoding="utf-8")
    assert all(by["IESO"][k] in ieso for k in ("document", "edition", "url"))
    nyiso = (root / "nyiso" / "docs" / "sources.md").read_text(encoding="utf-8")
    assert "Gold Book 2026 (Table VI-2)" in nyiso
    # the page gives the Gold Book no URL or date, so neither does the table (its note says so)
    assert not any("http" in line for line in nyiso.splitlines() if "gold book" in line.lower())
    assert by["NYISO"]["url"] == "" and "no URL" in by["NYISO"]["note"]
    spp = (root / "spp" / "src" / "chatlmp_spp" / "params" / "footprint.csv").read_text(encoding="utf-8")
    assert by["SPP"]["url"] in spp and "updated October 2026" in spp and "2026-11-08" in spp


def test_n3_pairs(east):
    docs = C.market_checks(east, None)
    miso = docs["miso"]["checks"]["N3"]
    assert miso["value"] == pytest.approx(0.9) and miso["figures"]["explained_misses"] == ["MISO/X"]
    spp = docs["spp"]["checks"]["N3"]
    assert spp["value"] == pytest.approx(0.9) and spp["figures"]["unexplained"] == ["SPP/Z"]
    assert "SPP/Z" in spp["reason"]
    nyiso = docs["nyiso"]["checks"]["N3"]
    assert [x["pair"] for x in nyiso["figures"]["model_only"]] == ["NYISO/Q"] and nyiso["figures"]["eia930_pairs"] == 2
    ieso = docs["ieso"]["checks"]["N3"]
    assert ieso["value"] is None and "EIA-930" in ieso["reason"]
    assert [x["pair"] for x in ieso["figures"]["published"]] == ["IESO/NYISO"]


def test_n3_names_every_miss_with_its_explanation_whatever_the_verdict():
    base = {"eia930_pairs": 10, "present": 9, "share_present": 0.9, "unexplained": [], "explained_misses": ["A/B"],
            "misses": [{"pair": "A/B", "explanation": "a generation-only BA"}]}
    e = C._n3_verdict(dict(base), "pairs.csv")
    assert e["status"] == "pass" and e["reason"].startswith("missing: A/B (a generation-only BA); passes only because")
    assert "without them it would fail" in e["reason"] and e["figures"]["passes_on_explanations"] == ["A/B"]
    e = C._n3_verdict({**base, "present": 8, "share_present": 0.8, "unexplained": ["A/C"],
                       "misses": base["misses"] + [{"pair": "A/C", "explanation": ""}]}, "pairs.csv")
    assert e["status"] == "fail" and "A/B (a generation-only BA)" in e["reason"] and "A/C (no explanation)" in e["reason"]
    assert "below 0.90" in e["reason"]
    e = C._n3_verdict({**base, "present": 10, "share_present": 1.0, "explained_misses": [], "misses": []}, "pairs.csv")
    assert e["status"] == "pass" and "reason" not in e


def test_n4_tiers(east):
    pjm = C.market_checks(east, None)["pjm"]["checks"]["N4"]
    f = pjm["figures"]
    assert f["stations"] == 10 and f["by_tier"]["operator"] == 5 and f["by_tier"]["record"] == 2
    assert pjm["value"] == pytest.approx(0.8)  # operator, record and curated: 8 of 10
    assert set(C.TIERS) <= set(f["share_by_tier"])


def test_west_caiso_and_spp_west_figures(east, west):
    docs = C.market_checks(east, west)
    assert list(docs) == ["pjm", "miso", "spp", "nyiso", "ieso", "caiso"]
    assert _status(docs, "caiso") == {"N1": "pass", "N2": "not_measured", "N3": "fail", "N4": "reported"}
    assert docs["caiso"]["cases"]["caiso-osm"]["measured_here"] is True and set(docs["caiso"]["cases"]) == {
        "west-osm", "caiso-osm", "caiso-ac-osm"}
    assert docs["spp"]["cases"]["spp-west-osm"]["measured_here"] is False and docs["spp"]["cases"]["spp-osm"]["measured_here"]
    assert docs["spp"]["cases"]["west-osm"]["measured_here"] is False and docs["spp"]["cases"]["east-osm"]["measured_here"]
    ca = docs["caiso"]["checks"]
    assert ca["N1"]["figures"]["measure"] == "route_km" and ca["N1"]["figures"]["ignored_small_classes"] == ["345"]
    n3 = ca["N3"]["figures"]
    assert n3["eia930_pairs"] == 5 and n3["present"] == 3 and ca["N3"]["value"] == pytest.approx(0.6)
    assert n3["unexplained"] == ["BPAT/CISO"] and n3["explained_misses"] == ["CISO/GRID"]
    assert [x["pair"] for x in n3["published_inactive"]] == ["CISO/EPE"]
    assert [x["pair"] for x in n3["model_only"]] == ["CISO/NEVP"]
    assert ca["N4"]["value"] == pytest.approx(0.5) and ca["N4"]["figures"]["stations"] == 4
    spp_east_only = C.market_checks(east, None)["spp"]["checks"]
    spp = docs["spp"]["checks"]
    for cid in C.NAMES:  # the West's figures never change SPP's verdict
        assert spp[cid]["status"] == spp_east_only[cid]["status"]
        assert spp[cid]["value"] == spp_east_only[cid]["value"]
    assert spp["N1"]["figures"]["west_route_km"]["failing"] == ["345"]
    assert spp["N3"]["figures"]["west_pairs"]["unexplained"] == ["SWPW/WALC"]
    assert spp["N4"]["figures"]["west_tiers"]["stations"] == 2
    assert "not SPP's footprint" in spp["N1"]["figures"]["west_note"]
    assert "west_note" not in spp["N2"]["figures"]


def test_west_alone_gives_caiso_only(west):
    assert list(C.market_checks(None, west)) == ["caiso"]


def test_a_missing_input_is_not_measured(east):
    (east / "gate" / "pairs_vs_published.csv").unlink()
    docs = C.market_checks(east, None)
    for m in C.EAST_MARKETS:
        n3 = docs[m]["checks"]["N3"]
        assert n3["status"] == "not_measured" and "gate/pairs_vs_published.csv is missing" in n3["reason"]
        assert docs[m]["checks"]["N1"]["status"] in ("pass", "fail")


def test_entry_refuses_a_verdict_without_its_figure():
    with pytest.raises(ValueError):
        C.entry("N1", "pass")
    with pytest.raises(ValueError):
        C.entry("N1", "fail", 0.5)
    with pytest.raises(ValueError):
        C.entry("N9", "pass", 1.0)


def test_write_is_atomic_json_the_verifier_reads(east, west, tmp_path):
    out = tmp_path / "out"
    paths = C.write(east, west, out)
    assert sorted(p.name for p in paths) == sorted(f"{m}.json" for m in C.MARKETS)
    assert sorted(p.name for p in out.iterdir()) == sorted(p.name for p in paths)  # no temp file left behind
    for p in paths:
        doc = json.loads(p.read_text())  # strict JSON: no NaN
        assert doc["schema_version"] == 1 and doc["market"] == p.stem and doc["source"] == "network build"
        assert doc["built"].endswith("Z") and list(doc["checks"]) == ["N1", "N2", "N3", "N4"]
        assert str(tmp_path) not in p.read_text()  # sources are relative to the build


def test_the_verifier_accepts_every_entry(east, west, tmp_path):
    schema = pytest.importorskip("chatlmp_markets.verify.schema")
    for doc in C.market_checks(east, west).values():
        for cid, e in doc["checks"].items():
            schema.check(cid, e["status"], e["value"], e["figures"], e.get("reason", ""), e.get("source", ""))


def test_cli(east, west, tmp_path, capsys):
    out = tmp_path / "cli"
    assert C.main(["--east", str(east), "--west", str(west), "--out", str(out)]) == 0
    assert (out / "caiso.json").exists() and (out / "pjm.json").exists()
    printed = capsys.readouterr().out
    assert "caiso" in printed and "N3 fail" in printed
    with pytest.raises(SystemExit):
        C.main(["--out", str(out)])
