"""The Form 1 ratings, the ties, the load cap, the outline and the release build, on invented fixtures only."""
from __future__ import annotations

import json
import sys
import types
from pathlib import Path

import numpy as np
import pandas as pd
import pytest
import shapely


@pytest.mark.parametrize("text, want", [('795 ACSR "Drake"', (1, 795.0)), ("2-959 ACSS", (2, 959.0)),
                                        ("2x795.0\xa0 ACSR", (2, 795.0)), ('4/0 ACSR "Penguin"', (1, 211.6)),
                                        ("T2-477 ACSR", (2, 477.0)), ("", None), (None, None), ("copper", None)])
def test_form1_conductor_text(text, want):
    from chatlmp_market_ercot.form1 import parse

    assert parse(text) == want


def test_ampacity_passes_through_the_core_conductors():
    from chatlmp.model import typical as T
    from chatlmp_market_ercot.form1 import ampacity

    for cond, kcmil in ((T.DRAKE, 795.0), (T.CARDINAL, 954.0), (T.BITTERN, 1272.0)):
        assert ampacity(kcmil) == pytest.approx(cond.ampacity, rel=0.02)


def test_an_owners_rating_is_its_circuit_mile_median_in_its_latest_year(tmp_path):
    from chatlmp_market_ercot.form1 import ampacity, utility_ratings

    # INVENTED rows in PUDL's schedule-422 shape: one owner filing under two names, an older year that must be ignored,
    # and another utility that is not the owner
    rows = [(2025, "Alpha Wires Co", 138.0, 10.0, 1, "795 ACSR"), (2025, "Alpha Wires Co", 138.0, 30.0, 1, "2-959 ACSS"),
            (2025, "Alpha Wires North LLC", 138.0, 5.0, 2, "1590 ACSR"), (2021, "Alpha Wires Co", 138.0, 999.0, 1, "4/0 ACSR"),
            (2025, "Some Other Utility", 138.0, 999.0, 1, "4/0 ACSR")]
    df = pd.DataFrame(rows, columns=["report_year", "utility_name_ferc1", "operating_voltage_kv",
                                     "transmission_line_length_miles", "num_transmission_circuits",
                                     "conductor_size_and_material"])
    p = tmp_path / "t.parquet"
    df.to_parquet(p)
    r, rep = utility_ratings(p, {"alpha": "alpha wires"}, classes=(138.0,))
    assert r["alpha"][138.0] == round(2 * ampacity(959.0) * 3 ** 0.5 * 138.0 / 1000.0)  # 30 of 50 circuit-miles
    assert rep["owners"]["alpha"]["classes"]["138"]["circuit_miles"] == 50.0


def _invented_form1(tmp_path):
    # INVENTED rows in PUDL's schedule-422 shape: one filer writes its 345 kV bundles, the other never does
    rows = [(2025, "Alpha Wires Co", 345.0, 100.0, 1, "2-954 ACSR"), (2025, "Alpha Wires Co", 138.0, 50.0, 1, "795 ACSR"),
            (2025, "Beta Delivery LLC", 345.0, 100.0, 1, "954 ACSR"), (2025, "Beta Delivery LLC", 138.0, 10.0, 1, "1590 ACSR"),
            (2004, "Gamma Power", 138.0, 99.0, 1, "795 ACSR")]
    df = pd.DataFrame(rows, columns=["report_year", "utility_name_ferc1", "operating_voltage_kv",
                                     "transmission_line_length_miles", "num_transmission_circuits",
                                     "conductor_size_and_material"])
    p = tmp_path / "f1.parquet"
    df.to_parquet(p)
    return p


def test_utility_ratings_per_owner_read_unwritten_bundles_and_skip_stale_filers(tmp_path):
    from chatlmp_market_ercot.form1 import ampacity, utility_ratings

    r, rep = utility_ratings(_invented_form1(tmp_path), {"alpha": "alpha", "beta": "beta", "gamma": "gamma"})
    twin_954 = round(2 * ampacity(954.0) * 3 ** 0.5 * 345.0 / 1000.0)
    assert r["alpha"][345.0] == twin_954  # written as a bundle
    assert r["beta"][345.0] == twin_954  # never written: read with the class's typical two subconductors
    assert "bundle_assumed" in rep["owners"]["beta"]["classes"]["345"]
    assert "bundle_assumed" not in rep["owners"]["alpha"]["classes"]["345"]
    assert "gamma" not in r  # its last Form 1 is older than min_year: typical values


def test_rate_lines_by_owner_typical_elsewhere_and_reports_coverage():
    from chatlmp_market_ercot.form1 import rate_lines

    kind = ["line", "line", "line", "transformer", "line"]
    kv = [345.0, 138.0, 138.0, 345.0, 69.0]
    km = [10.0, 20.0, 30.0, 0.0, 40.0]
    owner = ["alpha", "alpha", None, None, "alpha"]
    ratings = {"alpha": {345.0: 1000.0, 138.0: 300.0}}
    typical = {345.0: 1190.0, 138.0: 217.0, 69.0: 108.0}
    why = ["", "", "operator files no Form 1", "", ""]
    rate, rep = rate_lines(kind, kv, km, owner, ratings, typical, why)
    assert rate[:3].tolist() == [1000.0, 300.0, 217.0] and np.isnan(rate[3]) and rate[4] == 108.0
    assert rep["form1_km_share"] == pytest.approx(30.0 / 100.0)
    assert rep["by_source_km_share"]["typical: operator files no Form 1"] == pytest.approx(0.3)
    assert rep["by_source_km_share"]["typical: owner has no Form 1 lines of this class"] == pytest.approx(0.4)


def test_line_owners_take_the_operator_tag_first_then_the_county():
    from chatlmp_market_ercot.ownership import line_owners, owner_of

    assert owner_of("Oncor") == "oncor" and owner_of("CenterPoint Energy") == "centerpoint"
    assert owner_of("Lower Colorado River Authority") is None and owner_of(None) is None
    # INVENTED: two counties, each a box around one bus; four lines. The utility and operator names are real, because
    # `OWNERS` matches them; the ids, places and sales are invented
    branches = pd.DataFrame({"kind": ["line"] * 4, "f": [0, 0, 1, 1], "ways": ["1", "2", "3;4", "5"],
                             "km": [1.0, 1.0, 1.0, 1.0]})
    lines = pd.DataFrame({"osm_id": [1, 2, 3, 4, 5], "operator": ["Oncor", "Austin Energy", None, None, None]})
    counties = pd.DataFrame({"county": ["east", "west"], "cell": [shapely.box(-1, -1, 1, 1), shapely.box(9, -1, 11, 1)]})
    utilities = pd.DataFrame({"county": ["east", "west", "west"], "name": ["X Coop", "CenterPoint Energy", "Y Coop"],
                              "ba": ["ERCO"] * 3, "mwh": [5.0, 9.0, 1.0]})
    owner, why, rep = line_owners(branches, lines, np.array([0.0, 10.0]), np.array([0.0, 0.0]), counties, utilities)
    assert owner.tolist() == ["oncor", None, "centerpoint", "centerpoint"]
    assert why[1] == "operator files no Form 1"
    assert rep["by_evidence_km_share"] == {"operator": 0.5, "county": 0.5}


def test_ties_split_each_neighbours_flow_and_leave_out_far_converters():
    from chatlmp_market_ercot import ties as T

    # INVENTED: three converter sites; one has no station within reach (another system's)
    site = pd.DataFrame({"x": [0.0, 50_000.0, 900_000.0], "y": [0.0, 0.0, 0.0], "lon": [-98.0, -97.5, -104.0],
                         "lat": [26.0, 26.1, 32.8], "names": ["A tie", "B tie", "Far tie"],
                         "neighbour": ["CEN", "CEN", "SWPP"]})
    bx, by = np.array([1_000.0, 51_000.0, 100_000.0]), np.zeros(3)
    out, rep = T.place(site, {"CEN": 100.0, "SWPP": 400.0}, bx, by, np.ones(3, bool))
    assert [t["injection_mw"] for t in out] == [-50.0, -50.0]
    assert rep["pairs_modelled"] == ["CEN"] and [u["site"] for u in rep["unplaced"]] == ["Far tie"]


def test_pairs_read_an_invented_interchange_file(tmp_path):
    from chatlmp_market_ercot import ties as T

    # INVENTED: an EIA-930-shaped INTERCHANGE file
    pd.DataFrame([["ERCO", "07/02/2026", 17, "SWPP", "1,200"], ["ERCO", "07/02/2026", 17, "CEN", -30],
                  ["ERCO", "07/02/2026", 18, "SWPP", 5], ["OTHR", "07/02/2026", 17, "SWPP", 9]],
                 columns=["Balancing Authority", "Data Date", "Hour Number", "Directly Interconnected Balancing Authority",
                          "Interchange (MW)"]).to_csv(tmp_path / "EIA930_INTERCHANGE_2026_Jul_Dec.csv", index=False)
    assert T.pairs(tmp_path, "2026-07-02", 17) == {"SWPP": 1200.0, "CEN": -30.0}


def test_spread_puts_a_utilitys_sales_where_its_population_is():
    from chatlmp_market_ercot.footprint import spread

    # INVENTED: a big utility listing a city county and an edge county, a small one serving only the edge county
    sales = pd.DataFrame({"utility": [1, 2], "ba": ["ERCO", "ERCO"], "mwh": [1000.0, 10.0]})
    terr = pd.DataFrame({"utility": [1, 1, 2], "county": ["city", "edge", "edge"]})
    even = spread(sales, terr).set_index("county")["mwh"]
    assert even["city"] == 500.0 and even["edge"] == 510.0
    pop = spread(sales, terr, {"city": 990_000.0, "edge": 10_000.0}).set_index("county")["mwh"]
    assert pop["city"] == pytest.approx(990.0) and pop["edge"] == pytest.approx(20.0)
    assert pop.sum() == pytest.approx(1010.0)  # nothing lost or made


def test_county_population_reads_invented_estimates(tmp_path):
    from chatlmp_market_ercot.footprint import county_population

    # INVENTED rows in the Census county estimates layout (a state row, then two county rows)
    (tmp_path / "SYNTHETIC").write_text("Invented values in the Census county estimates layout, for tests only.\n")
    rows = [("040", "48", "000", "Texas", "Texas", 100, 110), ("050", "48", "201", "Texas", "Harris County", 60, 66),
            ("050", "48", "089", "Texas", "Colorado County", 2, 3), ("050", "22", "001", "Louisiana", "Acadia Parish", 5, 5)]
    pd.DataFrame(rows, columns=["SUMLEV", "STATE", "COUNTY", "STNAME", "CTYNAME", "POPESTIMATE2023",
                                "POPESTIMATE2024"]).to_csv(tmp_path / "co-est.csv", index=False, encoding="latin-1")
    assert county_population(tmp_path / "co-est.csv") == {"harris": 66.0, "colorado": 3.0}


def test_load_cap_spills_to_neighbours_with_room():
    from chatlmp_market_ercot import load as LD

    # INVENTED: one county, two 138 kV buses 1 km apart; the first's branches are weak
    x, y, kv, st = np.array([0.0, 1000.0]), np.zeros(2), np.array([138.0, 138.0]), np.ones(2, bool)
    counties = pd.DataFrame({"ercot": [True], "ercot_mwh": [1.0], "x": [0.0], "y": [0.0],
                             "cell": [shapely.box(-5_000, -5_000, 5_000, 5_000)]})
    weight = np.array([100.0, 1000.0])
    pd_, rep = LD.allocate(300.0, x, y, kv, st, counties, weight=weight)
    assert pd_.sum() == pytest.approx(300.0)
    assert pd_[0] <= LD.CAP_SHARE * weight[0] + 1e-9 and rep["mw_spilled_to_neighbours"] >= 0


def test_release_registers_only_when_the_shared_layer_is_there(monkeypatch, tmp_path):
    from chatlmp_market_ercot import release as RL

    monkeypatch.setitem(sys.modules, "chatlmp_markets", None)  # not installed
    assert RL.register() is False
    seen = {}
    fake = types.ModuleType("chatlmp_markets.release")
    fake.register_builder = lambda name, fn, path="core", sources=None: seen.update(name=name, fn=fn, path=path,
                                                                                     sources=sources)
    pkg = types.ModuleType("chatlmp_markets")
    pkg.release = fake
    monkeypatch.setitem(sys.modules, "chatlmp_markets", pkg)
    monkeypatch.setitem(sys.modules, "chatlmp_markets.release", fake)
    assert RL.register() is True
    assert seen == {"name": "ercot", "fn": RL.release_build, "path": "core", "sources": RL.sources()}


@pytest.fixture
def registered(monkeypatch):
    """ERCOT's builder registered with the real shared release, in registries of this test's own."""
    from chatlmp_markets.release import layout
    from chatlmp_market_ercot import release as RL

    monkeypatch.setattr(layout, "_BUILDERS", {})
    monkeypatch.setattr(layout, "_BUILDER_SOURCES", {})
    assert RL.register() is True
    return {s["id"]: s for s in layout.builder_sources("ercot")}


def test_the_registration_names_every_source_the_build_reads_with_its_licence(registered):
    from chatlmp_market_ercot import paths
    from chatlmp_market_ercot import release as RL
    from chatlmp_market_ercot.network import SERIES_CAP_SITES

    # every download the build names (`paths.URLS`), the OpenStreetMap extract and the series-capacitor table it restates
    assert set(RL.INPUT_SOURCE) == set(paths.URLS) | {"extract", "series_cap_sites", "series_cap_count"}
    assert SERIES_CAP_SITES and set(RL.INPUT_SOURCE.values()) == set(registered)
    for s in registered.values():
        assert all(isinstance(s.get(k), str) and s[k] for k in ("name", "licence", "attribution", "url", "use")), s
    assert registered["osm"]["licence"] == "ODbL-1.0" and registered["osm"]["attribution"] == "© OpenStreetMap contributors"
    assert {registered[i]["licence"] for i in ("eia-860", "eia-861", "eia-930", "census-gazetteer", "census-population",
                                               "census-boundary")} == {"public-domain"}
    pudl = registered["pudl-ferc1"]
    assert pudl["licence"] == "CC-BY-4.0" and "PUDL" in pudl["attribution"] and "CC-BY-4.0" in pudl["attribution"]
    for sid, p in (("eia-860", paths.EIA860), ("eia-861", paths.EIA861), ("census-gazetteer", paths.GAZETTEER),
                   ("census-population", paths.POPULATION), ("census-boundary", paths.CENSUS_STATES)):
        assert registered[sid]["vintage"] in p.name, sid  # the year the file it reads carries
    assert registered["eia-930"]["vintage"] == RL.DEFAULT_HOUR[:4]


def test_pudls_credit_gives_its_report_years_and_its_licence_address(monkeypatch, tmp_path):
    from chatlmp_market_ercot import release as RL

    p = tmp_path / "out_ferc1__yearly_transmission_lines_sched422.parquet"
    pd.DataFrame({"report_year": [2019, 2025, 2021], "utility_id_ferc1": [1, 2, 3]}).to_parquet(p)  # INVENTED rows
    monkeypatch.setattr(RL.paths, "PUDL", p)
    pudl = {s["id"]: s for s in RL.sources()}["pudl-ferc1"]
    assert pudl["vintage"] == "report years 2019-2025"
    assert "https://creativecommons.org/licenses/by/4.0/" in RL.PUDL_CREDIT == pudl["attribution"]
    monkeypatch.setattr(RL.paths, "PUDL", tmp_path / "absent.parquet")
    assert "vintage" not in {s["id"]: s for s in RL.sources()}["pudl-ferc1"]


def test_a_packed_ercot_build_carries_every_sources_credit(registered, monkeypatch, tmp_path):
    import tarfile

    from chatlmp.osm_region import source as SRC
    from chatlmp_markets import release
    from chatlmp_market_ercot import release as RL

    texas = tmp_path / "texas.wkb"
    texas.write_bytes(shapely.box(0, 0, 1e6, 1e6).wkb)  # INVENTED: a square the size of a state, in metres

    class Src:  # INVENTED: stands in for the OpenStreetMap file
        def describe(self):
            return "invented source"

    def invented_build(*, out, extract, hour, log):  # INVENTED: a one-bus case in the build's layout
        out.mkdir(parents=True)
        np.savez_compressed(out / "case.npz", bus=np.zeros((1, 13)))
        (out / "case.json").write_text(json.dumps({"id": "ercot-osm", "meta": {}}))
        return {"built": "2026-11-30", "hour": {"date": "2026-10-10", "hour_ending": 17}}

    monkeypatch.setattr(SRC, "open_source", lambda p: Src())
    monkeypatch.setattr(SRC, "extract", lambda src, cfg, out, refresh, log: (Path(out) / "extract").mkdir(parents=True))
    monkeypatch.setattr(RL.paths, "check_downloads", lambda: [])
    monkeypatch.setattr(RL, "build", invented_build)
    RL.release_build(source=tmp_path / "x.gpkg", inputs={"texas": texas}, out=tmp_path / "out", log=lambda *a: None)
    pins = release.pack({"ercot": tmp_path / "out"}, tmp_path / "dist", release="r1", assets=["ercot"])
    with tarfile.open(tmp_path / "dist" / pins["assets"]["ercot"]["file"]) as tar:
        info = json.loads(tar.extractfile("ercot/asset.json").read())
        attribution = tar.extractfile("ercot/ATTRIBUTION.md").read().decode()
    assert [s["id"] for s in info["sources"]] == [s["id"] for s in RL.sources()] and info["enriched"] == []
    for s in RL.sources():
        assert s["attribution"] in attribution and s["licence"] in attribution, s["id"]
    assert f"used under CC-BY-4.0: {RL.PUDL_CREDIT}" in attribution


def test_release_build_says_it_was_not_enriched(monkeypatch, tmp_path):
    from chatlmp.osm_region import source as SRC
    from chatlmp_market_ercot import release as RL

    texas = tmp_path / "texas.wkb"
    texas.write_bytes(shapely.box(0, 0, 1e6, 1e6).wkb)  # INVENTED: a square the size of a state, in metres

    class Src:  # INVENTED: stands in for the OpenStreetMap file
        def describe(self):
            return "invented source"

    monkeypatch.setattr(SRC, "open_source", lambda p: Src())
    monkeypatch.setattr(SRC, "extract", lambda src, cfg, out, refresh, log: (Path(out) / "extract").mkdir(parents=True))
    monkeypatch.setattr(RL.paths, "check_downloads", lambda: [])
    monkeypatch.setattr(RL, "build", lambda **k: {"built": "now", "hour": {"date": "2026-07-02", "hour_ending": 17}})
    rep = RL.release_build(source=tmp_path / "x.gpkg", inputs={"texas": texas}, out=tmp_path / "out")
    on_disk = json.loads((tmp_path / "out" / "report.json").read_text())
    assert on_disk["enriched"] == [] == rep["enriched"] and on_disk["case"] == "ercot-osm"
    assert (tmp_path / "out" / "extract" / "texas.wkb").read_bytes() == texas.read_bytes()


def test_release_build_refuses_any_inputs_but_the_texas_outline(tmp_path):
    from chatlmp_market_ercot import release as RL

    yaml = tmp_path / "west.yaml"
    yaml.write_text("eia860: some.zip\n")  # INVENTED: another market's inputs file
    tiny = tmp_path / "tiny.wkb"
    tiny.write_bytes(shapely.box(0, 0, 1, 1).wkb)
    for bad in (yaml, tiny, {"texas": yaml}, {"eia860": "x"}, tmp_path / "missing.wkb"):
        with pytest.raises(Exception) as e:
            RL._texas(bad)
        assert "outline" in str(getattr(e.value, "fix", "")) + str(e.value), bad


def test_outline_takes_texas_from_a_states_file_and_projects_it(tmp_path):
    import pyogrio.raw

    from chatlmp_market_ercot import outline as O

    # INVENTED: a states file with two lon/lat boxes, one of them labelled TX
    p = tmp_path / "states.geojson"
    geom = np.array([shapely.box(-100, 30, -99, 31).wkb, shapely.box(-80, 40, -79, 41).wkb], dtype=object)
    pyogrio.raw.write(p, geom, [np.array(["TX", "XX"], dtype=object)], fields=["STUSPS"], geometry_type="Polygon",
                      crs="EPSG:4269", driver="GeoJSON")
    out = O.write(p, tmp_path / "extract" / "texas.wkb")
    g = shapely.from_wkb((tmp_path / "extract" / "texas.wkb").read_bytes())
    assert 9_000 < out["area_km2"] < 12_000 and abs(g.centroid.x) < 2e6  # one degree square, in metres near Texas
    other = tmp_path / "other.geojson"  # INVENTED: a file without the states' STUSPS column
    pyogrio.raw.write(other, geom[:1], [np.array(["x"], dtype=object)], fields=["NAME"], geometry_type="Polygon",
                      crs="EPSG:4269", driver="GeoJSON")
    with pytest.raises(ValueError, match="STUSPS"):
        O.texas(other)
    with pytest.raises(FileNotFoundError):
        O.texas(tmp_path / "none.zip")
