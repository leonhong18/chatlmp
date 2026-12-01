"""E2 against the shapes the published `PUB_BID` files can take. Every
file here is synthetic, written in PUB_BID's exact layout through `synthetic_caiso`; the curves are invented, in shapes
a published file can take (no code, MW, price or count is taken from one), and the arithmetic of each case is in its
docstring.

**How a published curve reads.** Tariff Appendix A (Master Definition Supplement, as of 2026-05-29), "Energy Bid Curve",
p. 85: "a monotonically increasing (decreasing for Participating Load) staircase function, consisting of no more than
10 segments defined by 11 pairs of MW operating points and $/MWh". Eleven pairs for ten segments: each pair starts a
segment and the last pair closes the curve, repeating the last price at the curve's maximum.
"""
from __future__ import annotations

import json
import math
import subprocess
import sys
from datetime import date
from pathlib import Path

import pytest

import synthetic_caiso as W
from conftest import ROOT, sandbox_env

from chatlmp_caiso.backcast.provider import CaisoData

CLI = Path(sys.executable).with_name("chatlmp")

DAY = W.DAY  # 2026-10-01: PGE in the EDAM, the penalty tables in force
JULY = date(2026, 7, 15)  # before PGE joined the EDAM (2026-10-01)
G, I = "GENERATOR", "INTERTIE"
# a curve from 0 MW with a closing pair: a cheap first segment, then two near the cap
CLOSED = ((0.0, 10.0), (60.0, 990.5), (61.0, 991.0), (80.0, 991.0))
FLAT40 = ((0.0, 40.0), (200.0, 40.0))
# a merged curve: several configurations' points under one code (each restarts at a lower price), so the price falls
# three times as MW rises
MERGED = ((50.0, 20.0), (70.0, 27.0), (100.0, 20.0), (105.0, 27.0), (150.0, 20.0), (155.0, 27.0), (200.0, 20.0),
          (210.0, 27.0), (300.0, 27.0), (400.0, 27.0))
# an export bid on an intertie: the price falls as MW rises
EXPORT = ((0.0, 2.0), (80.0, 0.5), (160.0, -1.0), (240.0, -1.5), (320.0, -1.5))


def _world(day: date, ciso_mw: float, lam: float, others: float = 0.0) -> dict:
    hours = {}
    for he, _ in W.MO.hours(day):
        d = {b: (ciso_mw if b == "CISO" else others) for b in W.BAAS}
        hours[he] = {"demand": d, "total": sum(d.values()), "lam": lam, "generation": dict(d)}
    return {"day": day, "hours": hours}


def _archive(tmp_path, monkeypatch, curves, *, day=DAY, ciso_mw=50.0, lam=10.0, others=0.0, stack=()):
    """An archive whose stack is only `curves`: (resource, type, points as published, hours or None)."""
    monkeypatch.setattr(W, "RES", tuple(stack))
    W.write_market(tmp_path, _world(day, ciso_mw, lam, others),
                   extra=tuple(("910001", res, rtype, "EN", pts, hours) for res, rtype, pts, hours in curves))
    data = CaisoData(tmp_path, results=tmp_path / "results")
    return data, data.hour_model()


def _offer(model, code, hour=3, day=DAY):
    return next(o for o in model.source.masked(day).offers if o.code == f"910001:{code}" and o.hour == hour)


# ---- points are segment starts ----------------------------------------------------------------------------------
def test_a_published_curve_reads_as_segment_starts_closed_by_its_last_pair(tmp_path, monkeypatch):
    """Published (0, $10), (60, $990.50), (61, $991), (80, $991): 60 MW at $10, 1 MW at $990.50, 19 MW at $991
    (80 MW in all; the closing pair's price is the last segment's). Dropping the 0 MW point and reading each pair as a
    block ending there would give 60 MW at $990.50."""
    _, model = _archive(tmp_path, monkeypatch, [("A", G, CLOSED, None)])
    o = _offer(model, "A")
    assert o.curve.points == ((60.0, 10.0), (61.0, 990.5), (80.0, 991.0))
    assert o.curve.price(50.0) == 10.0 and o.curve.max_mw == 80.0


def test_the_mw_below_a_curves_first_point_is_priced_at_its_first_segment(tmp_path, monkeypatch):
    """A curve published from its minimum, (50, $45), (100, $50), (250, $50): 100 MW at $45, then 150 MW at $50 (the
    50 MW below the first point are at the first segment's price; PUB_BID publishes no minimum-load cost). Read as
    block ends, the MW from 50 to 100 cost $50."""
    _, model = _archive(tmp_path, monkeypatch, [("P", G, ((50.0, 45.0), (100.0, 50.0), (250.0, 50.0)), None)])
    c = _offer(model, "P").curve
    assert c.points == ((100.0, 45.0), (250.0, 50.0)) and c.price(75.0) == 45.0


def test_e2_prices_the_hour_at_the_published_first_segment(tmp_path, monkeypatch):
    """Hand-solved: 50 MW of CISO demand, other BAAs 0. Offers A as `CLOSED` (60 MW at $10 first) and B 200 MW at $40.
    A's first segment covers the demand, so MEC = $10 in every hour. Read as block ends, A's first 60 MW cost $990.50,
    B is cheaper and MEC would be $40."""
    _, model = _archive(tmp_path, monkeypatch, [("A", G, CLOSED, None), ("B", G, FLAT40, None)])
    rows = model.run_hours("all_on", DAY, list(model.hours(DAY)))
    assert {r["solve_status"] for r in rows} == {"Optimal"}
    for r in rows:
        assert r["lam:CISO"] == pytest.approx(10.0, abs=1e-6), r["hour"]
        assert r["generation:pool"] == pytest.approx(50.0, abs=1e-6)


def test_a_reserve_curve_reads_its_first_segment_price_and_its_closing_mw(tmp_path, monkeypatch):
    """Spin published (0, $3), (20, $5), (60, $5): the first segment is priced $3, the curve closes at 60 MW. E2 offers
    one price per product, the first segment's, for the curve's MW (dropping the 0 MW point would give $5)."""
    monkeypatch.setattr(W, "RES", ())
    W.write_market(tmp_path, _world(DAY, 50.0, 10.0), extra=(("910001", "R", G, "EN", FLAT40, None),
                                                             ("910001", "R", G, "SR", ((0.0, 3.0), (20.0, 5.0), (60.0, 5.0)),
                                                              None)))
    o = _offer(CaisoData(tmp_path).hour_model(), "R")
    assert dict(o.reserve) == {"spin": 3.0} and dict(o.reserve_mw) == {"spin": 60.0}


def test_the_known_answer_world_publishes_segment_starts():
    """The synthetic world's stack is written in the published shape, so its known answer tests the reading."""
    header, rows = W.bid_rows(DAY)
    first = [(float(r[22]), float(r[23])) for r in rows if r[8] == "800001" and r[2] == rows[0][2]]
    assert first == [(0.0, 20.0), (200.0, 26.0), (400.0, 26.0)]  # blocks 200 MW at $20, 200 MW at $26


# ---- a merged curve is repaired and counted, not a failed day ---------------------------------------------------
def test_a_merged_curve_is_offered_at_its_non_decreasing_envelope_and_counted(tmp_path, monkeypatch):
    """`MERGED` read as segment starts: 70 MW at $20 (from 0, its first point at 50), then segments alternating $27
    and $20 to 210 MW, then $27 to 400. Its envelope prices each MW at the highest segment price at or below it: $20 up
    to 70 MW, $27 from there to 400 (the segments at $20 from 100 to 105, 150 to 155 and 200 to 210 rise to $27).
    Hand-solved hour: 60 MW of CISO demand, B 200 MW at $40: the envelope's first 70 MW at $20 cover it, MEC = $20.
    The day must not fail on MaskedError naming this offer."""
    _, model = _archive(tmp_path, monkeypatch, [("M", G, MERGED, None), ("B", G, FLAT40, None)], ciso_mw=60.0,
                        lam=20.0)
    c = _offer(model, "M").curve
    assert not c.problems() and c.max_mw == 400.0
    assert [c.price(x) for x in (10.0, 65.0, 80.0, 102.0, 152.0, 205.0, 399.0)] == [20.0, 20.0] + [27.0] * 5
    rows = model.run_hours("all_on", DAY, list(model.hours(DAY)))
    assert all(r["lam:CISO"] == pytest.approx(20.0, abs=1e-6) for r in rows)
    assert {r["offers_repaired"] for r in rows} == {1} and {r["export_bids"] for r in rows} == {0}


def test_a_falling_generator_curve_is_repaired_like_a_merged_one(tmp_path, monkeypatch):
    """A GENERATOR curve whose price only falls: (150, $35), (200, $35), (250, $31), (450, $31). Segments: 200 MW at
    $35 (from 0), 50 MW at $35, 200 MW at $31. Envelope: $35 to 450 MW."""
    pts = ((150.0, 35.0), (200.0, 35.0), (250.0, 31.0), (450.0, 31.0))
    _, model = _archive(tmp_path, monkeypatch, [("F", G, pts, None)])
    c = _offer(model, "F").curve
    assert c.max_mw == 450.0 and {p for _, p in c.points} == {35.0}


def test_markets_backcast_runs_e2_on_a_day_with_a_merged_curve(tmp_path, monkeypatch):
    """The way an agent meets a merged curve: `markets backcast --rung E2` on a day with one. It must not return
    invalid_input naming the masked offer and pointing at the input schema."""
    _archive(tmp_path, monkeypatch, [("M", G, MERGED, None), ("B", G, FLAT40, None)], ciso_mw=60.0, lam=20.0)
    env = sandbox_env(CHATLMP_PLUGINS="chatlmp_markets.plugin,chatlmp_caiso.plugin",
                      CHATLMP_CAISO_FILES=str(tmp_path), CHATLMP_CAISO_BACKCAST=str(tmp_path / "results"))
    out = subprocess.run([str(CLI), "markets", "backcast", "--market", "caiso", "--rung", "E2", "--days", "1",
                          "--limit", "500"], capture_output=True, text=True, env=env, cwd=ROOT, timeout=240)
    assert out.returncode == 0, out.stdout[-1500:] + out.stderr[-800:]
    d = json.loads(out.stdout)
    res = d.get("result", d)
    assert res["days"] == [DAY.isoformat()], res
    by = {(r["metric"], r["hour_class"]): r for r in res["scores"]}
    assert by[("lambda:CISO", "uncongested")]["median"] == pytest.approx(0.0, abs=1e-6)


# ---- a falling intertie curve is an export bid ------------------------------------------------------------------
def test_a_falling_intertie_curve_is_an_export_bid_not_supply(tmp_path, monkeypatch):
    """`EXPORT` is willing to pay $2 for its first 80 MW, $0.50 for the next 80, down to -$1.50: a demand bid (App. A:
    an energy bid curve is increasing for supply, decreasing for demand). It is not offered as supply and is counted;
    the exports that cleared reach the plate through the published net interchange (ENE_SLRS), not through bids.
    Hand-solved hour: 50 MW of CISO demand, B 200 MW at $40, so MEC = $40 (as supply the export would have offered
    320 MW at $2 or less). The day must not fail on MaskedError naming the intertie."""
    _, model = _archive(tmp_path, monkeypatch, [("X", I, EXPORT, None), ("B", G, FLAT40, None)], lam=40.0)
    assert not [o for o in model.source.masked(DAY).offers if o.code == "910001:X"]
    rows = model.run_hours("all_on", DAY, list(model.hours(DAY)))
    assert all(r["lam:CISO"] == pytest.approx(40.0, abs=1e-6) for r in rows)
    assert {r["export_bids"] for r in rows} == {1} and {r["offers_repaired"] for r in rows} == {0}


def test_a_flat_intertie_curve_stays_supply_and_is_counted(tmp_path, monkeypatch):
    """A one-price intertie curve, (0, $30), (100, $30), may be an import or an export: PUB_BID has no direction
    field. It stays supply (100 MW at $30) and each row counts it, so a score can be read against it."""
    _, model = _archive(tmp_path, monkeypatch, [("Z", I, ((0.0, 30.0), (100.0, 30.0)), None), ("B", G, FLAT40, None)])
    assert _offer(model, "Z").curve.points == ((100.0, 30.0),)
    rows = model.run_hours("all_on", DAY, [3])
    assert rows[0]["flat_interties"] == 1 and rows[0]["export_bids"] == 0


def test_a_rising_intertie_curve_is_still_an_import_offer(tmp_path, monkeypatch):
    _, model = _archive(tmp_path, monkeypatch, [("Y", I, ((0.0, 20.0), (50.0, 25.0), (100.0, 25.0)), None)])
    assert _offer(model, "Y").curve.points == ((50.0, 20.0), (100.0, 25.0))


# ---- the areas are the day's EDAM members -----------------------------------------------------------------------
def test_before_pge_joined_its_published_demand_does_not_enter_e2(tmp_path, monkeypatch):
    """On 2026-07-15 the EDAM is CISO, PACE and PACW (`edam.member.PGE` from 2026-10-01). SLD_FCST lists PGE (it
    forecasts WEIM BAAs too): its 30 MW must not enter the aggregates the commitment inference fits, the fleet shares
    or the published prices scored, since the plate clears only the day's members."""
    _, model = _archive(tmp_path, monkeypatch, [("B", G, FLAT40, None)], day=JULY, others=30.0)
    src = model.source
    assert set(src.aggregates(JULY)["area"]) == {"CISO", "PACE", "PACW"}
    assert set(src.hour(JULY, 3).published_lambda) == {"CISO", "PACE", "PACW"}
    shares = CaisoData(tmp_path, fleet=W.fleet_rows()).hour_model().source.placement(JULY).shares
    assert set(shares) == {"CISO", "PACE", "PACW"} and math.isclose(sum(shares.values()), 1.0)


def test_from_pges_first_edam_day_its_demand_enters_e2(tmp_path, monkeypatch):
    _, model = _archive(tmp_path, monkeypatch, [("B", G, FLAT40, None)], others=30.0)
    assert set(model.source.aggregates(DAY)["area"]) == set(W.BAAS)
