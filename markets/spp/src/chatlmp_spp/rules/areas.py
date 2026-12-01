"""SPP's balancing areas and the West DC Tie catalogue.

Sources: IMP Rev 121 §4.1.3 and §4.4.2 (one market over two Balancing Authority Areas, a joint SCED, per-BAA
balance and requirements), §4.2.7 (West DC Tie parameters: directional limits, segmented ramp, turn-around factor,
directional loss curve), §4.5.3.1 (LMP = MEC_b + MLC + MCC, MEC per BAA, the Distributed Load Bus reference);
QSOM Spring 2026 (310 MW East-West with Miles City and Stegall).

What the shared engine must provide (features F2, F3): a balance row and an energy price per area, and
a controllable DC link between two area balances with directional limits, a piecewise loss curve, ramp and
turn-around limits and its own shadow price. The shared clearing core builds both; this module only describes them.

Implemented: the `Area`, reference `WeightSet` and `Link` records, from the tables. The tie loss curves and ramp
parameters are not public (`dc_tie.loss_curve`, `dc_tie.parameters`), so links carry no loss curve or ramp, and the
reference weights are not public either (inferred: `commands/facts.py`, "inferred").
"""
from __future__ import annotations

from chatlmp_markets import Area, Link, Reference, WeightSet
from chatlmp_markets.model.refs import parse_lag

from ..tables import Reader

# How the tables' load-distribution rules map onto the shared WeightSet rules.
_REFERENCE_RULE = "load_lagged"
# The tables' spelling of a lag -> the shared lag grammar (`chatlmp_markets.parse_lag`). The tables keep what the
# Protocols call it ("the latest State Estimator load"); "OD-7" is already in the grammar.
_LAGS = {"SE-latest": "latest"}


def area_ids(r: Reader) -> tuple[str, ...]:
    ids = r.items("area.ids")
    if len(ids) != r.number("area.count"):
        raise ValueError(f"spp tables on {r.day}: area.ids {ids} disagrees with area.count {r.value('area.count')}")
    if r.number("area.energy_component_count") != len(ids):
        raise ValueError(f"spp tables on {r.day}: one energy component per area expected (area.energy_component_count)")
    return ids


def interconnections(r: Reader) -> dict[str, str]:
    """{area id: interconnection} (`area.interconnections`), checked against `area.ids`."""
    pairs = dict(r.pairs("area.interconnections"))
    ids = area_ids(r)
    if set(pairs) != set(ids):
        raise ValueError(f"spp tables on {r.day}: area.interconnections names {sorted(pairs)}, area.ids {list(ids)}")
    return {a: pairs[a] for a in ids}


def reference_weight_id(area: str, run: str) -> str:
    return f"ref_{run}_{area.lower()}"


def reference_members_key(area: str) -> str:
    """The membership reference of an area's Distributed Load Bus weights. Not published (`chatlmp_spp.references`)."""
    return f"registry:load_distribution.{area.lower()}"


def _lag(r: Reader, key: str) -> str:
    """The lag of `key` in the shared grammar; refuses a spelling neither the grammar nor `_LAGS` knows."""
    text = _LAGS.get(r.text(key), r.text(key))
    if parse_lag(text) is None:
        raise ValueError(f"spp tables on {r.day}: {key} is {r.value(key)!r}, not a lag the shared grammar reads")
    return text


def reference_weight_sets(r: Reader) -> tuple[WeightSet, ...]:
    """Per area, the DA and RT Distributed Load Bus weights (IMP §4.1.2.1.6, §4.5.3.1)."""
    r.text("loss.reference_bus")  # distributed_load_bus: the reference is a weight set, never one bus
    da = _lag(r, "agg.load_distribution.da_reference_day")
    rt = _lag(r, "agg.load_distribution.rt_reference")
    out = []
    for a in area_ids(r):
        members = reference_members_key(a)
        out.append(WeightSet(reference_weight_id(a, "da"), _REFERENCE_RULE, members, lag=da))
        out.append(WeightSet(reference_weight_id(a, "rt"), _REFERENCE_RULE, members, lag=rt))
    return tuple(out)


def areas(r: Reader) -> tuple[Area, ...]:
    name = r.text("area.energy_name")
    return tuple(Area(a, ic, Reference("weights", weights=reference_weight_id(a, "da")),
                      Reference("weights", weights=reference_weight_id(a, "rt")), name)
                 for a, ic in interconnections(r).items())


def tie_prefix(tie: str) -> str:
    """`MILES_CITY` -> `dc_tie.miles_city`."""
    return "dc_tie." + tie.lower()


def tie_limit_key(r: Reader, tie: str) -> str:
    """The key that limits a tie: its posted operating limit when one is in force, else its nominal rating."""
    p = tie_prefix(tie)
    return f"{p}.limit_mw" if r.has(f"{p}.limit_mw") else f"{p}.nominal_mw"


def west_dc_ties(r: Reader) -> tuple[str, ...]:
    """The West DC Ties SCED dispatches on the day (empty before SPP West joined the market)."""
    if not r.flag("timeline.rto_west_live"):
        return ()
    return r.items("dc_tie.in_market")


def east_west(r: Reader) -> tuple[str, str | None]:
    """(East area, West area or None before SPP West joined)."""
    by_ic = {ic: a for a, ic in interconnections(r).items()}
    return by_ic["east"], by_ic.get("west")


def links(r: Reader) -> tuple[Link, ...]:
    """One `dc` link per in-market West DC Tie, East (a) to West (b). The same limit applies in both directions until
    directional limits are published; no loss curve or ramp (not public)."""
    ties = west_dc_ties(r)
    if not ties:
        return ()
    if r.text("dc_tie.loss_curve") != "not_public":
        raise ValueError(f"spp tables on {r.day}: dc_tie.loss_curve is now {r.value('dc_tie.loss_curve')!r}; give "
                         "the links their loss curves")
    r.items("dc_tie.parameters")
    east, west = east_west(r)
    if west is None:
        raise ValueError(f"spp tables on {r.day}: West DC Ties are in the market but there is no West area")
    out = []
    for t in ties:
        key = tie_limit_key(r, t)
        r.number(key)
        out.append(Link(t.lower(), "dc", east, west, limit_ab=key, limit_ba=key))
    return tuple(out)


def transfer_capability(r: Reader) -> float:
    """The sum of the in-market ties' limits, which must equal the published East-West transfer limit."""
    return sum(r.number(tie_limit_key(r, t)) for t in west_dc_ties(r))


__all__ = ["area_ids", "areas", "east_west", "interconnections", "links", "reference_members_key",
           "reference_weight_id", "reference_weight_sets", "tie_limit_key", "tie_prefix", "transfer_capability",
           "west_dc_ties"]
