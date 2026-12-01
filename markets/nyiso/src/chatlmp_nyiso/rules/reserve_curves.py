"""NYISO's operating-reserve demand curves, versioned by date.

Source: MST Rate Schedule 4 §15.4.7 (a)–(o): the 2026-09-16 version (FID5468/5469, with the uncertainty-reserve
bands from 2026-09-02, `timeline.urr.first_market_day`), the 2021-07-13 revision (`timeline.ordc_revision.effective`;
the nine-step NYCA 30-minute staircase) and the 2019-06-26 curves (the four-step legacy staircase). Tables:
`params/demand_curves.csv` (`odrc.*`).

A curve is a **shortfall staircase**: steps of (width MW, $/MW) counted down from the requirement's target, so the
first MW short costs the first step's price; the last step has width `None` (the rest of the target). With an
uncertainty reserve requirement (URR) the first step is the URR band, and the older steps move down by the URR MW
("more than 655 MW plus the URR short: $750").

    curve(table, "nyiso.curve.t30.nyca", date(2026, 11, 7), urr_mw=150.0, process="rt")

A quantity "less than or equal to the target level minus X MW" takes the deeper step, so a shortfall of exactly X MW
prices at the next step and a requirement exactly met at the first (`ShortfallCurve.price`).

Implemented: every curve the market's requirements name, on any day the tables cover. The URR MW per hour is not
published (`reserves.urr.mw_by_hour`, open), so the caller passes it with the process; the band is placed only where
the URR enters the requirement (`urr_applies`, the same rule `reserves_nested.requirement_mw` adds the MW by).

The SENY 30-minute curve from 2021-06-17 has two parts below the URR band (MST 15.4.7(m)): the incremental slice at
`odrc.t30.seny.price_usd_mw`, as wide as the ISO-set SENY incremental reserve target, then $500
(`odrc.t30.seny.incr_step.price_usd_mw`). That target is not published (`reserves.seny.incremental_target`, open), so
the caller passes `seny_incr_mw` and the curve refuses without it.

The Scarcity Reserve Demand Curve (`odrc.scarcity.price_usd_mw`) applies only in real-time intervals with a Scarcity
Reserve Requirement, over a region set at activation: `scarcity_curve` returns it, and the dynamic region is an engine
need.

Engine needs: step demand curves on requirement rows (a slack variable q_rs per requirement and step).
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date

from chatlmp_markets.model.refs import parse_ref
from chatlmp_markets.params import MissingParam

from . import Builder

REGIONS = ("nyca", "east", "seny", "nyc", "li")
KINDS = {"spin10": "spin", "t10": "t10", "t30": "t30"}  # requirement kind -> odrc key segment


@dataclass(frozen=True)
class ShortfallCurve:
    """Steps of (width MW, $/MW) from the target down; the last width is None (the rest of the target)."""

    id: str
    day: date
    steps: tuple[tuple[float | None, float], ...]

    def price(self, shortfall_mw: float) -> float:
        """The price of the marginal MW when the requirement is `shortfall_mw` short (0 above target). The tariff prices
        quantities "less than or equal to the target level minus X MW" at the deeper step (MST 15.4.7, 15.3.7), so a
        shortfall of exactly a breakpoint takes the next step, and a requirement exactly met takes the first step."""
        if shortfall_mw < 0:
            return 0.0
        left = shortfall_mw
        for width, price in self.steps:
            if width is None or left < width:
                return price
            left -= width
        return self.steps[-1][1]


def curve_id(kind: str, region: str) -> str:
    return f"nyiso.curve.{kind}.{region}"


def _urr_active(table, day: date) -> bool:
    try:
        return bool(table.value("reserves.urr.enabled", day))
    except MissingParam:
        return False  # before the first URR row: no uncertainty reserves


PROCESSES = ("da", "rt")


def urr_applies(table, day: date, process: str, kind: str, region: str) -> bool:
    """Whether the `kind` requirement of `region` includes the Uncertainty Reserve Requirement in `process` ("da";
    anything else is real time) on `day`. MST 15.4.7 lists the requirements that include it: Total, Eastern, New York
    City and Long Island 10-minute and every 30-minute requirement, not spinning and not Southeastern 10-minute; their
    demand curves are exactly the ones with a URR band (`odrc.<kind>.<region>.urr_band_price_usd_mw`). Day ahead it
    enters the 30-minute requirements only (`reserves.urr.dam_applies_to`), real time 10- and 30-minute
    (`reserves.urr.rt_applies_to`)."""
    if kind not in ("t10", "t30") or not _urr_active(table, day):
        return False
    if f"odrc.{KINDS[kind]}.{region}.urr_band_price_usd_mw" not in table:
        return False
    try:
        text = str(table.value("reserves.urr.dam_applies_to" if process == "da" else "reserves.urr.rt_applies_to",
                               day)).lower()
    except MissingParam:
        return False
    return ("10-minute" if kind == "t10" else "30-minute") in text


def _band(table, kind: str, region: str, day: date, urr_mw: float, process: str | None) -> list:
    key = f"odrc.{KINDS[kind]}.{region}.urr_band_price_usd_mw"
    if not _urr_active(table, day) or key not in table or urr_mw <= 0:
        return []
    if process is None:
        raise ValueError(f"{curve_id(kind, region)}: urr_mw is given but not the process; pass process ('da' or "
                         "'rt'): day ahead the URR enters the 30-minute requirements only (MST 15.4.7)")
    if not urr_applies(table, day, process, kind, region):
        return []
    try:
        return [(float(urr_mw), float(table.value(key, day)))]
    except MissingParam:
        return []


def _seny_t30(table, day: date, seny_incr_mw: float | None) -> list[tuple[float | None, float]]:
    """The SENY 30-minute curve below the URR band (MST 15.4.7(m)): from 2021-06-17, the incremental slice (its width
    is the ISO-set SENY incremental reserve target, at most `odrc.t30.seny.incr_step.max_mw`) at
    `odrc.t30.seny.price_usd_mw`, then the deeper shortage at `odrc.t30.seny.incr_step.price_usd_mw`; before, one
    step at `odrc.t30.seny.price_usd_mw`."""
    price = float(table.value("odrc.t30.seny.price_usd_mw", day))
    try:
        cap = float(table.value("odrc.t30.seny.incr_step.max_mw", day))
        deep = float(table.value("odrc.t30.seny.incr_step.price_usd_mw", day))
    except MissingParam:
        return [(None, price)]  # the single-step curve before the incremental target (2019-06-26 version)
    if seny_incr_mw is None:
        raise ValueError(f"nyiso.curve.t30.seny on {day}: the curve needs the SENY incremental reserve target, ISO-set "
                         f"at most {cap:g} MW and not published (reserves.seny.incremental_target, open): pass "
                         "seny_incr_mw")
    if not 0 <= seny_incr_mw <= cap:
        raise ValueError(f"seny_incr_mw {seny_incr_mw:g} is outside [0, {cap:g}] MW (MST 15.4.7(m): at most 500 MW)")
    return ([(float(seny_incr_mw), price)] if seny_incr_mw > 0 else []) + [(None, deep)]


def _nyca_t30(table, day: date) -> list[tuple[float | None, float]]:
    """The NYCA 30-minute staircase in force on `day`, smallest shortfall first."""
    try:
        bps = [float(table.value(f"odrc.t30.nyca.bp{i}_mw", day)) for i in range(1, 9)]
        prices = [float(table.value(f"odrc.t30.nyca.step{i}.price_usd_mw", day)) for i in range(1, 10)]
    except MissingParam:
        # the 2019-06-26 shape (before timeline.ordc_revision.effective)
        bps = [float(table.value(f"odrc.t30.nyca_legacy.bp{i}_mw", day)) for i in range(1, 4)]
        prices = [float(table.value(f"odrc.t30.nyca_legacy.step{i}.price_usd_mw", day)) for i in range(1, 5)]
    # bp1 > bp2 > ... are shortfall thresholds; step1 applies above bp1, the last step below the last bp
    edges = list(reversed(bps))  # increasing shortfall thresholds
    widths = [edges[0]] + [b - a for a, b in zip(edges, edges[1:])]
    steps: list[tuple[float | None, float]] = list(zip(widths, reversed(prices[1:])))
    steps.append((None, prices[0]))
    return steps


def curve(table, cid: str, day: date, urr_mw: float = 0.0, process: str | None = None,
          seny_incr_mw: float | None = None) -> ShortfallCurve:
    """The demand curve `cid` (a `nyiso.curve.<kind>.<region>` id, or `builder:` that, as `Requirement.curve` holds it)
    on `day`. `urr_mw` is the uncertainty reserve requirement of that requirement and interval (0 when it has none);
    with it, `process` ("da" or "rt") is needed, since the band is placed only where `urr_applies`. `seny_incr_mw` is the
    SENY incremental reserve target (ISO-set, not published), needed for the SENY 30-minute curve from 2021-06-17."""
    cid = parse_ref(cid).name
    if cid == "nyiso.curve.regulation":
        from .regulation import curve as regulation_curve  # regulation imports this module

        return regulation_curve(table, day)
    _, _, kind, region = cid.split(".")
    prefix = f"odrc.{KINDS[kind]}.{region}"
    band = _band(table, kind, region, day, urr_mw, process)
    if kind == "t30" and region == "nyca":
        steps = band + _nyca_t30(table, day)
    elif kind == "t30" and region == "seny":
        steps = band + _seny_t30(table, day, seny_incr_mw)
    else:
        steps = band + [(None, float(table.value(f"{prefix}.price_usd_mw", day)))]
    return ShortfallCurve(cid, day, tuple(steps))


def seny_incremental_step(table, day: date) -> tuple[float, float]:
    """(max MW, $/MW) of the SENY incremental 30-minute step (not placed in a curve: see the module docstring)."""
    return (float(table.value("odrc.t30.seny.incr_step.max_mw", day)),
            float(table.value("odrc.t30.seny.incr_step.price_usd_mw", day)))


def scarcity_curve(table, day: date) -> ShortfallCurve:
    """The Scarcity Reserve Demand Curve (real time, during a Scarcity Reserve Requirement only)."""
    return ShortfallCurve("nyiso.curve.scarcity", day, ((None, float(table.value("odrc.scarcity.price_usd_mw", day))),))


def _builder(kind: str, region: str) -> Builder:
    seg = KINDS[kind]
    prefix = f"odrc.{seg}.{region}"
    if kind == "t30" and region == "nyca":
        reads = (*(f"odrc.t30.nyca.bp{i}_mw" for i in range(1, 9)),
                 *(f"odrc.t30.nyca.step{i}.price_usd_mw" for i in range(1, 10)),
                 *(f"odrc.t30.nyca_legacy.bp{i}_mw" for i in range(1, 4)),
                 *(f"odrc.t30.nyca_legacy.step{i}.price_usd_mw" for i in range(1, 5)))
    else:
        reads = (f"{prefix}.price_usd_mw",)
    optional = (f"{prefix}.urr_band_price_usd_mw", "reserves.urr.enabled", "reserves.urr.dam_applies_to",
                "reserves.urr.rt_applies_to")
    if kind == "t30" and region == "seny":
        optional += ("odrc.t30.seny.incr_step.max_mw", "odrc.t30.seny.incr_step.price_usd_mw")
    cid = curve_id(kind, region)
    return Builder(cid, lambda table, day, urr_mw=0.0, process=None, seny_incr_mw=None, _c=cid:
                   curve(table, _c, day, urr_mw, process, seny_incr_mw), reads,
                   doc=f"{kind} demand curve for {region.upper()}", optional=optional)


BUILDERS = tuple(_builder(k, r) for k in KINDS for r in REGIONS)
