"""NYISO's external areas: proxy generator buses, interface limits, DNI rows, proxy pricing and CTS.

Source: MST 17.1.5 (four informational external zones, each equal to one proxy generator bus's LBMP; no Interface ATC
congestion for the Champlain Hudson Power Express), MST 17.1.6 (real-time proxy LBMPs: the RTD price, plus RTC's
External Interface Congestion when RTC is constrained at the bus; at a non-competitive bus that addition depends on the
sign of RTC's proxy LBMP, and an import-constrained interval with RTC's price at or below zero takes the minimum of the
RTD price and zero), M-11 §2 (external transactions are resources and loads at the proxy buses), M-12 §6.1.1 and §6.2.4
(CTS: 15-minute schedules at CTS-enabled buses, scheduled when the forecast sink price minus the forecast source price
is at least the bid). Tables: `params/interchange.csv`, `aggregates.external_zone.*`.

**In the `Market`.** Four external areas (PJM, ISONE, IESO, HQ), each joined to NYCA by one `proxy` link per proxy bus.
An external area has no balance row (`Area.balance=False`): its transactions are injections and withdrawals at the
proxy bus, priced at NYCA's LBMP there (Marcy-referenced), so every proxy bus and external zone is a location of the
NYCA area, and an external area's reference is its main proxy bus (the one its external zone copies). Link limits
are published series (`series:interface.<bus>.{export,import}_mw`, P-8 ATC/TTC, P-32).

The proxy buses are the rows of the MST 4.4.4 table (`interchange.proxy.<key>.kind`, cited to it). A generator-file row
the table does not list is not a proxy, however it is named. A row of kind `internal_bus` would be a bus inside New
York, neither a proxy location nor a link (`proxy_keys` leaves it out); the tables hold none today.

`limit_rows` turns the links into limit rows on the proxy buses (`externals.proxy_rows`); `rt_proxy_price` and
`proxy_prices` apply MST 17.1.6's tables given RTC's state at the bus (`RtcState`), which NYISO does not publish, so
nothing here prices a recorded interval by them.

Implemented: the areas, proxy locations, links and external-zone weight sets; `limit_rows`; `proxy_prices`;
`rt_proxy_price`; `cts_enabled`; `cts_scheduled`. Open: which proxy buses are non-competitive or CTS-enabled per the
MST 4.4.4 table (not read), interface ramp limits (not in the tables, so `Link.ramp` is unset), the CHPE pricing rules,
and the dynamically scheduled buses' rules (17.1.6.2.1, 17.1.6.3.1: "to be determined" in the tariff).

Stubs: the DNI rows (the day-ahead limiting-constraint file's rows whose contingency reads `ACTIVE DNI`, as
`data.constraints` reads them) are `InjectionRow`s once their limits are sourced; RTC's external interface congestion added to RTD proxy prices needs the shared engine's multi-interval look-ahead.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date

from chatlmp_markets import Area, Link, Location, Reference, WeightSet
from chatlmp_markets.clearing.prices import LMP, PriceError, cap
from chatlmp_markets.externals import proxy_rows
from chatlmp_markets.model.components import CONGESTION
from chatlmp_markets.params import MissingParam

from . import Builder, EngineNeeded

AREA = "NYCA"
# external area id -> (interconnection, proxy-key prefixes, external zone key segment, CTS flag key or None)
EXTERNAL = {
    "PJM": ("east", ("PJM_",), "PJM", "interchange.cts_pjm.enabled"),
    "ISONE": ("east", ("NE_", "NPX_"), "NPX", "interchange.cts_isone.enabled"),
    "IESO": ("east", ("OH_",), "OH", None),
    "HQ": ("quebec", ("HQ_",), "HQ", None),
}
_ENERGY_NAME = "proxy-bus LBMP (NYCA-referenced)"


INTERNAL = "internal_bus"


def table_keys(table) -> list[str]:
    """Every `<K>` of `interchange.proxy.<K>.kind` (the MST 4.4.4 table's rows), sorted, internal buses included."""
    return sorted({k.split(".")[2] for k in table.keys() if k.startswith("interchange.proxy.") and k.endswith(".kind")})


def is_internal(table, key: str, day: date) -> bool:
    """Whether row `key` is a bus inside New York (kind `internal_bus`), not a proxy generator bus."""
    return table.value(f"interchange.proxy.{key}.kind", day) == INTERNAL


def proxy_keys(r) -> list[str]:
    """The proxy bus keys `<K>` of `interchange.proxy.<K>.kind`, sorted; rows of kind `internal_bus` are left out."""
    return [k for k in table_keys(r.table) if r.v(f"interchange.proxy.{k}.kind") != INTERNAL]


def area_of(key: str) -> str:
    for area, (_ic, prefixes, _z, _c) in EXTERNAL.items():
        if key.startswith(prefixes):
            return area
    raise ValueError(f"proxy bus {key!r} matches no external area prefix")


def series(r) -> dict[str, str]:
    """The published series the links name, with what each is."""
    out = {}
    for k in proxy_keys(r):
        out[f"interface.{k}.export_mw"] = f"transfer limit NYCA -> {area_of(k)} at proxy bus {k} (P-8 TTC, P-32)"
        out[f"interface.{k}.import_mw"] = f"transfer limit {area_of(k)} -> NYCA at proxy bus {k} (P-8 TTC, P-32)"
    return out


def build(r):
    """(external areas, proxy and external-zone locations, external-zone weight sets, proxy links)."""
    keys = proxy_keys(r)
    for k in table_keys(r.table):  # an internal bus's row is read (the build records it) but builds nothing
        r.v(f"interchange.proxy.{k}.name")
    name = {k: r.v(f"interchange.proxy.{k}.name") for k in keys}
    areas, locations, weights, links = [], [], [], []
    for area, (ic, _prefixes, zone, cts) in EXTERNAL.items():
        ref_key = r.v(f"aggregates.external_zone.{zone}.proxy_bus")
        ref = Reference("bus", bus=name[ref_key])
        areas.append(Area(area, ic, ref, ref, _ENERGY_NAME, balance=False))
        zname = r.v(f"aggregates.external_zone.{zone}.name")
        wid = f"external_zone.{zone}"
        weights.append(WeightSet(wid, "fixed", f"aggregates.external_zone.{zone}.proxy_bus"))
        locations.append(Location(zname, "zone", AREA, weights=wid))
        if cts:
            r.v(cts)
    for k in keys:
        locations.append(Location(name[k], "proxy", AREA))
        links.append(Link(f"proxy.{k}", "proxy", AREA, area_of(k), f"series:interface.{k}.export_mw",
                          f"series:interface.{k}.import_mw"))
    return tuple(areas), tuple(locations), tuple(weights), tuple(links)


CEILING_KEY = "interchange.proxy_pricing.noncompetitive_import_ceiling_usd_mwh"
_BINDING = (None, "import", "export")


@dataclass(frozen=True)
class RtcState:
    """What RTC said about one proxy bus for one RTD interval, which MST 17.1.6 prices on. `binding`: None when the bus
    is unconstrained in RTC15, Rolling RTC and RTD (rule 1); "import" (Into NYCA) or "export" (Out of NYCA) for the
    direction of the constraint RTC scheduled the bus's external transactions under. `rtc_lbmp` is RTC's proxy-bus
    LBMP and `congestion` its External Interface Congestion there (RTC15's, or the Rolling RTC's for a variably
    scheduled bus). NYISO does not publish these, so a caller supplies them."""

    binding: str | None = None
    rtc_lbmp: float | None = None
    congestion: float | None = None

    def __post_init__(self):
        if self.binding not in _BINDING:
            raise ValueError(f"RtcState.binding {self.binding!r}: None, 'import' or 'export'")
        if self.binding is not None and self.congestion is None:
            raise ValueError("a constrained interval is priced on RTC's External Interface Congestion (MST 17.1.6): "
                             "pass it; NYISO does not publish it")


def _rule(state: RtcState, competitive: bool) -> str:
    """Which branch of MST 17.1.6's tables applies: "rtd" (Real-Time LBMP = RTD LBMP), "add" (RTD LBMP + RTC External
    Interface Congestion) or "ceiling" (the minimum of RTD LBMP and zero)."""
    if state.binding is None:
        return "rtd"  # rule 1 (17.1.6.2.2, 17.1.6.2.3, 17.1.6.3.2, 17.1.6.3.3)
    if competitive:
        return "add"  # rules 2 and 3 (17.1.6.2.2, 17.1.6.2.3)
    if state.rtc_lbmp is None:
        raise ValueError("a constrained interval at a non-competitive bus is priced on the sign of RTC's proxy LBMP "
                         "(MST 17.1.6.3): pass rtc_lbmp; NYISO does not publish it")
    if state.binding == "import":
        return "add" if state.rtc_lbmp > 0 else "ceiling"  # rules 4 and 6
    return "add" if state.rtc_lbmp < 0 else "rtd"  # rules 5 and 7


def rt_proxy_price(rtd_lbmp: float, competitive: bool, table, day: date, *, binding: str | None = None,
                   rtc_lbmp: float | None = None, rtc_congestion: float | None = None) -> float:
    """The Real-Time LBMP at a proxy bus by MST 17.1.6's tables: the RTD LBMP when RTC and RTD are unconstrained there
    (rule 1); when RTC is constrained (`binding`, see `RtcState`), the RTD LBMP plus RTC's External Interface
    Congestion at a competitive bus (rules 2, 3), and at a non-competitive bus the same when RTC's proxy LBMP is
    positive on an import-constrained interval (rules 4, 6) or negative on an export-constrained one (rules 5, 7);
    otherwise the minimum of the RTD LBMP and zero for an import-constrained interval, the RTD LBMP for an
    export-constrained one. There is no floor and no export cap. Which buses are non-competitive is the MST 4.4.4
    table (not read), so the caller says."""
    state = RtcState(binding, rtc_lbmp, rtc_congestion)
    rule = _rule(state, competitive)
    if rule == "add":
        return rtd_lbmp + float(rtc_congestion)
    if rule == "ceiling":
        return min(rtd_lbmp, float(table.value(CEILING_KEY, day)))
    return rtd_lbmp


def cts_enabled(table, area: str, day: date) -> bool:
    """Whether CTS runs with `area`'s operator on `day` (PJM since 2014-11-04, ISO-NE since 2015-12-15)."""
    key = EXTERNAL[area][3]
    if key is None:
        return False
    try:
        return bool(table.value(key, day))
    except MissingParam:
        return False


def cts_scheduled(sink_price: float, source_price: float, bid: float) -> bool:
    """A CTS interface bid is scheduled when the forecast sink price minus the forecast source price is at least the bid
    (`interchange.cts.schedule_rule`)."""
    return sink_price - source_price >= bid


def limit_rows(market, links):
    """The proxy links as limit rows on the proxy buses (`externals.proxy_rows`): (links kept, limit rows). Each link
    must be attached at its proxy bus (`clearing.links_from_market(..., attach=)`)."""
    return proxy_rows(market, links)


def proxy_prices(prices, states, table, day: date, competitive=frozenset()):
    """{proxy: components}: the Real-Time LBMP components of each bus in `states` ({proxy: RtcState}) from its RTD
    components in `prices`, by `rt_proxy_price`'s rule; buses in `competitive` take the competitive tables. The
    congestion component carries what the rule adds; when the rule sets the price to zero, losses stay RTD's and
    congestion becomes -(reference energy + RTD losses) (MST 17.1.6.5), which is the change booked to congestion."""
    out = {}
    for node, state in states.items():
        comp = prices.get(node)
        if comp is None:
            raise PriceError(f"proxy {node!r} has no price")
        rule = _rule(state, node in competitive)
        if rule == "add":
            c = dict(comp)
            c[CONGESTION] = c.get(CONGESTION, 0.0) + float(state.congestion)
            c[LMP] = float(comp[LMP]) + float(state.congestion)
            out[node] = c
        elif rule == "ceiling":
            out[node] = cap(comp, ceiling=float(table.value(CEILING_KEY, day)), into=CONGESTION)
        else:
            out[node] = dict(comp)
    return out


def dni_rows(*_args, **_kwargs):
    raise EngineNeeded("proxy_external.dni_rows", "the sourced DNI limits, as InjectionRow(kind='interchange')",
                       "a later data package")


def external_interface_congestion(*_args, **_kwargs):
    raise EngineNeeded("proxy_external.external_interface_congestion",
                       "RTC external interface congestion in RTD proxy prices")


BUILDERS = (
    Builder("nyiso.proxy.rt_price", rt_proxy_price, (CEILING_KEY, "interchange.proxy_pricing.rt_basis"),
            doc="real-time proxy-bus price by MST 17.1.6's tables, given RTC's state at the bus"),
)
