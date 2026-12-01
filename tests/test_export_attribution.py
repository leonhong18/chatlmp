"""A case derived from OpenStreetMap carries the map data's attribution into every file it is exported as (RAW,
MATPOWER, PyPSA netCDF): docs/osm-region.md says what is built from OSM carries the ODbL's attribution, and the map
credit was only on the basemap source, so an exported physical case was shared with nothing saying where it came from.
A case not derived from OSM gets no such line."""
import numpy as np
import pytest

from chatlmp.agent.commands import discovery as D
from chatlmp.importers.psse_write import write_raw
from chatlmp.osm_region import ATTRIBUTION, to_case

from test_osm_region import cfg, frames, net_of, way, yard


@pytest.fixture(scope="module")
def osm_case():
    lines, subs = [way(1, [(0, 0), (20, 0)])], [yard(100, 0, 0), yard(101, 20, 0)]
    net = net_of(lines, subs)
    ext = frames(lines, subs)
    ext.plants["output_mw"] = None
    return to_case(net, cfg(), ext)


def test_a_case_built_from_osm_names_its_attribution(osm_case):
    assert "OpenStreetMap" in ATTRIBUTION and "ODbL" in ATTRIBUTION
    assert osm_case.meta["attribution"] == ATTRIBUTION
    assert "OpenStreetMap" in osm_case.meta["terms"]


def test_every_export_format_carries_it(osm_case, tmp_path):
    text = D.attribution(osm_case)
    assert text == ATTRIBUTION
    assert ATTRIBUTION in write_raw(osm_case, note=text).splitlines()[1]
    assert f"% {ATTRIBUTION}" in D._write_m(osm_case, note=text).splitlines()[:4]


def test_a_case_notice_rides_in_both_text_formats_and_the_case_reads_back_the_same(ieee118, tmp_path):
    """A case's notice (cases/__init__.py) travels into a RAW or MATPOWER export as a line every reader skips: RAW's
    second heading line, MATPOWER `%` comments (a long one wrapped over several). Text that looks like data (a Q, a
    slash, quotes, brackets, `=` and `;`) changes nothing the readers take from the file."""
    from chatlmp.importers.psse import read_raw
    from chatlmp.model.matpower import parse_matpower

    text = "Q / Test notice: a made-up line, 'quoted' and \"double\"; [brackets] = 1 % of mpc.bus = [ 1 ];"
    raw = write_raw(ieee118, notice=text)
    assert raw.splitlines()[2] == f"Notice: {text}"
    (tmp_path / "with.raw").write_text(raw)
    (tmp_path / "without.raw").write_text(write_raw(ieee118))
    a, b = read_raw(tmp_path / "with.raw")[0], read_raw(tmp_path / "without.raw")[0]
    for name in ("bus", "gen", "branch"):
        assert np.array_equal(getattr(a, name), getattr(b, name)), name
    long = " ".join([text] * 4)
    m = D._write_m(ieee118, notice=long)
    lines = [x[2:] for x in m.splitlines() if x.startswith("% ")]
    assert len(lines) > 1 and lines[0].startswith("Notice: Q / Test") and " ".join(lines) == f"Notice: {long}"
    (tmp_path / "with.m").write_text(m)
    (tmp_path / "without.m").write_text(D._write_m(ieee118))
    p, q = parse_matpower(tmp_path / "with.m"), parse_matpower(tmp_path / "without.m")
    assert p.keys() == q.keys()
    for name in ("bus", "gen", "branch", "gencost"):
        if name in p:
            assert np.array_equal(p[name], q[name]), name


def test_a_case_whose_terms_credit_openstreetmap_counts_as_osm_derived(ieee118):
    c = ieee118.copy()
    c.meta = {**c.meta, "terms": "Topology © OpenStreetMap contributors (ODbL 1.0); generators public records"}
    assert "OpenStreetMap" in D.attribution(c)
    assert D.attribution(ieee118) is None


def test_a_pypsa_export_carries_it_in_the_networks_metadata(ieee118, tmp_path, monkeypatch):
    import json

    import xarray as xr

    from chatlmp.agent.ops import run_op

    monkeypatch.setattr(D, "attribution", lambda case: ATTRIBUTION)  # IEEE 118 standing in for an OSM-derived case
    out = run_op("cases.export", {"case": "ieee118", "to": "pypsa", "path": str(tmp_path / "x.nc")})
    assert out["attribution"] == ATTRIBUTION
    with xr.open_dataset(tmp_path / "x.nc") as ds:
        assert json.loads(ds.attrs["meta"])["attribution"] == ATTRIBUTION


def test_the_export_command_writes_the_line_only_for_an_osm_derived_case(ieee118, tmp_path):
    from chatlmp.agent.ops import run_op

    for to, name in (("raw", "x.raw"), ("m", "x.m")):
        out = run_op("cases.export", {"case": "ieee118", "to": to, "path": str(tmp_path / name)})
        assert "attribution" not in out or out["attribution"] is None
        assert "OpenStreetMap" not in (tmp_path / name).read_text()
    assert np.isfinite(ieee118.bus).all()
