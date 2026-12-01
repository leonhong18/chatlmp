"""System adapters: market totals, virtual transactions, generator output, intertie scheduling limits, transmission
interface limits and the Global Adjustment.

| Adapter | Report | Format (the published report format) |
|---|---|---|
| `totals` | `DATotals` | `Energies/HourlyEnergy` (`DeliveryHour`, `MQ` of `MarketQuantity`, `EnergyMW`); every section of the same shape is read |
| `virtual_transactions` | `DAVirtualTransactions` | `DayAheadVT`: `ZonalTransactions` (`ZoneName`, `HourlyTransactions` of `DeliveryHour`, `Transactions` (`Type`, `Value`)) and `VTTotals` (`HourlyTotalTransactions`) |
| `generator_output` | `GenOutputCapability` | `IMODocument`; `Generators/Generator` (`GeneratorName`, `FuelType`, `Outputs`, `Capabilities`, `Capacities`, each of `Hour`, `EnergyMW`); an hour with no `EnergyMW` is missing, not zero |
| `intertie_limits` | `DAIntertieSchedLimits2` | `IntertieZonalEnergies` (`IntertieZoneName`, `HourlyEnergy` of `DeliveryHour`, `EnergyMW`) |
| `interface_limits` | `TxLimitsAllInService0to34Days` | `TransmissionFacilityData` (`TransmissionFacility`, `InterfaceData` of `InterfaceName`, `IssueDate`, `StartDate`, `EndDate`, `OperatingLimit`, `Comments`) |
| `global_adjustment` | `GlobalAdjustment` | `TradeMonth`, `GAValues` (each child a named rate, C$/MWh) |

Generator names are IESO's published unit names. They are public; the rule against attributing masked offers does
not apply (IESO publishes no offers), but nothing here links a unit to an offer.

The validity times of `interface_limits` (`IssueDate`, `StartDate`, `EndDate`) are kept as naive wall times: the
report does not say EST or EPT (an open item, as for every creation stamp).
"""
from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import date, datetime
from pathlib import Path

from . import files as F
from .prices import _fname, _need_day
from .result import Parsed, finish

HOURS = set(range(1, 25))
# days a TxLimits snapshot's DateRangeStart may lie from the day in its name: a snapshot's range can start the day
# before the day its name carries, so one day of slack is allowed
TX_START_SLACK = 1


@dataclass(frozen=True)
class Total:
    interval_end: datetime
    seconds: int
    section: str
    quantity: str
    mw: float


@dataclass(frozen=True)
class VirtualTotal:
    """Virtual transactions MW at a virtual hub (`zone`, e.g. `EAST:HUB`), or over all hubs (`zone` None)."""

    interval_end: datetime
    seconds: int
    zone: str | None
    kind: str
    mw: float


@dataclass(frozen=True)
class GeneratorHour:
    """One unit-hour: output, capability and available capacity (MW); None where IESO published no value."""

    interval_end: datetime
    seconds: int
    generator: str
    fuel: str
    output_mw: float | None
    capability_mw: float | None
    available_mw: float | None


@dataclass(frozen=True)
class IntertieLimit:
    """A day-ahead intertie zone's scheduling limit in one hour. ±9999 is published where no limit applies
    (inferred from the files read: such rows carry exactly ±9999); `bounded` is False for them."""

    interval_end: datetime
    seconds: int
    zone: str
    mw: float

    @property
    def bounded(self) -> bool:
        return abs(self.mw) < 9999


@dataclass(frozen=True)
class InterfaceLimit:
    facility: str
    interface: str
    issued: datetime | None
    start: datetime | None
    end: datetime | None
    limit_mw: float
    comments: str = ""


@dataclass(frozen=True)
class MonthlyRate:
    month: date
    name: str
    value: float


def _hourly(rep: F.XmlReport, day: date, parent, hour_tag: str, where: str) -> int:
    he = F.integer(F.text(parent, hour_tag, where), f"{where} <{hour_tag}>")
    F.hour_end(day, he)  # range check
    return he


def totals(path: Path | str, strict: bool = True) -> Parsed:
    """Parse DATotals: every `<Section>/<Hourly*>` holding `DeliveryHour` and `MQ` rows. Each section must cover
    hours 1 to 24 with the same quantities in every hour."""
    fname = _fname(path)
    rep = F.read_xml(path, doc_id=fname.report if fname else None)
    F.check_day(rep.name, rep.header.day, fname.day if fname else None)
    day = _need_day(rep)
    records, issues = [], []
    for sec in rep.body:
        sname = F.local(sec.tag)
        if not len(sec):
            continue
        by_hour: dict[int, set] = {}
        for h in sec:
            where = f"{rep.name} {sname}"
            he = _hourly(rep, day, h, "DeliveryHour", where)
            if he in by_hour:
                raise F.ParseError(f"{where}: hour {he} repeated")
            qs = by_hour[he] = set()
            for mq in F.children(h, "MQ"):
                q = F.text(mq, "MarketQuantity", where)
                v = F.number(F.opt_text(mq, "EnergyMW"), f"{where} hour {he} {q}")
                if q in qs:
                    raise F.ParseError(f"{where}: hour {he} repeats {q!r}")
                qs.add(q)
                if v is None:
                    issues.append(f"{where}: hour {he} {q!r} has no value")
                    continue
                records.append(Total(F.hour_end(day, he), F.HOUR_SECONDS, sname, q, v))
        if set(by_hour) != HOURS:
            issues.append(f"{rep.name} {sname}: missing hour(s) {sorted(HOURS - set(by_hour))}")
        if len({frozenset(q) for q in by_hour.values()}) > 1:
            issues.append(f"{rep.name} {sname}: hours list different quantities")
    if not records:  # a body of only its date is an empty or cut file, never "no totals"
        issues.append(f"{rep.name}: the body holds no hourly section with a value")
    return finish(path, rep.header.report, rep.header, records, issues, strict,
                  reports=("DATotals",))


def virtual_transactions(path: Path | str, strict: bool = True) -> Parsed:
    """Parse DAVirtualTransactions: per hub and over all hubs, each hour 1 to 24 once."""
    fname = _fname(path)
    rep = F.read_xml(path, doc_id=fname.report if fname else None)
    vt = F.child(rep.body, "DayAheadVT", rep.name)
    day = F.parse_day(F.text(vt, "DeliveryDate", rep.name), f"{rep.name} <DeliveryDate>")
    F.check_day(rep.name, day, fname.day if fname else None)
    records, issues = [], []

    def hours(parent, zone, hour_tag, tx_tag, where):
        seen = set()
        for h in F.children(parent, hour_tag):
            he = _hourly(rep, day, h, "DeliveryHour", where)
            if he in seen:
                raise F.ParseError(f"{where}: hour {he} repeated")
            seen.add(he)
            for t in F.children(h, tx_tag):
                kind = F.text(t, "Type", where)
                v = F.number(F.opt_text(t, "Value"), f"{where} hour {he} {kind}")
                if v is None:
                    issues.append(f"{where}: hour {he} {kind!r} has no value")
                    continue
                records.append(VirtualTotal(F.hour_end(day, he), F.HOUR_SECONDS, zone, kind, v))
        if seen != HOURS:
            issues.append(f"{where}: missing hour(s) {sorted(HOURS - seen)}")

    zones = set()
    for z in F.children(vt, "ZonalTransactions"):
        name = F.text(z, "ZoneName", rep.name)
        if name in zones:
            raise F.ParseError(f"{rep.name}: zone {name!r} repeated")
        zones.add(name)
        hours(z, name, "HourlyTransactions", "Transactions", f"{rep.name} {name}")
    for t in F.children(vt, "VTTotals"):
        hours(t, None, "HourlyTotalTransactions", "TotalTransactions", f"{rep.name} totals")
    return finish(path, rep.header.report, replace(rep.header, day=day), records, issues, strict,
                  reports=("DAVirtualTransactions",), zones=sorted(zones))


def generator_output(path: Path | str, strict: bool = True) -> Parsed:
    """Parse GenOutputCapability (one file per day, re-issued through the day: a version holds the hours so far).
    Every generator must list the same hours in all three series, without repeats; the hours present are in
    `meta["hours"]`, and fewer than 24 marks a partial version."""
    fname = _fname(path)
    rep = F.read_xml(path, doc_id=fname.report if fname else None, day_tags=("Date",))
    F.check_day(rep.name, rep.header.day, fname.day if fname else None)
    day = _need_day(rep)
    gens = F.child(rep.body, "Generators", rep.name)
    records, issues, all_hours, names = [], [], set(), set()
    series = (("Outputs", "Output"), ("Capabilities", "Capability"), ("Capacities", "AvailCapacity"))
    for g in F.children(gens, "Generator"):
        name = F.text(g, "GeneratorName", rep.name)
        where = f"{rep.name} {name}"
        if name in names:
            raise F.ParseError(f"{rep.name}: generator {name!r} repeated")
        names.add(name)
        fuel = F.opt_text(g, "FuelType") or ""
        vals = []
        for outer, inner in series:
            per: dict[int, float | None] = {}
            for e in F.children(F.child(g, outer, where), inner):
                he = _hourly(rep, day, e, "Hour", f"{where} {outer}")
                if he in per:
                    raise F.ParseError(f"{where} {outer}: hour {he} repeated")
                per[he] = F.number(F.opt_text(e, "EnergyMW"), f"{where} {outer} hour {he}")
            vals.append(per)
        hs = set(vals[0])
        if any(set(v) != hs for v in vals[1:]):
            issues.append(f"{where}: the output, capability and capacity series list different hours")
        all_hours |= hs
        for he in sorted(hs):
            records.append(GeneratorHour(F.hour_end(day, he), F.HOUR_SECONDS, name, fuel,
                                         *(v.get(he) for v in vals)))
    if not names:
        issues.append(f"{rep.name}: no generators")
    hours = sorted(all_hours)
    if hours and hours != list(range(1, len(hours) + 1)):
        issues.append(f"{rep.name}: hours {hours} are not 1..{len(hours)}")
    return finish(path, rep.header.report, rep.header, records, issues, strict,
                  reports=("GenOutputCapability",), partial=len(hours) < 24,
                  hours=hours)


def intertie_limits(path: Path | str, strict: bool = True) -> Parsed:
    """Parse DAIntertieSchedLimits2: each zone's limit for hours 1 to 24, once each."""
    fname = _fname(path)
    rep = F.read_xml(path, doc_id=fname.report if fname else None)
    F.check_day(rep.name, rep.header.day, fname.day if fname else None)
    day = _need_day(rep)
    records, issues, zones = [], [], set()
    for z in F.children(rep.body, "IntertieZonalEnergies"):
        name = F.text(z, "IntertieZoneName", rep.name)
        where = f"{rep.name} {name}"
        if name in zones:
            raise F.ParseError(f"{rep.name}: zone {name!r} repeated")
        zones.add(name)
        seen = set()
        for h in F.children(z, "HourlyEnergy"):
            he = _hourly(rep, day, h, "DeliveryHour", where)
            if he in seen:
                raise F.ParseError(f"{where}: hour {he} repeated")
            seen.add(he)
            v = F.number(F.opt_text(h, "EnergyMW"), f"{where} hour {he}")
            if v is None:
                issues.append(f"{where}: hour {he} has no value")
                continue
            records.append(IntertieLimit(F.hour_end(day, he), F.HOUR_SECONDS, name, v))
        if seen != HOURS:
            issues.append(f"{where}: missing hour(s) {sorted(HOURS - seen)}")
    return finish(path, rep.header.report, rep.header, records, issues, strict,
                  reports=("DAIntertieSchedLimits2",), zones=sorted(zones))


def _wall(v: str | None, where: str) -> datetime | None:
    if not v:
        return None
    try:
        return datetime.fromisoformat(v)
    except ValueError as e:
        raise F.ParseError(f"{where}: {v!r} is not a timestamp") from e


def interface_limits(path: Path | str, strict: bool = True) -> Parsed:
    """Parse a transmission interface limits XML (a snapshot of limits in force over a date range). Its
    `DateRangeStart` must be within `TX_START_SLACK` of the day in its name: a misfiled or stale snapshot under a
    current name is refused."""
    fname = _fname(path)
    rep = F.read_xml(path, doc_id=fname.report if fname else None, day_tags=("DateRangeStart",))
    start_day = rep.header.day
    if start_day is None:
        raise F.ParseError(f"{rep.name}: no <DateRangeStart>")
    if fname and fname.day and abs((start_day - fname.day).days) > TX_START_SLACK:
        raise F.ParseError(f"{rep.name}: its range starts {start_day} but its name says {fname.day}: a misfiled or "
                           "stale snapshot")
    records, issues = [], []
    for fac in F.children(rep.body, "TransmissionFacilityData"):
        facility = F.text(fac, "TransmissionFacility", rep.name)
        for d in F.children(fac, "InterfaceData"):
            name = F.text(d, "InterfaceName", f"{rep.name} {facility}")
            where = f"{rep.name} {facility} {name!r}"
            lim = F.number(F.opt_text(d, "OperatingLimit"), f"{where} <OperatingLimit>")
            if lim is None:
                issues.append(f"{where}: no operating limit")
                continue
            start, end = _wall(F.opt_text(d, "StartDate"), where), _wall(F.opt_text(d, "EndDate"), where)
            if start and end and end < start:
                issues.append(f"{where}: ends ({end}) before it starts ({start})")
            records.append(InterfaceLimit(facility, name, _wall(F.opt_text(d, "IssueDate"), where), start, end,
                                          lim, F.opt_text(d, "Comments") or ""))
    if not records and not issues:
        issues.append(f"{rep.name}: no interfaces")
    return finish(path, rep.header.report, rep.header, records, issues, strict,
                  reports=("TxLimitsAllInService0to34Days",),
                  range_end=F.opt_text(rep.body, "DateRangeEnd"))


def global_adjustment(path: Path | str, strict: bool = True) -> Parsed:
    """Parse the Global Adjustment report: one record per named rate of the trade month. The Global Adjustment is
    outside the market and outside every LMP (AGENTS.md); it is recorded for the all-in cost view only."""
    fname = _fname(path)
    rep = F.read_xml(path, doc_id=fname.report if fname else None, day_tags=("TradeMonth",))
    month = rep.header.day
    if month is None:
        raise F.ParseError(f"{rep.name}: no <TradeMonth>")
    if fname and fname.month and fname.month != month:
        raise F.ParseError(f"{rep.name}: the file is for {month:%Y-%m} but its name says {fname.month:%Y-%m}")
    records = []
    for v in F.child(rep.body, "GAValues", rep.name):
        x = F.number(v.text, f"{rep.name} <{F.local(v.tag)}>")
        if x is not None:
            records.append(MonthlyRate(month, F.local(v.tag), x))
    issues = [] if records else [f"{rep.name}: no rates"]
    return finish(path, rep.header.report, rep.header, records, issues, strict,
                  reports=("GlobalAdjustment",))
