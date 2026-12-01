"""Regression tests for PJM's pricing and settlement rules and its real-day failures, each a hand-solved case with the
public source it rests on (document, section, page). Synthetic inputs only; the E2 cases use the synthetic world of
`fixtures/backcast_world.py`, written into a temporary folder.

Sources (public documents; see docs/sources.md):
- OA: PJM Operating Agreement, Schedule 1 (the merged tariff, `oa.pdf`), pages as stamped in the document.
- M11: PJM Manual 11, Energy & Ancillary Services Market Operations, Rev 137, effective 2026-07-28.
- IMM 2025 SOM: Monitoring Analytics, 2025 State of the Market Report for PJM, Section 3 (Energy Market).
- IMM 2026 Q2 SOM: Monitoring Analytics, 2026 Quarterly State of the Market Report for PJM, January through June,
  Section 10 (Ancillary Services).
"""
from __future__ import annotations

import json
import shutil
import subprocess
import sys
from datetime import date
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent / "fixtures"))

import backcast_world as world  # noqa: E402
from chatlmp_markets.clearing import Curve, FastStartUnit  # noqa: E402
from chatlmp_markets.clearing.constraints import Row  # noqa: E402
from chatlmp_markets.clearing.curves import ThreePart  # noqa: E402
from chatlmp_markets.clearing.passes import Demand  # noqa: E402
from chatlmp_markets.clearing.problem import AreaSpec, Node, Offer, Problem  # noqa: E402
from chatlmp_markets.clearing.reserves import ReserveOffer, ReserveRequirement  # noqa: E402
from chatlmp_markets.clearing.runs import RunError  # noqa: E402
from chatlmp_markets.model import Resolver  # noqa: E402

from chatlmp_pjm import guidance  # noqa: E402
from chatlmp_pjm import market as pm  # noqa: E402
from chatlmp_pjm.backcast.e2 import PjmE2Model, PjmE2Source  # noqa: E402
from chatlmp_pjm.backcast.provider import ARCHIVE_ENV, RESULTS_ENV, PjmData  # noqa: E402
from chatlmp_pjm.backcast.runs import pass_graph  # noqa: E402
from chatlmp_pjm.rules import fast_start, reserves, tps  # noqa: E402
from chatlmp_pjm.tables import table  # noqa: E402

from conftest import PLUGINS, sandbox_env  # noqa: E402

DAY = date(2026, 10, 15)  # a day every current row covers


# ---- reserve price caps ---------------------------------------------------------------------------------------------
def _reserve_case(reserve_mw: float, quantities: dict[str, float]) -> Problem:
    """One node, a $20 unit of 300 MW offering `reserve_mw` of synchronized reserve at $0, 150 MW of load, and the
    market's three RTO requirements at `quantities` on PJM's own two-step curve (step 1 $850)."""
    m = pm.on_day(DAY)
    p = Problem()
    p.add_area(AreaSpec("PJM"))
    p.add_node(Node("n1", "PJM"))
    for prod in m.products:
        p.add_product(prod)
    p.add_offer(Offer("g1", "n1", Curve(((300.0, 20.0),), "block")))
    p.add_reserve_offer(ReserveOffer("g1", "synchronized", reserve_mw, 0.0))
    for r in m.requirements:
        fam, tag = r.id.split(".", 1)
        if tag == "rto" and fam in quantities:
            q = quantities[fam]
            p.add_requirement(ReserveRequirement(r.id, r.products, "min", q, reserves.demand_curve(None, DAY, q)))
    return p


DEMAND = {"bids": Demand(fixed={"n1": 150.0}), "forecast_avg": Demand(fixed={"n1": 150.0})}


@pytest.mark.parametrize("process", ["da", "rt"])
def test_reserve_prices_above_the_per_product_caps_publish_at_the_caps(process):
    """Now capped (the shared `PassGraph(mcp_caps=)`, interface v3; until then this clear was refused). All three
    RTO requirements short on step 1: each dual is $850, so the cascade gives synchronized 850 + 850 + 850 = 2,550,
    non-synchronized 850 + 850 = 1,700, secondary 850.
    The caps: synchronized "less than or equal to" the sum of two Reserve Penalty Factors, 850 + 850 = 1,700 (OA Sch.1
    §3.2.3A(d)(i)-(ii), pages 28-29, eff 2026-10-01, ER26-2446); non-synchronized at most 1.5 x 850 = 1,275
    (§3.2.3A.001(c)(i)-(ii), pages 38-39); secondary at most 850 (§3.2.3A.01(d)(i), page 43); M11 §4.4.5, page 134,
    lists the same $1,700 / $1,275 / $850. The tariff bounds the clearing price, so PJM publishes min(sum, cap):
    synchronized min(2,550, 1,700) = 1,700, non-synchronized min(1,700, 1,275) = 1,275, secondary min(850, 850) = 850.
    g1 holds its 10 MW of reserve with 150 MW of energy out of 300 MW, so its capacity is not full and the LMP is the
    $20 offer, untouched by the reserve prices."""
    graph = pass_graph(pm.on_day(DAY), process, DAY)
    da = None if process == "da" else pass_graph(pm.on_day(DAY), "da", DAY).solve(_reserve_case(10.0, {"synchronized": 50.0}), DEMAND)
    res = graph.solve(_reserve_case(10.0, {"synchronized": 100.0, "primary": 150.0, "30min": 3000.0}), DEMAND, prior=da)
    r = res.result
    assert {p: r.mcp(p, "n1") for p in ("synchronized", "nonsynchronized", "secondary")} == pytest.approx(
        {"synchronized": 1700.0, "nonsynchronized": 1275.0, "secondary": 850.0})
    assert {p: r.mcp(p, "n1", capped=False) for p in ("synchronized", "nonsynchronized")} == pytest.approx(
        {"synchronized": 2550.0, "nonsynchronized": 1700.0})
    assert res.prices()["n1"]["lmp"] == pytest.approx(20.0)


def test_a_shared_capacity_shortage_does_not_carry_the_uncapped_reserve_price_into_the_lmp():
    """Variant B: g1's 300 MW serve energy and up to 200 MW of synchronized reserve, requirements 400 / 450 /
    3,000 MW, all short. Uncapped: LMP = 20 + 2,550 = 2,570 and synchronized 2,550. The capped rule (OA Sch.1
    §3.2.3A(d)(i), page 28) holds synchronized at 1,700, so PJM's LMP would be 20 + 1,700 = 1,720; the shared cap
    applies to the published MCP only, after the solve, and leaves the LMP at 2,570, which is not PJM's price: the clear
    is still refused, naming the unit whose capacity couples the two."""
    graph = pass_graph(pm.on_day(DAY), "da", DAY)
    with pytest.raises(RunError, match=r"reserve price cap binds.*synchronized.*2,?550.*1,?700.*fill its capacity \(g1\)"):
        graph.solve(_reserve_case(200.0, {"synchronized": 400.0, "primary": 450.0, "30min": 3000.0}), DEMAND)


def test_a_unit_full_at_its_own_reserve_offer_does_not_carry_the_reserve_price_into_the_lmp():
    """g1 ($20, 300 MW) offers 150 MW of synchronized reserve, g2 ($30, 300 MW) none; 200 MW
    of load and every requirement short (1,000 / 1,000 / 3,000 MW). g1 runs 150 MW and holds its whole 150 MW offer, so
    it is full, but its award is limited by its own offer, not by the capacity it shares: g2 is marginal and the LMP is
    $30, untouched by the reserve price. So the clear publishes at the caps (synchronized min(2,550, 1,700) = 1,700,
    OA Sch.1 §3.2.3A(d)(i), page 28; non-synchronized min(1,700, 1,275) = 1,275, §3.2.3A.001(c), pages 38-39) rather than
    being refused."""
    m = pm.on_day(DAY)
    p = _reserve_case(150.0, {"synchronized": 1000.0, "primary": 1000.0, "30min": 3000.0})
    p.add_offer(Offer("g2", "n1", Curve(((300.0, 30.0),), "block")))
    demand = {"bids": Demand(fixed={"n1": 200.0}), "forecast_avg": Demand(fixed={"n1": 200.0})}
    res = pass_graph(m, "da", DAY).solve(p, demand)
    assert res.prices()["n1"]["lmp"] == pytest.approx(30.0)
    assert res.result.mcp("synchronized", "n1") == pytest.approx(1700.0)
    assert res.result.mcp("nonsynchronized", "n1") == pytest.approx(1275.0)


def test_a_reserve_price_within_the_caps_still_clears():
    """The case the refusal must not touch: only the synchronized requirement (100 MW, 10 MW offered) is short,
    so synchronized = 850 <= 1,700 (OA Sch.1 §3.2.3A(d)(i), page 28) and the clear publishes as before."""
    res = pass_graph(pm.on_day(DAY), "da", DAY).solve(_reserve_case(10.0, {"synchronized": 100.0}), DEMAND)
    assert res.ok
    assert res.result.mcp("synchronized", "n1") == pytest.approx(850.0)


# ---- penalty tables by constraint class ----------------------------------------------------------------------------
def _flowgate(cls: str, g2: float | None) -> Problem:
    """$20 unit g1 at n1, 150 MW of load at n2, line l (SF 1 on n1) limited to 100 MW; optionally g2 at n2."""
    p = Problem()
    p.add_area(AreaSpec("PJM"))
    p.add_node(Node("n1", "PJM"))
    p.add_node(Node("n2", "PJM"))
    p.add_offer(Offer("g1", "n1", Curve(((300.0, 20.0),), "block")))
    if g2 is not None:
        p.add_offer(Offer("g2", "n2", Curve(((300.0, g2),), "block")))
    p.add_row(Row("l", {"n1": 1.0}, 100.0, lower=-100.0, cls=cls, kv=500.0))
    return p


FLOW_DEMAND = {"bids": Demand(fixed={"n2": 150.0}), "forecast_avg": Demand(fixed={"n2": 150.0})}


@pytest.mark.parametrize("g2", [None, 5000.0])
def test_a_market_to_market_row_takes_the_day_ahead_penalty_pair(g2):
    """OA Sch.1 §5.6.2 (page 1, eff 2023-06-01, ER26-1099): constraints within PJM's metered boundaries,
    "including market-to-market coordinated constraints", default to $30,000 in the day-ahead dispatch run and $2,000
    in the pricing run. Hand: the pricing run violates l by 50 MW at $2,000 (a $5,000 unit at n2 costs more than the
    penalty), so n2 = 20 + 2,000 = 2,020, with or without g2. Unmapped, the row was hard: 5,000 (g2) or infeasible."""
    res = pass_graph(pm.on_day(DAY), "da", DAY).solve(_flowgate("m2m", g2), FLOW_DEMAND, only=("da_market",))
    assert res.prices()["n2"]["total"] == pytest.approx(2020.0)


@pytest.mark.parametrize("process", ["da", "rt"])
def test_an_unclassed_network_row_is_refused_by_name(process):
    """PJM's penalty tables price the classes `internal` and `m2m` (OA Sch.1 §5.6.2, page 1); a row left at the
    engine's default class `base` matched nothing and cleared hard (5,000 at n2 with a $5,000 unit, status Optimal).
    The class must be stated, so the row is refused naming it."""
    graph = pass_graph(pm.on_day(DAY), process, DAY)
    prior = None if process == "da" else pass_graph(pm.on_day(DAY), "da", DAY).solve(_flowgate("internal", 5000.0), FLOW_DEMAND)
    with pytest.raises(RunError, match=r"'l'.*class 'base'"):
        graph.solve(_flowgate("base", 5000.0), FLOW_DEMAND, prior=prior)


# ---- the composite offer cap and amortization ---------------------------------------------------------------------------
def _fast_unit_case(blocks):
    p = Problem()
    p.add_area(AreaSpec("PJM", price_cap=3700.0))
    p.add_node(Node("PJM", "PJM"))
    p.add_offer(Offer("f", "PJM", curve=Curve.blocks(blocks), max_mw=10.0,
                      three_part=ThreePart(startup=4000.0, no_load=3000.0, min_mw=0.0)))
    unit = FastStartUnit("f", start_min=0.0, min_run_min=60.0, startup=4000.0, no_load=3000.0, eco_max=10.0)
    return p, unit


@pytest.mark.parametrize("blocks, load, price", [
    ([(10.0, 1500.0)], 5.0, 2000.0),               # the top segment: 1,500 + 300 + 200 = 2,000
    ([(5.0, 1000.0), (10.0, 1500.0)], 3.0, 1500.0),  # a lower segment carries the same adjusted adders: 1,000 + 500
])
def test_the_composite_cap_holds_the_offer_at_2000_and_trims_start_up_to_the_remainder(blocks, load, price):
    """Incremental $1,500 at economic maximum, no-load $3,000/h over 10 MW = $300, start-up $4,000 over 10 MW
    and one hour day ahead (M11 §5.2.7.2, page 155) = $400: composite 2,200. OA Sch.1 §2.4A(e)(i), day ahead (pages
    3-4, eff 2021-09-01, ER19-2722; §2.4(e)(i), page 4, eff 2021-11-01, ER21-1919, in real time) with costs not above
    the reasonably expected:
    the composite equals $2,000, made of the incremental, the no-load (the lesser of 300 and what reaches 2,000) and a
    start-up "sufficient to make the Composite Energy Offer at Economic Maximum equal to $2,000": 2,000 - 1,500 - 300
    = 200. The adders are $/MWh on every segment, so a $1,000 segment prices at 1,000 + 300 + 200 = 1,500. Dropping the
    whole start-up gave 1,800 and 1,300."""
    p, unit = _fast_unit_case(blocks)
    graph = pass_graph(pm.on_day(DAY), "da", DAY, units=(unit,))
    res = graph.backcast(p, {"bids": Demand(fixed={"PJM": load})}, {"f": 1}, provenance="fixed")
    assert res.ok, res[res.setter].status
    assert res.prices()["PJM"]["energy"] == pytest.approx(price)


def test_a_zero_minimum_run_time_amortizes_over_five_minutes():
    """M11 §2.7.1 (page 68): "If the Minimum Run Time is less than five (5) minutes, the Minimum Run Time used
    to calculate the amortized Start-Up Cost is five (5) minutes". Hand: 50 + 1,200 / (100 MW x 5/60 h) + 300 / 100 =
    50 + 144 + 3 = 197. A zero minimum run raised ZeroDivisionError."""
    assert fast_start.composite_offer(None, DAY, 50, 1200, 300, 100, 0.0) == pytest.approx(197.0)


def test_the_capped_composite_never_exceeds_2000_even_when_the_incremental_does():
    """OA Sch.1 §2.4(d) (page 3, eff 2021-11-01, ER21-1919): the marginal Incremental Energy Offer used in
    Real-time Prices "shall not exceed $2,000/megawatt-hour"; §2.4(e)(i) (page 4): the Composite Energy Offer "shall equal
    $2,000", with no-load and start-up only "to the extent" the incremental is below it. Hand: incremental 2,500,
    start-up $1,000 and no-load $1,000/h over 100 MW: both adders go to 0 and the composite is 2,000, not 2,500."""
    assert fast_start.capped(None, DAY, 2500, 1000, 1000, 100, 1.0) == pytest.approx((0.0, 0.0, 2000.0))


# ---- E2 on the synthetic world ------------------------------------------------------------------------------------------
@pytest.fixture(scope="module")
def plain(tmp_path_factory):
    root = tmp_path_factory.mktemp("pjm_world_fixes")
    return root, world.write(root)


def _given_prices(root: Path, truth, day: date, monkeypatch, tmp_path) -> dict[int, float]:
    monkeypatch.setenv(RESULTS_ENV, str(tmp_path / "res"))
    model = PjmE2Model(PjmE2Source(PjmData(root)), given=truth.on)
    return {int(r["hour"]): r["lam:PJM"] for r in model.run_hours("given", day, model.hours(day))}


def test_e2_amortizes_start_up_only_in_a_fast_start_units_first_committed_hour(plain, monkeypatch, tmp_path):
    """M11 §5.2.7.2 (page 155): day ahead "the Minimum Run Time is set to one hour. The amortized Start-Up Cost
    is included in the resource's Composite Energy Offer during the resource's Minimum Run Time. After the Minimum Run
    Time has been met the amortized Start-Up Cost is not included". In the world CT1 (M20006: $70, 120 MW, start-up
    $7,200, no-load $1,800/h) is committed HE17 to HE20 of the first day. HE17 is its first hour: 70 + 7,200/120 +
    1,800/120 = 145. HE18 (load 1,590.2 MW, committed floors 605 MW, the other units' blocks below $990 895 MW, so 90.2
    MW fall on CT1) is its second: 70 + 1,800/120 = 85. E2 priced every hour as the first: 145."""
    root, truth = plain
    lam = _given_prices(root, truth, world.DAYS[0], monkeypatch, tmp_path)
    assert lam[17] == pytest.approx(145.0)
    assert lam[18] == pytest.approx(85.0)
    assert lam[20] == pytest.approx(85.0)


# ---- reserve requirements in the sub-zone -----------------------------------------------------------------------------
def test_the_sub_zone_requirement_carries_no_reliability_adder():
    """IMM 2026 Q2 SOM §10 (page 680): "The increase in reserve requirements in effect since mid-May 2023 does
    not apply to the MAD Reserve Subzone, only to the RTO Reserve Zone." On 2026-11-07 the RTO multiplier is 1.2 (PJM
    notice, Increased Reserve Requirements). Hand, a 1,000 MW contingency: RTO synchronized 1.2 x 1,000 = 1,200, primary
    1.5 x 1,200 = 1,800; sub-zone synchronized 1,000, primary 1.5 x 1,000 = 1,500."""
    day = date(2026, 11, 7)
    res = Resolver(table(), builders=reserves.BUILDERS)
    req = {r.id: r for r in pm.on_day(day).requirements}
    got = {rid: res.value(req[rid].quantity, day, mssc_mw=1000.0)
           for rid in ("synchronized.rto", "primary.rto", "synchronized.subzone", "primary.subzone")}
    assert got == pytest.approx({"synchronized.rto": 1200.0, "primary.rto": 1800.0,
                                 "synchronized.subzone": 1000.0, "primary.subzone": 1500.0})


# ---- posted penalty overrides -----------------------------------------------------------------------------------------
def _with_override(src: Path, dst: Path, factor: float, day: date) -> None:
    shutil.copytree(src, dst)
    head = ("posted_day,constraint_name,contingency_description,default_transmission_constraint_penalty_factor,"
            "effective_day,terminate_day")
    when = f"{day.month}/{day.day}/{day.year} 12:00:00 AM"
    mon, con = world.CONSTRAINTS[0]
    (dst / "rt_default_mv_override.csv").write_text(f"{head}\r\n{when},{mon},{con},{factor:g},{when},{when}\r\n",
                                                   newline="")


def test_a_constraint_binding_at_its_posted_override_is_flagged_penalty_priced(plain, tmp_path):
    """OA Sch.1 §5.6.3 (page 2, eff 2023-06-01, ER26-1099): PJM may raise or lower a constraint's penalty
    factor and must post the change; the real-time posting is Data Miner `rt_default_mv_override`, by operating day. A
    factor of $20 is posted for ALVORIX-DORVEX 138 KV / BASE CASE on the first day. In the world that constraint's
    five-minute shadow price is 8 + 3 x (hour mod 5) from HE7, so it reaches $20 in HE9, HE14, HE19 and HE24: 4 hours x
    12 intervals = 48 rows set by the posted penalty. No other row is at a default factor ($2,000 or $1,000). Before, a
    row at a posted factor read as ordinary redispatch: 0 penalty-priced rows."""
    root, _ = plain
    edited = tmp_path / "w"
    day = world.DAYS[0]
    _with_override(root, edited, 20.0, day)
    frame = PjmData(edited).constraints(day, "rt_fivemin_hrl_lmps").frame
    assert "penalty_priced" in frame and sum(bool(v) for v in frame["penalty_priced"] if v is not None) == 48
    env = sandbox_env(CHATLMP_PLUGINS=PLUGINS, **{ARCHIVE_ENV: str(edited), RESULTS_ENV: str(tmp_path / "res")})
    p = subprocess.run([sys.executable, "-m", "chatlmp.agent.cli", "markets", "constraints", "--market", "pjm", "--day",
                        day.isoformat(), "--source", "rt_fivemin_hrl_lmps"], capture_output=True, text=True, env=env,
                       stdin=subprocess.DEVNULL, timeout=300)
    assert p.returncode == 0, (p.stdout[-2000:], p.stderr[-2000:])
    doc = json.loads(p.stdout)
    doc = doc.get("result", doc)
    assert doc["penalty_priced_rows"] == 48


# ---- the DA pricing-run penalty before 2023-06-01 --------------------------------------------------------------------
def test_the_day_ahead_pricing_penalty_is_dated_from_fast_start_pricing():
    """IMM 2025 SOM Section 3 (page 202): "Since the implementation of fast start pricing on September 1, 2021,
    PJM set the default level of the transmission constraint penalty factor in the pricing run of the day-ahead market
    at $2,000 per MWh. The default level ... in the dispatch run ... was left unchanged at $30,000 per MWh." So a day
    between 2021-09-01 and 2023-05-31 has the pair 30,000 / 2,000; the tables refused those days, and agents were told
    "from 2023-06-01"."""
    for day in (date(2021, 9, 1), date(2022, 6, 1), date(2023, 5, 31)):
        bands = {c.id: c.bands for c in pm.on_day(day).penalty_classes}
        assert bands["da_dispatch"] == ((0, 30000.0),) and bands["da_pricing"] == ((0, 2000.0),), day
    assert "2021-09-01" in guidance.STATEMENTS["penalties"] and "2023-06-01" not in guidance.STATEMENTS["penalties"]


def test_a_day_ahead_clear_in_2022_runs_through_the_pass_graph():
    """At the clear: on 2022-06-01 (before the reserve price cap rows, 2022-10-01) the day-ahead pass graph
    builds and clears an energy-only hour. Hand: the X1 flowgate (above) at the pair 30,000 / 2,000: n2 = 20 + 2,000 =
    2,020. A clear that does hold reserve requirements on such a day has no cap to check them against and is refused,
    not published uncapped."""
    day = date(2022, 6, 1)
    graph = pass_graph(pm.on_day(day), "da", day)
    res = graph.solve(_flowgate("internal", None), FLOW_DEMAND, only=("da_market",))
    assert res.prices()["n2"]["total"] == pytest.approx(2020.0)
    p = _flowgate("internal", None)
    m = pm.on_day(day)
    for prod in m.products:
        p.add_product(prod)
    p.add_offer(Offer("g9", "n2", Curve(((50.0, 30.0),), "block")))
    p.add_reserve_offer(ReserveOffer("g9", "synchronized", 10.0, 0.0))
    req = next(r for r in m.requirements if r.id == "synchronized.rto")
    p.add_requirement(ReserveRequirement(req.id, req.products, "min", 5.0))
    with pytest.raises(RunError, match="no reserve price cap"):
        graph.solve(p, FLOW_DEMAND, only=("da_market",))


# ---- the three-pivotal-supplier test ----------------------------------------------------------------------------------
def test_the_pivotal_test_fails_a_supplier_that_leaves_exactly_the_requirement():
    """OA Sch.1 §3.2.2A.1(b)(iii) (page 8, eff 2026-10-01, ER26-2446): "Where the residual supply index for
    Regulation three pivotal suppliers is less than or equal to 1.0, then the three suppliers are jointly pivotal and
    the suppliers being tested fail"; the energy test (§6.4.1(e)) fails suppliers that are "jointly pivotal", and the
    market monitor states it for constraint relief as "less than, or equal to, 1.0" (IMM 2010 Technical Reference,
    p.46). Hand: A, B, C 100 MW each, D 50 MW, requirement 50 MW: removing A (or B or C) with the two largest others
    leaves 350 - 300 = 50 MW, an index of exactly 1.0, so A, B and C fail; D leaves 350 - 250 = 100 MW (2.0) and
    passes. The strict test passed the tie: no supplier failed."""
    supply = {"A": 100.0, "B": 100.0, "C": 100.0, "D": 50.0}
    assert tps.failing_suppliers(None, DAY, supply, 50.0) == {"A", "B", "C"}
