"""MISO's runs and passes on the clearing core (BPM-002 r26 Att. B and D).

`Market.runs` and `Market.da_passes`/`rt_chain` (market.py) name transforms and one penalty table; this module gives
the clearing core what those names mean, so `chatlmp_markets.clearing.Chain.for_pass` and `PassGraph` run them:
- `penalty_table()`: Schedule 28A by constraint class and voltage (the `tcdc_*` classes), TLR, RPE, M2M. The RDT is
  priced by its `InjectionRow.penalty`.
- `transforms(day, process, ...)`: every transform a run names. **Real:** `pwl_steps` ($0.10 steps),
  `relax_and_resolve` (over-relaxation, `relaxation.over_relax_fraction`, of the rows `RELAXED` names for the process),
  `elmp_fast_start_relaxation` (`method="commitment"`: start-up over the minimum run plus no-load, `elmp.amortization`
  for the process), `proxy_offers_in_shortage` when offers are given (`EmergencyProxyOffers`: the Emergency Offer
  Floor in force, `elmp.emergency_offer_floor`). **Recorded and passed through:** the
  rest (`Noted`), because the problem builder or a caller supplies them (`lossy_dc_pricing`: `Node.loss` and
  `AreaSpec.offset`), or the core has no such step (look-ahead, the emergency-mode re-run, TCA's delta constraints):
  each writes why into the run's notes, so a result says what it left out.
- `graph(market, process, day, ...)`: a `PassGraph` with those, the resolved penalty classes, the mitigation hook, and
  every MCP capped at the Pricing VOLL in force (`mcp_caps`; `state=` the EEA-3 emergency).
- `pwl_steps` states a three-part offer's minimum cost (`ThreePart.min_energy`, the curve's cost to the minimum), since
  its steps start at the minimum; over-relaxation is by the violation (`over_of="violation"`, the table's unit).

**Relaxation** (BPM-002 r25 Att. B 6.3, pp. 249-250; Att. D 5.3, pp. 161-162). A violated row is over-relaxed and SCED
re-run only when its penalty is not a Tariff demand curve. The rows MISO relaxes automatically are the generation-based
and per-resource reserve rows and the self-schedules, which are not network rows on the clearing core, and, in real time
only, activated M2M rows. Transmission relaxation in the day-ahead market is manual. So every Schedule 28A row (group 1
and 2, IROL, TLR), the RPE row and the RDT keep their demand-curve prices.

**Fast-start.** Offline fast-start pricing is an open item (`docs/sources.md`, item 4):
`fast_start.offline.price_setting` decides from the tables whether offline units enter
(off since 2021-10-30), and the row's note records the disagreement with BPM text.

**Mitigation.** The conduct-and-impact step (`MITIGATION`) needs the monitor's constrained areas, which are not
public, so the hook does nothing and says so; published ex-post prices already carry its effect. `PassGraph.backcast`
runs no mitigation anyway.

The shared engine must provide (not here): look-ahead and the multi-interval day-ahead SCUC; each `solve` here
is one interval.
"""
from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, replace
from datetime import date

from chatlmp_markets.clearing import (Carry, Chain, FastStartPricing, FastStartUnit, KvTiers, PassGraph, PenaltyRule,
                                      PenaltyTable, ProxyOffers, Relaxation, SolveOptions)
from chatlmp_markets.clearing.curves import steps
from chatlmp_markets.model.dated import resolve

from ..tables import table, value
from . import circuit_breakers, elmp
from .circuit_breakers import NONE, EmergencyState
from .schedules import PENALTY_TABLE, TCDC_GROUPS

KEYS = ("offer.sced_linearization_step", "offer.sced_linearization_max_steps", "relaxation.over_relax_fraction",
        "relaxation.da_transmission", "fast_start.online.max_notify_minutes", "fast_start.max_min_run_hours",
        "fast_start.offline.max_notify_minutes", "fast_start.offline.price_setting", "fast_start.offline.gsf_threshold",
        "fast_start.startup_allocation_hours", "elmp.emergency_pricing.available", "emergency_offer_floor.tier1_min",
        "emergency_offer_floor.tier1_max", "emergency_offer_floor.tier2_min", "emergency_offer_floor.tier2_max")

MITIGATION = "bpm009_conduct_impact"  # Pass.mitigation: ex-ante conduct and impact (not reproducible publicly)
_TIERS = KvTiers(((0.0, "le_100kv"), (100.000001, "100_161kv"), (161.0, "ge_161kv")))
PROCESSES = ("da", "rt")
# The row classes `relax_and_resolve` may relax, per process (module docstring, "Relaxation"). The other rows MISO
# relaxes automatically (generation-based and per-resource reserve rows, self-schedules) are not network rows here.
RELAXED = {"da": frozenset(), "rt": frozenset({"m2m"})}


def penalty_table() -> PenaltyTable:
    """Schedule 28A by (constraint class, kV tier). A row's `cls` is `group1`, `group2`, `irol`, `tlr`, `rpe` or `m2m`;
    a row of another class stays hard. A row's `penalty` (the RDT's) wins over this table."""
    rules = []
    for group, classes in TCDC_GROUPS.items():
        for c in classes:
            if c == "irol":
                rules.append(PenaltyRule("irol", "*", f"tcdc_{group}_irol"))
            else:
                rules.append(PenaltyRule(group, c, f"tcdc_{group}_{c}"))
    rules += [PenaltyRule("tlr", "*", "tcdc_tlr"), PenaltyRule("rpe", "*", "rpe"), PenaltyRule("m2m", "*", "m2m")]
    return PenaltyTable(PENALTY_TABLE, tuple(rules), _TIERS)


@dataclass(frozen=True)
class Noted:
    """A named step of a MISO run that this transform does not perform: it records why and leaves the problem alone."""

    name: str
    why: str

    def __call__(self, problem, ctx):
        ctx.notes.setdefault("not_applied", {})[self.name] = self.why
        return problem


@dataclass(frozen=True)
class SteppedOffers:
    """Cut every sloped offer into MISO's SCED steps ($0.10 apart, at most `max_steps`; BPM-002 Att. B 5.3)."""

    dp: float
    max_steps: int

    def __call__(self, problem, ctx):
        for offer in list(problem.offers.values()):
            if offer.curve is None or not any(s.slope for s in offer.curve.segments(offer.lo, offer.hi)):
                continue
            tp = offer.three_part
            if tp is not None and tp.min_mw > 0 and tp.min_energy is None:
                # the steps start at the minimum, so the minimum's own cost must be stated: the curve's cost to it
                # (a commitment the MIP chooses, or the ELMP relaxation, would otherwise take it at $0)
                tp = replace(tp, min_energy=offer.curve.cost(0.0, tp.min_mw))
            problem.replace_offer(replace(offer, curve=None, three_part=tp,
                                          segments=tuple(steps(offer.curve, offer.lo, offer.hi, self.dp,
                                                               self.max_steps))))
        return problem


def _process(process: str) -> str:
    if process not in PROCESSES:
        raise ValueError(f"process must be 'da' or 'rt', not {process!r}")
    return process


def fast_start(day: date, units: Iterable[FastStartUnit], process: str) -> FastStartPricing:
    """ELMP's fast-start transform in force on `day` for `process` ("da" or "rt"). The rule is rules/elmp's
    (`elmp.eligibility`, `elmp.amortization`); this is the core's record of it."""
    offline = value("fast_start.offline.price_setting", day) is True  # the tables' row decides, flagged there
    kw = {"gsf": float(value("fast_start.offline.gsf_threshold", day))} if offline else {}
    return FastStartPricing(tuple(units), elmp.eligibility(day), "commitment", elmp.amortization(_process(process)),
                            offline=offline, **kw)


@dataclass(frozen=True)
class Emergency:
    """The emergency a pricing run's Proxy Offers are priced in (BPM-002 r25 section 5.2, p. 201). `tier` 1 holds from
    the start of the emergency operating procedure; `tier` 2 from the declaration of a Maximum Generation Emergency
    Event, Step 2. `highest_economic_offer` is the highest available economic offer when the Tier I floor was set
    (None: the highest offer price in the problem among the available offers not named as proxies, an offer whose
    commitment status is "off" being unavailable; the commitment costs of fast-start and emergency-operations
    resources that MISO also counts are then left out, and the run's notes say so). For Tier II, which may not fall
    below the preceding Tier I floor, give the larger of that earlier floor's offer and today's highest economic offer.
    `highest_emergency_offer` is the highest emergency offer for Tier II (None: the highest offer price among the
    named proxies)."""

    tier: int = 1
    highest_economic_offer: float | None = None
    highest_emergency_offer: float | None = None

    def __post_init__(self):
        if self.tier not in (1, 2):
            raise ValueError("Emergency.tier must be 1 or 2")


def _top_price(offer) -> float:
    return max((s.price_at(s.width) for s in offer.pieces()), default=float("-inf"))


def _available(offer) -> bool:
    """An offer that can run in this interval: not committed off, and with capacity."""
    return offer.hi > 0 and (offer.three_part is None or offer.three_part.status != "off")


@dataclass(frozen=True)
class EmergencyProxyOffers:
    """MISO's Proxy Offers in a pricing run: each named offer (`offers`: {offer: MW its proxy starts at}) priced at
    the maximum of the Emergency Offer Floor in force and its own offer, up to the Energy Offer Hard Price Cap
    (`emergency_offer_floor.tier<n>_max`). The floor is `elmp.emergency_offer_floor` for the emergency's tier; the
    core's `ProxyOffers` applies it."""

    offers: Mapping[str, float]
    day: date
    emergency: Emergency = Emergency()

    def __post_init__(self):
        elmp.emergency_offer_floor(self.emergency.tier, self.day)  # refuse a day without emergency pricing now

    def __call__(self, problem, ctx):
        e = self.emergency
        economic, inferred = e.highest_economic_offer, []
        if economic is None:
            prices = [_top_price(o) for oid, o in problem.offers.items() if oid not in self.offers and _available(o)]
            economic = max(prices) if prices else None
            inferred.append("highest_economic_offer: the highest offer price among the problem's available offers not "
                            "named as proxies (fast-start and emergency-operations commitment costs left out)")
        emergency = e.highest_emergency_offer
        if e.tier == 2 and emergency is None:
            prices = [_top_price(problem.offers[oid]) for oid in self.offers if oid in problem.offers]
            emergency = max(prices) if prices else None
            inferred.append("highest_emergency_offer: the highest offer price among the named proxies")
        floor = elmp.emergency_offer_floor(e.tier, self.day, economic, emergency)
        cap = float(value(f"emergency_offer_floor.tier{e.tier}_max", self.day))
        ctx.notes["proxy_floor"] = {"tier": e.tier, "floor": floor, "cap": cap, "highest_economic_offer": economic,
                                    "highest_emergency_offer": emergency, "inferred": inferred}
        return ProxyOffers(dict(self.offers), floor, cap)(problem, ctx)


_NOTED = {
    "average_price_steps": "SCUC's average-price steps change only the commitment run's offer shape; left to the offer",
    "loss_penalty_factors": "the problem carries Node.loss; SCUC's penalty-factor form is not a separate step here",
    "emergency_mode_rerun": "no emergency-mode SCUC re-run in the clearing core",
    "tca_delta_constraints": "TCA's delta constraints need the AC contingency analysis, not public data",
    "lossy_dc_pricing": "the problem carries Node.loss and AreaSpec.offset; the caller supplies them",
    "loop_flow_injections": "loop flow is not published; a caller adds it as fixed injections when it has one",
    "fixed_demand_scale_factor": "deficit spreading is not modelled; a shortage prices at the area's cap",
    "voll_cap": "the caller sets AreaSpec.price_cap from voll.pricing",
    "single_interval": "a clearing Problem is one interval",
    "look_ahead_commitment": "the clearing core has no look-ahead yet; LAC is one interval here",
    "amortized_commitment_cost": "part of elmp_fast_start_relaxation (method=commitment)",
}


def transforms(day: date, process: str, *, fast_start_units: Iterable[FastStartUnit] = (),
               proxy_offers: Mapping[str, float] | None = None, emergency: Emergency | None = None
               ) -> dict[str, object]:
    """What each name in `Run.transforms` means on `day` in `process` ("da" or "rt"; module docstring).
    `proxy_offers`: {offer: MW its proxy starts at}, priced in the `emergency` given (default: Tier I)."""
    process = _process(process)
    out: dict[str, object] = {name: Noted(name, why) for name, why in _NOTED.items()}
    out["pwl_steps"] = SteppedOffers(float(value("offer.sced_linearization_step", day)),
                                     int(value("offer.sced_linearization_max_steps", day)))
    # "relaxed by the violation plus about 1%": the share is of the violation (the table's unit, fraction_of_violation)
    out["relax_and_resolve"] = Relaxation("over_relax", classes=RELAXED[process],
                                          over=float(value("relaxation.over_relax_fraction", day)), over_of="violation")
    out["elmp_fast_start_relaxation"] = fast_start(day, fast_start_units, process)
    if emergency is not None and not proxy_offers:
        raise ValueError("an emergency was given but no offers were named for proxy pricing (proxy_offers)")
    out["proxy_offers_in_shortage"] = (
        EmergencyProxyOffers(dict(proxy_offers), day, emergency or Emergency()) if proxy_offers else
        Noted("proxy_offers_in_shortage", "no offers were named for proxy pricing"))
    return out


def options(market, day: date, **kw) -> SolveOptions:
    """Solve options for `day`: the penalty classes with their dated bands, and the penalty table."""
    return SolveOptions(classes=resolve(market, table(), day).penalty_classes, penalties=penalty_table(), **kw)


def tables_for() -> dict[str, PenaltyTable]:
    return {PENALTY_TABLE: penalty_table()}


def process_of(market, pass_id: str) -> str:
    """"da" for a pass of `market.da_passes`, "rt" for one of `market.rt_chain`."""
    if any(p.id == pass_id for p in market.da_passes):
        return "da"
    if any(p.id == pass_id for p in market.rt_chain):
        return "rt"
    raise ValueError(f"market {market.id!r} has no pass {pass_id!r}")


_TRANSFORM_KW = ("fast_start_units", "proxy_offers", "emergency")


def mcp_caps(market, day: date, process: str, state: EmergencyState = NONE) -> dict[str, float]:
    """{product: $/MW}: Pricing VOLL in force for `process` given the emergency `state` caps every MCP (Tariff Schedule
    28; BPM-002 r26 section 5.2.1), applied after the cascaded duals are summed (`ChainResult.mcp`)."""
    cap = circuit_breakers.pricing_voll(day, state, _process(process))
    return {p.id: cap for p in market.products}


def chain(market, pass_id: str, day: date, *, state: EmergencyState = NONE, **kw) -> Chain:
    """The `Chain` of one pass of `market` on `day`, every MCP capped at the Pricing VOLL `state` puts in force."""
    tkw = {k: kw.pop(k) for k in _TRANSFORM_KW if k in kw}
    process = process_of(market, pass_id)
    return Chain.for_pass(market, pass_id, transforms=transforms(day, process, **tkw), tables=tables_for(),
                          options=options(market, day), mcp_caps=mcp_caps(market, day, process, state), **kw)


def graph(market, process: str, day: date, *, carry: Mapping[str, Carry] | None = None,
          state: EmergencyState = NONE, **kw) -> PassGraph:
    """The `PassGraph` of one market process on `day`: `da` is `da_market` then `da_rac`, `rt` is `lac` then `rt`.
    Every MCP is capped at the Pricing VOLL `state` (the EEA-3 emergency, `circuit_breakers.EmergencyState`) puts in
    force; `**kw` goes to `transforms`."""
    return PassGraph(market, process, transforms=transforms(day, process, **kw), tables=tables_for(),
                     options=options(market, day), carry=carry, mitigations={MITIGATION: lambda ctx: None},
                     mcp_caps=mcp_caps(market, day, process, state))


__all__ = ["Emergency", "EmergencyProxyOffers", "KEYS", "MITIGATION", "Noted", "PROCESSES", "RELAXED", "SteppedOffers",
           "chain", "fast_start", "graph", "mcp_caps", "options", "penalty_table", "process_of", "tables_for",
           "transforms"]
