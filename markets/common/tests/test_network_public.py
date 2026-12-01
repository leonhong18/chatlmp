"""The East build reads public sources only: the inputs file refuses ISO files, ERCOT case files and polygon files of
unknown terms; ISO files reach only the local enrichment; ERCOT is cut by a drawn footprint. Nothing here reads a real
data file."""
from __future__ import annotations

import inspect
import json
import re

import pandas as pd
import pytest
import shapely
import yaml
from shapely.geometry import box

from chatlmp_markets.network import east, east_build, enrich
from chatlmp_markets.network.assign import Decision

REFUSED = (*enrich.ENRICH_INPUTS, "ercot_case", "polygons")


def _write(tmp_path, d, name="inputs.yaml"):
    p = tmp_path / name
    p.write_text(yaml.safe_dump(d))
    return p


# ---- the inputs file ------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("key", REFUSED)
def test_the_inputs_file_refuses_every_iso_or_restricted_key(tmp_path, key):
    p = _write(tmp_path, {"gpkg": "na-power.gpkg", "eia861": "f8612025.zip", key: "somewhere/file.csv"})
    with pytest.raises(ValueError, match=re.escape(repr(key))) as e:
        east_build.load_inputs(p)
    assert "--enrich" in str(e.value)
    with pytest.raises(ValueError, match="--enrich"):  # a mapping handed to `run` directly is held to the same list
        east_build.run({"gpkg": "x.gpkg", key: "y"}, tmp_path / "out")
    assert not (tmp_path / "out").exists()


def test_a_public_inputs_file_loads_with_paths_beside_it(tmp_path):
    d = {"gpkg": "osm/na-power.gpkg", "census_counties": "/abs/gaz.zip", "eia860": "eia/eia8602025.zip", "eia861": "eia/f8612025.zip",
         "eia930": "eia/interchange.csv", "yardsticks": "yardsticks.csv", "footprints": "footprints.geojson", "equiv_tol": 3e-5,
         "equiv_max_per_bus": 150, "keep_converters": [1, 2]}
    assert set(d) == set(east_build.PUBLIC_INPUTS) - {"operator_rules"}
    out = east_build.load_inputs(_write(tmp_path, d))
    assert out["gpkg"] == str(tmp_path / "osm" / "na-power.gpkg")
    assert out["census_counties"] == "/abs/gaz.zip"
    assert out["equiv_tol"] == 3e-5 and out["keep_converters"] == [1, 2]
    assert "operator_rules" not in out
    assert east_build.operator_rules_path(out).name == "operator_rules.csv"  # the packaged table by default


def test_the_inputs_file_needs_the_geopackage(tmp_path):
    with pytest.raises(ValueError, match="gpkg"):
        east_build.load_inputs(_write(tmp_path, {"eia861": "f.zip"}))


def test_the_enrichment_file_takes_iso_files_only(tmp_path):
    p = _write(tmp_path, {"pjm_bus_model": "pjm/bus.xlsx", "flowgates": ["a.csv", "/abs/b.csv"], "tie_candidates": [["mine", "c.csv", "osm_id"]]}, "local.yaml")
    files = enrich.load_enrich(p)
    assert files["pjm_bus_model"] == str(tmp_path / "pjm" / "bus.xlsx")
    assert files["flowgates"] == [str(tmp_path / "a.csv"), "/abs/b.csv"]
    assert files["tie_candidates"] == [["mine", str(tmp_path / "c.csv"), "osm_id"]]
    assert enrich.used(files) == ["flowgates", "pjm_bus_model", "tie_candidates"]
    with pytest.raises(ValueError, match="gpkg"):
        enrich.load_enrich(_write(tmp_path, {"gpkg": "x.gpkg"}, "bad.yaml"))


# ---- the public path never names an ISO input -----------------------------------------------------------------------
def test_the_public_build_never_names_an_iso_input_or_the_ercot_case():
    sources = {m.__name__: inspect.getsource(m) for m in (east_build, east)}
    for name, src in sources.items():
        for key in (*enrich.ENRICH_INPUTS, "ercot_case"):
            assert not re.search(rf"\b{key}\b", src), f"{name} names {key!r}: ISO files belong to the enrichment only"
        # `polygons` is a word the build uses for its own footprints; it must never be read from the inputs
        assert not re.search(r"""inputs(\.get\(|\[)\s*["']polygons["']""", src), f"{name} reads polygon files from the inputs"
    assert "ercot_case" not in inspect.signature(east.build_core).parameters
    assert list(inspect.signature(east.build_core).parameters)[:2] == ["source", "out"]
    assert not hasattr(east, "ercot_way_ids")
    run = inspect.signature(east_build.run)
    assert run.parameters["enrich"].default is None and run.parameters["enrich"].kind is inspect.Parameter.KEYWORD_ONLY


def test_the_enrichment_adds_iso_evidence_only_when_given(monkeypatch):
    """`collect` reads only the files it is given; with none it adds nothing."""
    nodes = pd.DataFrame({"key": ["S1"], "name": ["Xmplstone"], "lon": [-80.0], "lat": [40.0], "kv": [[230.0]], "kind": ["station"],
                          "operators": [""], "osm_ids": [[]], "tokens": [{"XMPLSTON"}]})  # an invented station and bus-model name
    assert enrich.collect(nodes, {}, {"PJM": box(-81, 39, -79, 41)}, {"S1": "PA"}) == []
    seen = []
    monkeypatch.setattr(enrich.EV, "load_pjm_bus_model", lambda p: seen.append(str(p)) or pd.DataFrame({"station": ["XMPLSTON"], "zone": ["DOM"], "kv": [230.0]}))
    out = enrich.collect(nodes, {"pjm_bus_model": "bus.xlsx"}, {"PJM": box(-81, 39, -79, 41)}, {"S1": "PA"})
    assert seen == ["bus.xlsx"] and [(e.station, e.area, e.tier) for e in out] == [("S1", "PJM", "record")]


def test_the_enrichment_gate_checks_write_their_own_files(tmp_path):
    ties = pd.DataFrame({"pair": ["MISO/SPP"], "area_a": ["MISO"], "area_b": ["SPP"], "sub_a": ["LBA1"], "sub_b": [None], "kv": [345.0], "strong": [True],
                         "ways": ["11"], "a": ["A"], "b": ["B"]})

    class Net:
        buses = pd.DataFrame({"node": ["A", "B"]})
        branches = pd.DataFrame({"f": [0], "t": [1], "ways": ["11"]})

    dec = {"A": Decision("A", "MISO", "record", 0.9, ("r",)), "B": Decision("B", "SPP", "record", 0.9, ("r",))}
    (tmp_path / "tf.csv").write_text("XLBA,XAEC\n5,1\n7,3\n")  # an invented tie-flow file and the user's invented map
    (tmp_path / "codes.csv").write_text("code,area,sub,kind\nXLBA,MISO,LBA1,\nXAEC,AECI,,\n")
    (tmp_path / "cand.csv").write_text("osm_id,name\n11,X\n99,Y\n")
    rep = enrich.gate_checks(ties, Net(), dec, {"spp_tieflows": str(tmp_path / "tf.csv"), "spp_codes": str(tmp_path / "codes.csv"),
                                                "tie_candidates": [["mine", str(tmp_path / "cand.csv"), "osm_id"]]}, tmp_path)
    assert (tmp_path / "spp_tie_flows_check.csv").exists() and (tmp_path / "seam_candidates.csv").exists()
    assert rep["seam_candidates"] == {"mine:no branch (cut or inside an island dropped)": 1, "mine:tie": 1}
    assert enrich.gate_checks(ties, Net(), dec, {}, tmp_path) == {}


# ---- the drawn ERCOT footprint --------------------------------------------------------------------------------------
INSIDE = {"Austin": (-97.74, 30.27), "Houston": (-95.37, 29.76), "Dallas": (-96.80, 32.78), "San Antonio": (-98.49, 29.42),
          "Midland": (-102.08, 32.00), "Odessa": (-102.37, 31.85), "Lubbock": (-101.85, 33.58), "Tyler": (-95.30, 32.35),
          "Corpus Christi": (-97.40, 27.80), "Brownsville": (-97.50, 25.90), "Wichita Falls": (-98.49, 33.91)}
OUTSIDE = {"Amarillo": (-101.83, 35.22), "El Paso": (-106.44, 31.76), "Beaumont": (-94.10, 30.08), "Texarkana": (-94.05, 33.43),
           "Shreveport": (-93.75, 32.50), "Longview": (-94.74, 32.50), "Oklahoma City": (-97.52, 35.47), "Albuquerque": (-106.65, 35.08)}


def test_the_ercot_footprint_is_one_valid_polygon_round_texas_cities():
    poly = east.ercot_polygon()
    assert poly.geom_type == "Polygon" and poly.is_valid
    for city, (x, y) in INSIDE.items():
        assert shapely.contains_xy(poly, x, y), f"{city} should be inside ERCOT's drawn footprint"
    for city, (x, y) in OUTSIDE.items():
        assert not shapely.contains_xy(poly, x, y), f"{city} should be outside ERCOT's drawn footprint"


def test_the_ercot_ties_sit_on_the_footprints_edge():
    poly = east.ercot_polygon()
    for tie in (t for t in east.DC_TIES if "ERCOT" in t.between):
        assert poly.exterior.distance(shapely.Point(tie.lon, tie.lat)) < 0.05, tie.name


def test_build_core_cuts_ercot_by_its_footprint(monkeypatch, tmp_path):
    """`build_core` adds the footprint's cut to the region's default cuts; no ERCOT file is read."""
    seen = {}

    class Ext:
        substations = pd.DataFrame({"osm_id": [1], "name": ["Some Substation"]})

    monkeypatch.setattr(east, "extract", lambda *a, **k: Ext())
    monkeypatch.setattr(east, "open_source", lambda s: s)

    def fake_build(ext, cfg, log=print):
        seen["cuts"] = [c.name for c in cfg.cuts]
        return type("N", (), {"report": {"cut": {"ercot_region": 7}}})()

    monkeypatch.setattr(east, "build_network", fake_build)
    logs = []
    east.build_core("x.gpkg", tmp_path, log=logs.append)
    assert seen["cuts"][-1] == "ercot_region" and "outside_region" in seen["cuts"]
    assert any("ERCOT region cut: 7 ways" in s for s in logs)


# ---- the run report -------------------------------------------------------------------------------------------------
def test_a_core_only_run_reports_an_empty_enrichment(monkeypatch, tmp_path):
    class Net:
        report = {"cut": {"ercot_region": 3}}

    monkeypatch.setattr(east, "build_core", lambda *a, **k: (Net(), None, None))
    monkeypatch.setattr(east, "write_core", lambda net, out: None)
    rep = east_build.run({"gpkg": "x.gpkg"}, tmp_path, ("core",), log=lambda *_: None)
    saved = json.loads((tmp_path / "run_report.json").read_text())
    assert rep["enriched"] == [] and saved["enriched"] == [] and saved["ercot_ways_cut"] == 3
    rep = east_build.run({"gpkg": "x.gpkg"}, tmp_path, ("core",), enrich={"spp_tieflows": "t.csv"}, log=lambda *_: None)
    assert json.loads((tmp_path / "run_report.json").read_text())["enriched"] == ["spp_tieflows"]
    # the report names each input by file name and year only, never its folder, and says no table was replaced
    rep = east_build.run({"gpkg": str(tmp_path / "in" / "power.gpkg"), "eia860": str(tmp_path / "in" / "eia8602025.zip")},
                         tmp_path, ("core",), log=lambda *_: None)
    saved = json.loads((tmp_path / "run_report.json").read_text())
    assert saved["inputs"] == {"gpkg": {"file": "power.gpkg", "vintage": None}, "eia860": {"file": "eia8602025.zip", "vintage": "2025"}}
    assert saved["replaced"] == [] and str(tmp_path) not in json.dumps(saved["inputs"])


def test_a_table_taken_from_the_user_is_recorded_as_replaced(tmp_path):
    packaged = east_build.packaged_operator_rules()
    assert east_build.replaced_tables({"operator_rules": str(packaged)}) == []  # the package's own table, named
    mine = tmp_path / "rules.csv"
    mine.write_text(packaged.read_text().replace("CPLE", "XMPL", 1))
    assert east_build.replaced_tables({"operator_rules": str(mine)}) == ["operator_rules"]
    assert east_build.replaced_tables({"footprints": "f.geojson", "keep_converters": [1]}) == ["footprints", "keep_converters"]
    assert east_build.replaced_tables({"keep_converters": []}) == []


def test_footprints_are_read_or_built_once_and_written(monkeypatch, tmp_path):
    """`run` takes its polygons from the footprints module (a cached file when the inputs name one)."""
    import sys
    import types

    calls = []
    fp = types.ModuleType("chatlmp_markets.network.footprints")
    fp.build = lambda eia861, gaz, areas: calls.append(("build", tuple(areas))) or {a: box(0, 0, 1, 1) for a in areas}
    fp.read_geojson = lambda p: calls.append(("read", str(p))) or {"PJM": box(0, 0, 1, 1)}
    fp.write_geojson = lambda polys, p: p.write_text(json.dumps(sorted(polys)))
    monkeypatch.setitem(sys.modules, "chatlmp_markets.network.footprints", fp)
    import chatlmp_markets.network as pkg

    monkeypatch.setattr(pkg, "footprints", fp, raising=False)
    polys = east_build.footprint_polygons({"gpkg": "x", "eia861": "e.zip", "census_counties": "g.zip"}, tmp_path, log=lambda *_: None)
    assert calls == [("build", east_build.FOOTPRINT_AREAS)] and set(polys) == set(east_build.FOOTPRINT_AREAS)
    assert json.loads((tmp_path / "assignment" / "footprints.geojson").read_text()) == sorted(east_build.FOOTPRINT_AREAS)
    calls.clear()
    polys = east_build.footprint_polygons({"gpkg": "x", "footprints": "cached.geojson"}, tmp_path, log=lambda *_: None)
    assert calls == [("read", "cached.geojson")] and list(polys) == ["PJM"]
