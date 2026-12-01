"""A missing or unreadable input is never scored as if it were zero or present: the result says the input is missing
(the shared rule; `backcast/e2.py`, "Missing inputs", `backcast/e0.py`, "Aggregates"; parameter values:
tests/test_params_finite.py).

Each test reproduces one fault the way it shows:
- one member of a fit group misses its figures for an hour, so the hour has no generation target;
- an aggregate the price file no longer carries;
- an aggregate recomputed over the members present, hiding a missing heavy member;
and the E2 rule market packages adopt (`E2Hour.missing`, a demand that is not a number).
"""
from __future__ import annotations

import json
import math
import subprocess
import sys
from dataclasses import replace

import pytest

from conftest import SANDBOX, sandbox_env

import inputs_world as I
import markets_world as MW
import masked_world as W
from chatlmp_markets.backcast import check_e0, e0_spec, infer_commitment
from chatlmp_markets.backcast.e2 import E2Model, E2Options
from chatlmp_markets.backcast.masked import SupplyMap, place_fleet

FX_ROOT = SANDBOX / "fixture-markets"
PLUGINS = "chatlmp_markets.plugin,fx_mkt_holes,fx_mkt_holes_masked"


def _op(*args: str, **env: str) -> dict:
    e = sandbox_env(CHATLMP_PLUGINS=PLUGINS, FX_MARKETS_ROOT=str(FX_ROOT), **env)
    p = subprocess.run([sys.executable, "-m", "chatlmp.agent.cli", *args], capture_output=True, text=True, env=e,
                       timeout=600, stdin=subprocess.DEVNULL)
    assert p.returncode == 0, f"{args}: exit {p.returncode}\n{p.stdout[:2000]}\n{p.stderr[-2000:]}"
    return json.loads(p.stdout.strip().splitlines()[-1])


# ---- an hour without its generation target --------------------------------------------------------------------------
def test_an_hour_without_its_generation_target_is_reported_and_not_scored():
    """Starts: one area of a two-area fit group publishes nothing for hour 14. Exposed by: the hour
    fitted on whatever is left (the capacity of the other area alone, or nothing), so the cheapest commitment is fewer
    units. Seen: hour 14 clears on that commitment and is scored like any other hour, with no note."""
    case = I.target_hole_case()
    src = I.TargetHoleSource(case)
    supply = SupplyMap.of(src.areas, place_fleet(case.fleet, places=src.areas), case.stack)
    inferred = infer_commitment(case.stack, src.aggregates(case.day), supply, products=src.hour(case.day, 1).products)
    assert I.TARGET_HOUR in inferred.missing, "the inference does not say which hour lost its target"
    assert any("14" in n and "generation" in n for n in inferred.notes), inferred.notes
    assert set(inferred.missing) == {I.TARGET_HOUR}

    rows = {r["hour"]: r for r in E2Model(src).run_hours("inferred", case.day, [13, I.TARGET_HOUR])}
    hole, fine = rows[I.TARGET_HOUR], rows[13]
    assert "generation" in hole["missing"] and "S" in hole["missing"]
    assert fine["missing"] == ""
    assert all(math.isnan(hole[f"lam:{a}"]) for a in ("N", "S")), "the hour is still priced, so it is still scored"
    assert math.isfinite(fine["lam:N"])


def test_the_backcast_op_says_which_hours_had_a_missing_input():
    """The product surface: `markets backcast --rung E2` names the hour and what was missing, and does not score it."""
    doc = _op("markets", "backcast", "--market", "fx_holes_masked", "--rung", "E2")
    said = " ".join(doc["reasons"])
    assert "missing" in said and "generation" in said, doc["reasons"]
    n = next(s["n"] for s in doc["scores"] if s["metric"] == "lambda:N" and s["hour_class"] == "all")
    assert n == 23


# ---- the E2 rule a market package adopts ------------------------------------------------------------------------------
class _Holes(W.LocatedSource):
    """The located case with hour 5's demand not a number and hour 6 declared missing by the source."""

    def hour(self, day, hour):
        h = super().hour(day, hour)
        if hour == 5:
            return replace(h, demand={"L": math.nan})
        if hour == 6:
            return replace(h, missing=("external flow: the interchange file has no row for HE6",))
        return h


def test_a_missing_demand_or_a_declared_missing_input_leaves_the_hour_unpriced_and_says_so():
    """The shared form of a rule two market packages adopt: an hour whose input is missing is never
    cleared as if it were zero; its row names what is missing, its prices are missing, and the day still runs."""
    model = E2Model(_Holes(W.located_case()), default_variant="fixed", variants={"fixed": E2Options()})
    rows = {r["hour"]: r for r in model.run_hours("fixed", W.located_case().day, [4, 5, 6])}
    assert rows[4]["missing"] == "" and math.isfinite(rows[4]["lam:L"])
    assert "demand" in rows[5]["missing"] and "L" in rows[5]["missing"] and math.isnan(rows[5]["lam:L"])
    assert "interchange file" in rows[6]["missing"] and math.isnan(rows[6]["lam:L"])
    for h in (5, 6):
        assert rows[h]["solve_status"] == "missing_input"
        assert math.isnan(rows[h]["generation:L"])
        assert math.isfinite(rows[h]["pub_lam:L"])  # the published value stays: it is the model's that is missing


class _OwnRow(E2Model):
    """A market's subclass with its own `_row`, as PJM's: it clears every hour it is given and writes no `missing`."""

    def _row(self, opt, day, h, stack, supply, inferred, pub):
        inp = self.source.hour(day, h)
        return {"hour": h, "solve_status": "Optimal", "supply_mode": "located", "hour_class": "normal",
                "commitment_status": "", "lam:L": 1.0, "pub_lam:L": float(inp.published_lambda["L"])}


def test_a_subclass_with_its_own_row_still_never_clears_an_hour_with_a_missing_input():
    """The rule holds in `run_hours`, before a subclass's `_row`: market packages override `_row` (PJM does)."""
    model = _OwnRow(_Holes(W.located_case()), default_variant="fixed", variants={"fixed": E2Options()})
    rows = {r["hour"]: r for r in model.run_hours("fixed", W.located_case().day, [4, 5, 6])}
    assert rows[4]["lam:L"] == 1.0 and rows[4]["missing"] == ""
    for h in (5, 6):
        assert rows[h]["solve_status"] == "missing_input" and math.isnan(rows[h]["lam:L"]) and rows[h]["missing"]


# ---- an aggregate not in the file, and one missing a member ---------------------------------------------------------
def _e0(frame):
    c = MW.case()
    return check_e0(MW.full_market(), e0_spec(MW.full_market()), frame, aggregates=c.aggregates)


def test_an_aggregate_the_file_does_not_carry_is_noted_with_its_reason():
    """Starts: the price file drops a hub. Exposed by: an `unpublished` aggregate with no note.
    Seen: E0 ok, no aggregate check, no sign."""
    f = MW.case().frame
    rep = _e0(f[f.location != I.HUB])
    res = next(a for a in rep.aggregates if a.id == I.HUB)
    assert res.status == "unpublished"
    assert any(I.HUB in n and "not checked" in n for n in rep.notes), rep.notes


def test_the_backcast_op_carries_the_note():
    doc = _op("markets", "backcast", "--market", "fx_holes", "--rung", "E0", FX_HOLES="hub")
    assert any(I.HUB in n for n in doc["notes"]), doc["notes"]
    assert not any(s["metric"] == f"aggregate:{I.HUB}" for s in doc["scores"])


def test_a_missing_member_is_not_renormalised_away():
    """Starts: the hub's heaviest member (N02, weight 0.4) is missing from the file and the published
    hub is the average of the three left. Exposed by: the recompute renormalised over the members present. Seen: the
    wrong hub passes with every member count reported as 4."""
    f = MW.case().frame
    full = next(a for a in _e0(f).aggregates if a.id == I.HUB)
    assert full.status == "ok" and full.present == 4 and full.unchecked == 0
    rep = _e0(I._member_dropped(f))
    res = next(a for a in rep.aggregates if a.id == I.HUB)
    assert res.status == "fail", res
    assert res.present == 3 and res.members == 4
    assert res.unchecked == len(MW.case().world.intervals)
    assert any(I.HUB in r and I.DROPPED in r for r in rep.reasons), rep.reasons


def test_some_intervals_missing_a_member_are_left_out_and_counted():
    f = MW.case().frame
    gone = sorted(f.interval_end.unique())[:5]
    rep = _e0(f[~((f.location == I.DROPPED) & f.interval_end.isin(gone))])
    res = next(a for a in rep.aggregates if a.id == I.HUB)
    assert res.status == "ok" and res.unchecked == 5 and res.intervals == len(MW.case().world.intervals) - 5
    assert any(I.HUB in n and "5 of" in n and I.DROPPED in n for n in rep.notes), rep.notes


def test_the_backcast_op_fails_the_hub_and_names_the_member():
    doc = _op("markets", "backcast", "--market", "fx_holes", "--rung", "E0", FX_HOLES="member")
    assert doc["ok"] is False
    assert any(I.HUB in r and I.DROPPED in r for r in doc["reasons"]), doc["reasons"]


def test_an_aggregate_may_accept_a_documented_share_of_its_members():
    """`E0Spec.aggregate_min_share` (default 1: every weighted member) lets a market whose files are known to omit
    members check the intervals that keep that share of the weight, and still counts the rest."""
    f = MW.case().frame
    spec = replace(e0_spec(MW.full_market()), aggregate_min_share=0.5)
    rep = check_e0(MW.full_market(), spec, f[f.location != "N05"], aggregates=MW.case().aggregates)
    res = next(a for a in rep.aggregates if a.id == I.HUB)
    assert res.present == 3 and res.unchecked == 0 and res.intervals == len(MW.case().world.intervals)
    with pytest.raises(ValueError, match="aggregate_min_share"):
        replace(spec, aggregate_min_share=0.0)
