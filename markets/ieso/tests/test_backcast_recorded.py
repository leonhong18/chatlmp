"""The ladder on your own files: each rung is a scored test, skipped with its reason until IESO files are in the files
folder.

Point `$CHATLMP_IESO_FILES` at a folder of IESO report files you downloaded (or import them with `chatlmp ieso import`).
Hard bars must pass; report-only targets are printed, not asserted. Nothing here fetches, and nothing read is kept.
"""
from __future__ import annotations

import pytest

from chatlmp_ieso.backcast.e2 import RungRefused
from chatlmp_ieso.backcast.run import SOURCES, run
from chatlmp_ieso.data.market_data import FILES_ENV, FUNDAMENTAL_ENV, IesoData

REASON = f"no IESO files: ${FILES_ENV} is unset and the default files folder is empty (import your own downloads)"


@pytest.fixture(scope="module")
def recorded():
    data = IesoData()
    if not data.price_days():
        pytest.skip(f"rung needs recorded data: {REASON}")
    return data


@pytest.mark.parametrize("source", SOURCES)
def test_e0_on_recorded_days(recorded, source):
    r = run("E0", recorded, source=source)
    if not r.days:
        pytest.skip(f"E0 {source}: no recorded {source} files ({r.without})")
    assert r.board.ok, r.board.bars


@pytest.mark.parametrize("source", ["da_lmp", "rt_lmp"])
def test_e1_on_recorded_days(recorded, source):
    r = run("E1", recorded, source=source)
    if not r.days:
        pytest.skip(f"E1 {source}: shadow prices are not recorded yet ({r.without})")
    assert r.board.ok, r.board.bars
    print(f"report-only {source}: {r.report_only}")


def test_e2_on_recorded_days(recorded):
    """Report-only until measured: a recorded day is scored against the published reference price, never held to a bar."""
    if recorded.fundamental is None:
        pytest.skip(f"rung E2 needs its inputs in ${FUNDAMENTAL_ENV} (the fleet and fuel-price decision)")
    try:
        r = run("E2", recorded)
    except RungRefused as e:
        pytest.fail(f"E2 cannot read its inputs: {e}")
    if not r.days:
        pytest.skip(f"no recorded day has every E2 input ({r.without})")
    print(f"report-only E2: {r.report_only}")
