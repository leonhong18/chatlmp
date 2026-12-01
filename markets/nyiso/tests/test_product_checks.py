"""Product-level behaviour, each held on synthetic data: the archive's cache follows a file replaced in place, E0's
unconstrained check exempts proxy buses, and DNI rows carry no sign for E1. The Markets-view items are in `tests/test_ui_nyiso.py` and `tests/test_agent_ops.py`."""
from __future__ import annotations

import csv
import datetime as dt
import io
import os
import shutil

import pandas as pd
import pytest
from chatlmp_markets.backcast import check_e0, e0_spec
from chatlmp_markets.data import unread
from conftest import ENV  # noqa: F401  (the sandbox is set before the core imports)

from chatlmp_nyiso import market as mk
from chatlmp_nyiso.backcast import archive as arc
from chatlmp_nyiso.backcast import ladder as L
from chatlmp_nyiso.backcast import provider as prov
from chatlmp_nyiso.backcast import run as R
from fixtures import backcast_world as W

DAY = dt.date(2026, 11, 5)
PRODUCT = "dam-constraints"
NAME = "20261105DAMLimitingConstraints.csv"
HEADER = '"Time Stamp","Time Zone","Limiting Facility","Facility PTID","Contingency","Constraint Cost($)"\n'
CONGESTION = "Marginal Cost Congestion ($/MWHr)"


@pytest.fixture(scope="module")
def world(tmp_path_factory):
    return W.build(tmp_path_factory.mktemp("nyiso-archive"))


def write(root, cost: str):
    folder = root / PRODUCT / DAY.isoformat()
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / NAME
    path.write_text(HEADER + f"11/05/2026 08:00,EST,SYNTHA 138 SYNTHB 138 1,1990002, BASE CASE,{cost}\n")
    return path


def test_an_unchanged_file_is_parsed_once(tmp_path):
    path = write(tmp_path, "-1.00")
    assert arc._read(PRODUCT, path) is arc._read(PRODUCT, path)


def test_a_file_replaced_with_a_new_size_is_read_again(tmp_path):
    a = arc.Archive(tmp_path)
    write(tmp_path, "-1.00")
    assert a.table(PRODUCT, DAY).records[0].posted_cost == -1.0
    write(tmp_path, "-22.50")
    assert a.table(PRODUCT, DAY).records[0].posted_cost == -22.5


def test_a_file_replaced_with_the_same_size_is_read_again_by_its_mtime(tmp_path):
    a = arc.Archive(tmp_path)
    path = write(tmp_path, "-1.00")
    assert a.table(PRODUCT, DAY).records[0].posted_cost == -1.0
    before = path.stat().st_mtime_ns
    write(tmp_path, "-2.00")
    os.utime(path, ns=(before + 1_000_000_000, before + 1_000_000_000))
    assert a.table(PRODUCT, DAY).records[0].posted_cost == -2.0


# ---- E0: proxy buses in unconstrained hours ------------------------------------------------------------------------------
def test_the_e0_rung_exempts_proxy_buses_for_every_source():
    rung = next(r for r in mk.MARKET.ladder if r.id == "E0")
    assert tuple(rung.config["unconstrained_exempt"]) == ("proxy",)
    for source in R.rung_config("E0")["sources"]:
        assert e0_spec(mk.MARKET, source["source"]).unconstrained_exempt == ("proxy",)


def _with_congested_row(world, location: str):
    """The day's generator rows plus one row at `location` carrying congestion in an hour no constraint is listed for."""
    data = prov.NyisoData(world.root)
    day = W.DAYS[0]
    frame = data.prices(day, L.PRIMARY_SOURCE).frame
    listed = set(data.constraints(day).frame.interval_end)
    free = [t for t in pd.unique(frame.interval_end) if t not in listed]
    assert free, "the synthetic day needs an hour with no binding constraint"
    extra = frame[frame.interval_end == free[0]].iloc[[0]].copy()
    extra["location"] = location
    extra[CONGESTION] = -0.5  # posted −γC: γC is +0.5
    extra[L.PRICE_COLUMN] = extra[L.PRICE_COLUMN] + 0.5
    return R._day_market(day), pd.concat([frame, extra], ignore_index=True), free


def test_a_proxy_bus_with_congestion_in_an_unconstrained_hour_passes_and_is_counted(world):
    proxy = next(l.id for l in mk.MARKET.locations if l.kind == "proxy")
    m, frame, free = _with_congested_row(world, proxy)
    rep = check_e0(m, e0_spec(mk.MARKET, L.PRIMARY_SOURCE), frame, unconstrained=free)
    assert rep.ok, rep.reasons
    assert rep.unconstrained.exempt >= 1 and any("exempt" in n for n in rep.notes)


def test_the_exemption_is_only_for_proxy_buses(world):
    bus = next(l.id for l in mk.MARKET.locations if l.kind != "proxy")
    m, frame, free = _with_congested_row(world, bus)
    rep = check_e0(m, e0_spec(mk.MARKET, L.PRIMARY_SOURCE), frame, unconstrained=free)
    assert not rep.ok and any("unconstrained" in r for r in rep.reasons)


# ---- DNI rows ------------------------------------------------------------------------------------------------------------
def test_the_provider_marks_a_dni_row_as_having_no_sign(tmp_path):
    folder = tmp_path / PRODUCT / DAY.isoformat()
    folder.mkdir(parents=True)
    (folder / NAME).write_text(HEADER + "11/05/2026 07:00,EST,SYNTH ACTIVE DNI,1990003,ACTIVE DNI,0.47\n"
                                        "11/05/2026 08:00,EST,SYNTHA 138 SYNTHB 138 1,1990002, BASE CASE,-0.08\n")
    frame = unread(prov.NyisoData(tmp_path).constraints(DAY))[0]
    assert frame.set_index("shadow_price").sign_bearing.to_dict() == {0.47: False, -0.08: True}


def test_e1_leaves_out_a_dni_row_whose_posted_cost_is_positive(world, tmp_path):
    root = tmp_path / "archive"
    shutil.copytree(world.root, root)
    day = W.DAYS[0]
    path = next((root / PRODUCT / day.isoformat()).iterdir())
    text = path.read_text()
    first = next(csv.reader(io.StringIO(text.splitlines()[1])))
    with path.open("a", newline="") as f:
        f.write(f"{first[0]},{first[1]},SYNTH ACTIVE DNI,1990003,ACTIVE DNI,0.47\n")

    rep = R.run("E1", root=root, days=[day])
    e1 = rep["reports"][(L.PRIMARY_SOURCE, day.isoformat())]
    assert not any("negative canonical shadow" in r for r in e1.reasons), e1.reasons
    assert any("left out" in n and "ACTIVE DNI" in n for n in e1.notes), e1.notes
    assert any("DNI row(s) left out" in n for n in rep["scoreboard"].notes)
