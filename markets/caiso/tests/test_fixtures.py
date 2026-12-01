"""The synthetic OASIS fixtures: reproducible from their generator, and every one parses with its adapter."""
from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest

from chatlmp_caiso.data import NoData, OasisError, oasis
from chatlmp_caiso.data import bids, capacity, constraints, forecasts, interchange, lmp, outages, registry, reserves
from oasis_fixtures import FIXTURES, build, folders

# fixture folder fragment -> (adapter, records)
EXPECT = {
    "DAM_LMP_GRP": (lmp.parse, 3 * 25),
    "20260308_20260308_PRC_LMP_DAM": (lmp.parse, 23),
    "20261001_20261001_PRC_LMP_DAM": (lmp.parse, 24),
    "PRC_RTPD_LMP": (lmp.parse, 25 * 4),
    "PRC_INTVL_LMP": (lmp.parse, 23 * 12),
    "DAM_CAP_PRC_GRP": (capacity.parse, 2 * 4 * 25),
    "PRC_NOMOGRAM": (constraints.parse, None),
    "PRC_AS_DAM": (reserves.parse, 4 * 24),
    "SLD_FCST": (forecasts.parse, 2 * 23),
    "ENE_EIM_TRANSFER": (interchange.parse, 24),
    "TRNS_OUTAGE": (outages.parse, 3),
    "PUB_DAM_GRP": (bids.parse, 2 * 3 * 4),
    "ATL_APNODE": (registry.parse, 7),
}
ERRORS = {"20140115_20140115_PRC_LMP_DAM": 1000, "PUB_BID_DAM_20261101": 1001}


def test_the_generator_reproduces_the_committed_fixtures(tmp_path):
    spec = importlib.util.spec_from_file_location("make_oasis", FIXTURES.parent / "make_oasis.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    mod.main(tmp_path / "oasis")
    made = {p.relative_to(tmp_path / "oasis"): p.read_bytes() for p in (tmp_path / "oasis").rglob("*") if p.is_file()}
    have = {p.relative_to(FIXTURES): p.read_bytes() for p in FIXTURES.rglob("*") if p.is_file()}
    assert made.keys() == have.keys()
    assert [k for k in made if made[k] != have[k]] == []


def test_the_fixtures_carry_the_invented_mark():
    """Every fixture is the generator's, with invented values, and the folder says so."""
    assert "None of them is a real OASIS download" in (FIXTURES / "SYNTHETIC").read_text()


def test_every_fixture_is_covered():
    names = [f.name for f in folders()]
    for n in names:
        hits = [k for k in (*EXPECT, *ERRORS) if k in n]
        assert len(hits) == 1, (n, hits)


@pytest.mark.parametrize("fragment", list(EXPECT))
def test_every_fixture_parses_cleanly(fragment, tmp_path):
    parse, n = EXPECT[fragment]
    (folder,) = [f for f in folders() if fragment in f.name]
    res = parse(build(folder, tmp_path))
    assert res.ok, [str(i) for i in res.issues]
    assert res.records and (n is None or len(res.records) == n)
    from chatlmp_caiso.files import TERMS_CODE
    assert res.terms_code == TERMS_CODE
    for r in res.records:
        end = getattr(r, "interval_end", None) or getattr(r, "end", None)
        if end is not None:
            assert end.tzinfo is not None and end.utcoffset().total_seconds() == 0


@pytest.mark.parametrize("fragment,code", list(ERRORS.items()))
def test_error_fixtures_raise_the_oasis_error(fragment, code, tmp_path):
    z = build(fragment, tmp_path)
    with pytest.raises(OasisError) as e:
        oasis.members(z)
    assert e.value.code == code
    assert isinstance(e.value, NoData) == (code == 1000)


def test_fixture_names_are_oasis_names():
    for f in folders():
        n = oasis.parse_name(f.name + ".zip")
        assert n.start <= n.end
        for m in Path(f).iterdir():
            if m.name != "INVALID_REQUEST.xml":
                assert oasis.parse_name(m.name).start == n.start
