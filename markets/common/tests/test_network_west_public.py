"""The Western build on public inputs only: the inputs file, the EIA zips, the footprints, and CAISO's files as a local
enrichment that a public build never reads (synthetic fixtures only: `tests/fixtures/west_small.py`)."""
from __future__ import annotations

import importlib
import json
from pathlib import Path

import pandas as pd
import pytest
import shapely
from shapely.geometry import box

from chatlmp_markets.network.west import Ring, SliceSpec
from chatlmp_markets.network.west.assign import rings_from
from chatlmp_markets.network.west.build import Sources, footprint_polygons, load_enrich, load_inputs, run
from chatlmp_markets.network.west.evidence import eia860_plants, eia861_utilities

from fixtures import west_small as W

# the modules, not the package's same-named `build` function
build_mod = importlib.import_module("chatlmp_markets.network.west.build")
cli = importlib.import_module("chatlmp_markets.network.west.__main__")
PUBLIC = {"gpkg": "osm/na-power.gpkg", "eia860": "eia/eia8602025.zip", "eia861": "eia/f8612025.zip",
          "eia930": ["eia/EIA930_INTERCHANGE_2026_Jul_Dec.csv"], "census_counties": "census/counties.zip"}
SPEC = SliceSpec("t", frozenset({"CISO"}), (Ring(99, 230.0),))


def _yaml(path: Path, d: dict) -> Path:
    import yaml

    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(yaml.safe_dump(d))
    return path


def _quiet(*a) -> None:
    pass


# --------------------------------------------------------------------------------------------------- the inputs file
@pytest.mark.parametrize("key", ["caiso_constraints", "caiso_nodes", "polygons"])
def test_load_inputs_refuses_iso_files_and_other_polygons(tmp_path, key):
    p = _yaml(tmp_path / "inputs.yaml", {**PUBLIC, key: "x.csv"})
    with pytest.raises(ValueError, match=rf"{key}.*--enrich"):
        load_inputs(p)


def test_a_public_inputs_file_loads_relative_to_its_folder(tmp_path):
    p = _yaml(tmp_path / "cfg" / "inputs.yaml", {**PUBLIC, "eia930": "eia/one.csv", "footprints": "/abs/footprints.geojson"})
    s = load_inputs(p)
    base = (tmp_path / "cfg").resolve()
    assert s == Sources(gpkg=str(base / "osm/na-power.gpkg"), eia860=str(base / "eia/eia8602025.zip"), eia861=str(base / "eia/f8612025.zip"),
                       eia930=[str(base / "eia/one.csv")], census_counties=str(base / "census/counties.zip"), footprints="/abs/footprints.geojson")
    assert load_inputs(_yaml(tmp_path / "b.yaml", PUBLIC)).footprints is None
    with pytest.raises(ValueError, match="missing census_counties"):
        load_inputs(_yaml(tmp_path / "c.yaml", {k: v for k, v in PUBLIC.items() if k != "census_counties"}))


def test_load_enrich_takes_only_the_caiso_files(tmp_path):
    e = load_enrich(_yaml(tmp_path / "local" / "enrich.yaml", {"caiso_nodes": "nodes.zip"}))
    assert e == {"caiso_nodes": str((tmp_path / "local").resolve() / "nodes.zip")}
    with pytest.raises(ValueError, match="gpkg is not an enrichment"):
        load_enrich(_yaml(tmp_path / "bad.yaml", {"caiso_nodes": "n.zip", "gpkg": "x"}))


def test_the_cli_reads_both_files(tmp_path, monkeypatch):
    seen = {}

    def fake_build(sources, out, *, enrich=None, refresh=False):
        seen.update(sources=sources, out=out, enrich=enrich, refresh=refresh)
        return {"enriched": sorted(enrich or {}), "tie_status": {}, "assignment": {"by_tier": {}}}

    monkeypatch.setattr(cli, "build", fake_build)
    inputs = _yaml(tmp_path / "inputs.yaml", PUBLIC)
    assert cli.main(["build", "--inputs", str(inputs), "--out", str(tmp_path / "out")]) == 0
    assert seen["enrich"] is None and seen["sources"].eia861.endswith("f8612025.zip")
    local = _yaml(tmp_path / "local.yaml", {"caiso_constraints": "c.zip"})
    cli.main(["build", "--inputs", str(inputs), "--enrich", str(local), "--out", str(tmp_path / "out"), "--refresh"])
    assert list(seen["enrich"]) == ["caiso_constraints"] and seen["refresh"]


# ---------------------------------------------------------------------------------------------------- EIA's own zips
def test_the_eia_readers_take_the_annual_zips(tmp_path):
    W.write_sources(tmp_path)
    assert eia860_plants(tmp_path / "eia860.zip").equals(eia860_plants(tmp_path / "plant.xlsx"))
    u = eia861_utilities(tmp_path / "f861.zip")
    assert u.equals(eia861_utilities(tmp_path / "sales.xlsx")) and "Decoy Co" not in set(u.utility)  # not the customer-sited sheet
    with pytest.raises(ValueError, match="Plant_Y"):
        eia860_plants(tmp_path / "f861.zip")


# ------------------------------------------------------------------------------------------------------ footprints
def test_footprints_are_drawn_once_then_read_from_the_cache(tmp_path, monkeypatch):
    fp = W.install_footprints(monkeypatch, {"CISO": W.CISO_FOOTPRINT, "PACW": box(-124.0, 42.0, -121.0, 46.0), "SRP": box(-112.0, 33.0, -111.0, 34.0)})
    src = W.write_sources(tmp_path / "src")
    src.footprints = str(tmp_path / "cache" / "footprints.geojson")
    got = footprint_polygons(src, tmp_path / "out", log=_quiet)
    assert set(got) == {"CISO", "PACW"} and len(fp.calls) == 1  # only the areas the build reads
    assert set(fp.read_geojson(tmp_path / "out" / "footprints.geojson")) == {"CISO", "PACW"}
    assert Path(src.footprints).is_file()
    again = footprint_polygons(src, None, log=_quiet)
    assert len(fp.calls) == 1 and again["CISO"].equals(W.CISO_FOOTPRINT)
    src.footprints, src.eia861 = None, str(tmp_path / "src" / "sales.xlsx")
    with pytest.raises(ValueError, match="EIA-861's zip"):
        footprint_polygons(src, None, log=_quiet)


def test_rings_from_footprints_skips_empty_ones():
    r = rings_from({"CISO": W.CISO_FOOTPRINT, "PACE": shapely.Polygon()})
    assert list(r) == ["CISO"] and len(r["CISO"]) == 1 and r["CISO"][0].shape[1] == 2


# ------------------------------------------------------------------------------------------- a public build, enriched or not
def _forbid_caiso(monkeypatch):
    def refuse(*a, **k):
        raise AssertionError("a public build read a CAISO file")

    for name in ("_read_column", "caiso_constraint_records", "caiso_pnode_records", "transfer_pairs"):
        monkeypatch.setattr(build_mod, name, refuse)


def test_a_public_run_reads_no_caiso_file(tmp_path, monkeypatch):
    W.install_footprints(monkeypatch)
    _forbid_caiso(monkeypatch)
    out = tmp_path / "out"
    r = run(W.extract_frames(), W.write_sources(tmp_path / "src"), out, specs=(SPEC,), cfg_overrides={"polygon": W.POLY}, log=_quiet)
    assert r["enriched"] == [] and json.loads((out / "report.json").read_text())["enriched"] == []
    assert json.loads((out / "slices" / "t" / "report.json").read_text())["enriched"] == []
    assert not any(s.startswith("caiso") for s in r["assignment"]["records_by_source"])
    a = pd.read_csv(out / "assignment.csv")
    assert {"station", "area", "tier"} <= set(a.columns) and not a.sources.fillna("").str.contains("caiso").any()
    assert pd.read_csv(out / "tie_check.csv").weim_path.isna().all()
    # the report names the inputs by file name only and says no table was replaced; footprints read from a named file
    # that already exists are a replaced table (the packer refuses that build)
    assert r["replaced"] == [] and set(r["inputs"]) >= {"gpkg", "eia860", "eia861", "census_counties"}
    assert str(tmp_path) not in json.dumps(r["inputs"])
    src = W.write_sources(tmp_path / "src3")
    src.footprints = str(tmp_path / "mine.geojson")
    W.install_footprints(monkeypatch)
    first = run(W.extract_frames(), src, tmp_path / "out3", specs=(SPEC,), cfg_overrides={"polygon": W.POLY}, log=_quiet)
    assert first["replaced"] == []  # drawn from EIA-861 and written to the named file
    again = run(W.extract_frames(), src, tmp_path / "out4", specs=(SPEC,), cfg_overrides={"polygon": W.POLY}, log=_quiet)
    assert again["replaced"] == ["footprints"]  # read from that file this time
    with pytest.raises(ValueError, match="polygons is not an enrichment"):
        run(W.extract_frames(), W.write_sources(tmp_path / "src2"), tmp_path / "out2", enrich={"polygons": "x"}, log=_quiet)


@pytest.mark.parametrize("keys", [("caiso_constraints", "caiso_nodes"), ("caiso_nodes",)])
def test_an_enriched_run_records_the_keys_it_used(tmp_path, monkeypatch, keys):
    W.install_footprints(monkeypatch)
    files = W.write_enrichment(tmp_path / "local")
    out = tmp_path / "out"
    r = run(W.extract_frames(), W.write_sources(tmp_path / "src"), out, enrich={k: files[k] for k in keys}, specs=(SPEC,),
            cfg_overrides={"polygon": W.POLY}, log=_quiet)
    assert r["enriched"] == list(keys) and json.loads((out / "report.json").read_text())["enriched"] == list(keys)
    assert json.loads((out / "slices" / "t" / "report.json").read_text())["enriched"] == list(keys)
    assert any(s.startswith("caiso") for s in r["assignment"]["records_by_source"])
    assert pd.read_csv(out / "tie_check.csv").weim_path.notna().all()
