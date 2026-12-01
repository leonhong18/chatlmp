"""The market-specific ops of IESO: `ieso.interties`, `ieso.oemp` and `ieso.import` (everything else is a generic
`markets.*` op with `--market ieso`).

`ieso.interties` and `ieso.oemp` only read files that `IesoData` already lists: nothing is written beyond the result,
so `side_effects=False`. `hash_extra` stamps every file read (name, size, modification time) and the parameter tables.
`ieso.import` copies reports you downloaded yourself into the files folder (`data.imports`): it writes, so
`side_effects=True`. No op contacts a host.

**The contract.** A missing report refuses with `unavailable` (exit 4) and says what is missing and how to fill it
(download the report and `chatlmp ieso import` it); a window with no file at all is `not_found` (exit 3).
`--start` means those calendar days: a day with no file, a broken day, or a day before the market's start is reported
in `days_without_data` and the other days still answer. A broken optional file (limits, Global Adjustment, the energy
file a reference price is joined from) costs a note, never the day's prices. Cancellation between days returns the
days so far with `partial` true.

**The help.** `notes.OP_STATEMENTS` lists what each op's help must state. An example's trailing comment states it next
to a runnable command, since agents read help from outside the repository. The generic `markets.*` ops take IESO's
statements through `IesoData.notes`, never by an edit to the op.
"""
from __future__ import annotations

import datetime as dt
import os
from typing import Any

from chatlmp.agent.errors import AgentError
from chatlmp.agent.ops import Input, Output, register
from chatlmp_markets.commands import common as K
from chatlmp_markets.commands.common import num
from pydantic import Field, field_validator

from .. import MARKET_ID, PARAMS
from ..data.market_data import _zone_of
from ..notes import OP_STATEMENTS, STATEMENTS
from ..reports import ATTRIBUTION, DOWNLOAD_URL, TERMS_CODE

GROUP = "markets"
INTERTIE = "DAHourlyIntertieLMP"
LIMITS = "DAIntertieSchedLimits2"
ENERGY = "DAHourlyEnergyLMP"
OZP = "DAHourlyOntarioZonalPrice"
GA = "GlobalAdjustment"
MAX_DAYS = 366  # a year of days per call: your files may hold more than the site keeps online
GA_RATES = ("FirstEstimateRate",)  # the only rate name read in a real file: any other gets no all-in cost, and a note
READS = ("prices",)  # what `synthetic_mark` is asked about
# The engine's op that leads a result with what must be read first and does nothing else. `K.MarketOp` adds to that a market's
# statements on a generic op: these ops already carry theirs in their examples, and take no --market to fill `market_notes`.
LeadingOp = K.ReadFirstOp


def _market():
    return K.market(MARKET_ID)


def _no_report(report: str, what: str) -> AgentError:
    """`unavailable`: no file of `report` at all, with how to supply one."""
    from ..data.imports import files_root
    from ..data.market_data import gate_note

    return AgentError("unavailable", f"no {what} is available: no {report} file was found{gate_note()}",
                      f"download PUB_{report} files from {DOWNLOAD_URL}{report}/ yourself and run `chatlmp ieso import "
                      "--files PATH`; nothing here contacts IESO",
                      {"market": MARKET_ID, "needs": report, "files": str(files_root())})


def _window(data, report: str, what: str, start: dt.date | None, n: int) -> tuple[list[dt.date], list[dict]]:
    """(the days to read, the days asked for that have no file). Without `start`: the last `n` days with a file. With
    it: exactly those `n` calendar days, so a gap is reported and never filled from a later day."""
    have = data.report_days(report)
    if not have:
        raise _no_report(report, what)
    if start is None:
        return have[-n:], []
    asked = [start + dt.timedelta(days=i) for i in range(min(n, (dt.date.max - start).days + 1))]
    present = set(have)
    days = [d for d in asked if d in present]
    if not days:
        raise AgentError("not_found", f"no {report} file from {start} for {n} day(s)",
                         f"its days run from {have[0]} to {have[-1]} ({len(have)} days); omit --start for the last",
                         {"market": MARKET_ID, "first": have[0].isoformat(), "last": have[-1].isoformat()})
    return days, [{"day": d.isoformat(), "reason": f"no {report} file for this day"} for d in asked if d not in present]


def _gone(day: dt.date) -> dict:
    return {"day": day.isoformat(), "reason": "its file is gone since the folder was listed"}


def _table():
    from chatlmp_markets.params import load

    return load(PARAMS, market=MARKET_ID)


def _before_market(table, day: dt.date) -> dt.date | None:
    """The renewed market's first day when `day` is before it (the time-base row's start), else None."""
    start = table.history("timeline.time_base")[0].effective_from
    return start if day < start else None


class WindowIn(Input):
    start: dt.date | None = Field(None, description="the first day, YYYY-MM-DD (default: the last --days days)")
    days: int = Field(1, ge=1, le=MAX_DAYS, description="how many days")
    limit: int = Field(200, ge=1, le=100000, description="hour rows shown (the zone or day summaries are complete)")


class WindowOut(Output):
    synthetic: str | None = Field(None, description=K.SYNTHETIC_HELP)
    market: str
    currency: str = Field(description="ISO 4217 code of every price in this result: CAD, Canadian dollars (written C$). "
                                      "Nothing is converted, so never read one as US dollars")
    days: list[str] = Field(description="the days read, oldest first")
    days_without_data: list[dict] = Field(description="days asked but not read, each with the reason")
    notes: list[str]
    attribution: str = Field(description="the notice IESO requires on anything reproduced from this result")
    partial: bool | None = Field(None, description="cancelled: the days finished so far")


# ---- ieso.interties ------------------------------------------------------------------------------------------------
class IntertiesIn(WindowIn):
    zone: str | None = Field(None, max_length=64, description="only this intertie zone, for example PQBE")
    hour: int | None = Field(None, ge=1, le=24, description="only this EST hour-ending, 1 to 24")


class IntertiesOut(WindowOut):
    zones: list[dict] = Field(description="per intertie zone: locations, hours, the ICP's min, mean and max, hours with "
                                          "external congestion or a NISL price, and its scheduling limits (<zone>N and "
                                          "<zone>X as the file names them; a published ±9999 is read as no limit)")
    other_limits: dict = Field(description="scheduling limits that belong to no single zone, as the file names them "
                               "(a limit shared by several zones, named <ZONE>+<ZONE> then N or X, e.g. the invented "
                               "XASI+XBSIN); with --zone, those naming it")
    hours: list[dict] = Field(description="per location-hour: LMP, reference, loss, congestion, external congestion, "
                                          "NISL, ICP, the internal border price and the identity residual, largest "
                                          "|ICP| first")
    total: int = Field(description="hour rows matched (before --limit)")


def _shared_with(name: str) -> list[str]:
    """The zones a limit name covers: the invented `XASI+XBSIN` is XASI and XBSI (the last letter is the limit's
    direction; the format, not a real limit)."""
    return name[:-1].split("+")


def _limit_row(rows: list) -> dict:
    bounded = [r.mw for r in rows if r.bounded]
    return {"hours": len(rows), "bounded_hours": len(bounded), "min_mw": num(min(bounded)) if bounded else None,
            "max_mw": num(max(bounded)) if bounded else None}


def run_interties(inp: IntertiesIn, ctx) -> dict:
    from ..rules import interchange as X

    m, d = _market(), K.data(_market())
    days, without = _window(d, INTERTIE, "day-ahead intertie price", inp.start, inp.days)
    table = _table()
    rows, limits, read, notes = [], {}, [], []
    cancelled = False
    known: dict[str, X.Zone] = {}
    all_zones: set[str] = set()
    for i, day in enumerate(days):
        if ctx.cancelled():
            cancelled = True
            break
        first = _before_market(table, day)
        if first:
            without.append({"day": day.isoformat(), "reason": f"before the renewed market's start ({first})"})
            continue
        try:
            records = d.intertie_prices(day)
        except AgentError as e:
            if e.code != "unavailable":
                raise
            without.append({"day": day.isoformat(), "reason": e.message})
            continue
        if not records:
            without.append(_gone(day))
            continue
        try:
            known.update({z.id: z for z in X.zones(r.location for r in records)})
        except ValueError as e:  # a location not shaped <REGION>.<STATION>_<ZONE>: the zones' details stay null
            notes.append(f"{day}: the intertie zones' details are missing: {e}")
        read.append(day)
        try:
            lim = d.intertie_limits(day)
        except AgentError as e:
            if e.code != "unavailable":
                raise
            lim = None
            notes.append(f"{day}: the scheduling limits are missing: {e.message}")
        else:
            if lim is None:
                notes.append(f"{day}: no {LIMITS} file, so the scheduling limits are missing")
        for r in lim or ():
            if inp.hour is None or d.hour_ending(r.interval_end) == inp.hour:
                limits.setdefault(r.zone, []).append(r)
        for r in records:
            zone = _zone_of(r.location)
            all_zones.add(zone)
            he = d.hour_ending(r.interval_end)
            if (inp.zone is not None and zone != inp.zone) or (inp.hour is not None and he != inp.hour):
                continue
            icp = X.icp(r.ext_congestion, r.nisl)
            residual = None if r.reference is None else r.lmp - (r.reference + r.loss + r.congestion + icp)
            rows.append({"day": day.isoformat(), "hour_ending": he, "interval_end": K.iso(r.interval_end),
                         "location": r.location, "zone": zone, "lmp": num(r.lmp), "reference": num(r.reference),
                         "loss": num(r.loss), "congestion": num(r.congestion), "ext_congestion": num(r.ext_congestion),
                         "nisl": num(r.nisl), "icp": num(icp), "internal_lmp": num(r.lmp - icp),
                         "identity_residual": num(residual, 4), "flags": list(r.flags)})
        if ctx.progress:
            ctx.progress(i + 1, len(days))
    if not read and not cancelled:
        raise AgentError("unavailable", f"no day of the window could be read ({without[0]['reason'] if without else 'none'})",
                         "fix or replace the files named in details", {"market": MARKET_ID, "days": without})
    if inp.zone is not None and read and not rows:
        raise AgentError("not_found", f"no intertie zone {inp.zone!r} in these files",
                         f"zones here: {', '.join(sorted({_zone_of(r.location) for r in d.intertie_prices(read[-1])}))}")
    if any(r["reference"] is None for r in rows):
        notes.append(f"the reference price is missing where the day has no usable {ENERGY} file: identity_residual is null")
    zones: dict[str, dict[str, Any]] = {}
    for r in rows:
        z = zones.setdefault(r["zone"], {"zone": r["zone"], "locations": set(), "hours": 0, "icps": [], "ext": 0, "nisl": 0})
        z["locations"].add(r["location"])
        z["hours"] += 1
        z["icps"].append(r["icp"])
        z["ext"] += bool(r["ext_congestion"])
        z["nisl"] += bool(r["nisl"])
    out_zones = []
    for z in sorted(zones.values(), key=lambda v: v["zone"]):
        spec = known.get(z["zone"])
        out_zones.append({"zone": z["zone"], "interconnection": spec.interconnection if spec else None,
                          "own_proxy": spec.reference if spec else None, "locations": sorted(z["locations"]),
                          "hours": z["hours"], "icp_min": num(min(z["icps"])), "icp_mean": num(sum(z["icps"]) / len(z["icps"])),
                          "icp_max": num(max(z["icps"])), "hours_external_congestion": z["ext"], "hours_nisl": z["nisl"],
                          "limits": {k: _limit_row(v) for k, v in sorted(limits.items()) if k in (f"{z['zone']}N", f"{z['zone']}X")}})
    rows.sort(key=lambda r: (-abs(r["icp"] or 0), r["day"], r["hour_ending"], r["location"]))
    own = {f"{z}{end}" for z in all_zones for end in "NX"}
    other = {k: _limit_row(v) for k, v in sorted(limits.items()) if k not in own and
             (inp.zone is None or inp.zone in _shared_with(k))}
    without.sort(key=lambda w: w["day"])
    out = {"market": MARKET_ID, "currency": m.currency, "days": [x.isoformat() for x in read], "days_without_data": without,
           "notes": [*notes, STATEMENTS["attribution"]], "attribution": ATTRIBUTION, "zones": out_zones, "other_limits": other,
           "hours": rows[: inp.limit], "total": len(rows)}
    if cancelled:
        out["partial"] = True
    out["provenance"] = _provenance(ctx, m, d, [INTERTIE, LIMITS, ENERGY], read, [])
    return K.plain(out)


def _provenance(ctx, m, d, reports: list[str], read: list[dt.date], assumed: list[str]) -> dict:
    """The provenance block. `inputs.published` lists the reports that had a file on the days read; nothing these ops
    use is inferred, so `inputs.inferred` is empty, and `inputs.assumed` is what the caller supplied and the op used."""
    prov = K.provenance(ctx, m, {"days": [x.isoformat() for x in read], "files": d.stamp(reports, read)},
                        [TERMS_CODE], reads=READS)
    prov["inputs"] = {"published": [r for r in reports if d.stamp([r], read)], "inferred": [], "assumed": assumed}
    return prov


def _extra(reports: list[str], report: str, what: str):
    """`hash_extra`: the market's definition, the window as resolved, every file of it, the parameter tables and the
    result's terms code."""

    def stamp(inp) -> dict:
        m = _market()
        d = K.data(m)
        out: dict[str, Any] = {"market": K.market_stamp(m), "params": K.file_stamp(PARAMS), "terms": TERMS_CODE,
                               "synthetic": K.synthetic_state(m, *READS)}  # the warning is part of the answer
        try:
            days, _ = _window(d, report, what, inp.start, inp.days)
        except AgentError:
            return out  # the op refuses with the reason
        out["days"] = [x.isoformat() for x in days]
        out["files"] = d.stamp(reports, days)
        return out

    return stamp


def _help(name: str, *commands: str) -> list[str]:
    """Runnable examples, each followed by one statement this op must carry (`notes.OP_STATEMENTS`)."""
    notes = OP_STATEMENTS[name]
    cmds = [*commands, *([commands[-1]] * max(0, len(notes) - len(commands)))]
    return [c if i >= len(notes) else f"{c}  # {STATEMENTS[notes[i]]}" for i, c in enumerate(cmds)]


register(LeadingOp("ieso.interties", "IESO intertie zones on a day: the intertie LMP split into reference, loss, internal "
            "congestion, external congestion and NISL, the intertie congestion price and the scheduling limits",
            IntertiesIn, run_interties, output=IntertiesOut, group=GROUP, side_effects=False,
            hash_extra=_extra([INTERTIE, LIMITS, ENERGY], INTERTIE, "day-ahead intertie price"),
            examples=_help("ieso.interties", "chatlmp ieso interties", "chatlmp ieso interties --start 2026-11-06 --days 7",
                           "chatlmp ieso interties --zone PQBE --hour 18", "chatlmp ieso interties --limit 500"),
            next=["chatlmp markets decompose --market ieso",
                  "chatlmp markets params --market ieso --prefix data_terms.", "chatlmp ieso oemp"]))


# ---- ieso.oemp ------------------------------------------------------------------------------------------------------
class OempIn(WindowIn):
    lfda: float | None = Field(None, ge=-2000, le=2000, description="assume this load forecast deviation adjustment in "
                                                                    "C$/MWh: IESO's LFDA files are not parsed yet, so "
                                                                    "without it OEMP is not computed")
    other: float | None = Field(None, ge=-2000, le=2000, description="assumed other charges in C$/MWh, for the all-in cost")


class OempOut(WindowOut):
    daily: list[dict] = Field(description="per day: the DA Ontario Zonal Price's mean, min and max, the mean OEMP when "
                                          "an LFDA is given, and the all-in cost by line with the Global Adjustment "
                                          "labelled out of market")
    hours: list[dict] = Field(description="per hour: DA OZP, its loss and congestion, LFDA and OEMP (null without an LFDA)")
    total: int = Field(description="hour rows read (before --limit)")
    lfda: dict = Field(description="where the LFDA came from: given, or why it is missing")
    global_adjustment: list[dict] = Field(description="per month: every published Class B rate, the rate used and the "
                                                      "out-of-market label; always separate from the market price")


def _ga_rate(rates: list) -> Any:
    by = {r.name: r for r in rates}
    return next((by[n] for n in GA_RATES if n in by), None)


def run_oemp(inp: OempIn, ctx) -> dict:
    from ..rules import settlement as Z

    m, d = _market(), K.data(_market())
    days, without = _window(d, OZP, "day-ahead Ontario Zonal Price", inp.start, inp.days)
    table = _table()
    hours, daily, read, notes, months = [], [], [], [], {}
    cancelled = False
    for i, day in enumerate(days):
        if ctx.cancelled():
            cancelled = True
            break
        first = _before_market(table, day)
        if first:
            without.append({"day": day.isoformat(), "reason": f"before the renewed market's start ({first})"})
            continue
        month = day.replace(day=1)
        try:
            records = d.zonal_prices(day)
        except AgentError as e:
            if e.code != "unavailable":
                raise
            without.append({"day": day.isoformat(), "reason": e.message})
            continue
        if not records:
            without.append(_gone(day))
            continue
        if month not in months:
            try:
                months[month] = d.global_adjustment(month)
            except AgentError as e:
                if e.code != "unavailable":
                    raise
                months[month] = None
                notes.append(f"{month:%Y-%m}: the Global Adjustment is missing: {e.message}")
        read.append(day)
        rate = _ga_rate(months[month]) if months[month] else None
        for r in records:
            oemp = None if inp.lfda is None else Z.oemp(r.price, inp.lfda)
            hours.append({"day": day.isoformat(), "hour_ending": d.hour_ending(r.interval_end),
                          "interval_end": K.iso(r.interval_end), "da_ozp": num(r.price), "loss": num(r.loss),
                          "congestion": num(r.congestion), "lfda": num(inp.lfda), "oemp": num(oemp), "flag": r.flag})
        ps = [r.price for r in records]
        row: dict[str, Any] = {"day": day.isoformat(), "hours": len(ps), "ozp_mean": num(sum(ps) / len(ps)),
                               "ozp_min": num(min(ps)), "ozp_max": num(max(ps)), "oemp_mean": None, "all_in": None}
        if inp.lfda is not None:
            row["oemp_mean"] = num(sum(Z.oemp(p, inp.lfda) for p in ps) / len(ps))
            if rate is not None:
                row["all_in"] = K.rounded(Z.all_in(table, day, sum(ps) / len(ps), inp.lfda, rate.value, inp.other or 0.0))
                row["all_in"]["labels"] = {"global_adjustment": "out of market"}
                row["all_in"]["other_is"] = "assumed" if inp.other is not None else "zero (no other charges given)"
        daily.append(row)
        if ctx.progress:
            ctx.progress(i + 1, len(days))
    if not read and not cancelled:
        raise AgentError("unavailable", f"no day of the window could be read ({without[0]['reason'] if without else 'none'})",
                         "fix or replace the files named in details", {"market": MARKET_ID, "days": without})
    ga_rows = []
    for mo, rates in sorted(months.items()):
        rate = _ga_rate(rates) if rates else None
        if rates and rate is None:
            notes.append(f"{mo:%Y-%m}: no all-in cost: the {GA} file lists {', '.join(r.name for r in rates)}, and only "
                         f"{', '.join(GA_RATES)} has been read in a real file")
        elif rate is None:
            notes.append(f"{mo:%Y-%m}: no usable {GA} file, so no all-in cost")
        ga_rows.append({"month": f"{mo:%Y-%m}", "rates": {r.name: num(r.value) for r in rates or ()},
                        "used": rate.name if rate else None, "label": "out of market"})
    lfda = ({"status": "given", "value": num(inp.lfda), "source": "assumed by the caller"} if inp.lfda is not None else
            {"status": "missing", "reason": "IESO's LFDA reports (HourlyLFDALTD, MonthlyLFDA) are recorded raw: no real "
                                            "file has been read, so no adapter parses them yet",
             "fix": "pass --lfda <C$/MWh> to assume one; provenance.inputs.assumed then lists it"})
    if inp.lfda is None:
        notes.append("OEMP is not computed: it is DA OZP plus LFDA, and the LFDA is missing (see `lfda`)")
    hours.sort(key=lambda r: (r["day"], r["hour_ending"]))
    without.sort(key=lambda w: w["day"])
    out = {"market": MARKET_ID, "currency": m.currency, "days": [x.isoformat() for x in read], "days_without_data": without,
           "notes": [*notes, STATEMENTS["attribution"]], "attribution": ATTRIBUTION, "daily": daily, "hours": hours[: inp.limit],
           "total": len(hours), "lfda": lfda,
           "global_adjustment": ga_rows}
    if cancelled:
        out["partial"] = True
    used = [("lfda", inp.lfda)] + ([("other", inp.other)] if inp.lfda is not None else [])  # no all-in without an LFDA
    out["provenance"] = _provenance(ctx, m, d, [OZP, GA], read, [k for k, v in used if v is not None])
    return K.plain(out)


register(LeadingOp("ieso.oemp", "IESO's load price on a day: the DA Ontario Zonal Price, the Ontario Electricity Market Price "
            "(DA OZP + LFDA) and the all-in cost by line, with the Global Adjustment labelled out of market",
            OempIn, run_oemp, output=OempOut, group=GROUP, side_effects=False,
            hash_extra=_extra([OZP, GA], OZP, "day-ahead Ontario Zonal Price"),
            examples=_help("ieso.oemp", "chatlmp ieso oemp", "chatlmp ieso oemp --start 2026-11-06 --days 7",
                           "chatlmp ieso oemp --lfda 1.25", "chatlmp ieso oemp --lfda 1.25 --other 18.4"),
            next=["chatlmp markets decompose --market ieso", "chatlmp markets params --market ieso --prefix settlement.",
                  "chatlmp ieso interties"]))


# ---- ieso.import ----------------------------------------------------------------------------------------------------
class ImportIn(Input):
    # Not required by the model, so the CLI takes it as the repeatable `--files` flag (a required `files` would be
    # positional); the validator still refuses an empty list.
    files: list[str] = Field(default_factory=list, max_length=10000, validate_default=True,
                             description="files you downloaded from IESO's public reports, or folders of them (their files, "
                                         "not their subfolders; repeat --files for each), e.g. "
                                         "`--files PUB_DAHourlyEnergyLMP_20261106.csv`")
    limit: int = Field(500, ge=1, le=100000, description="file rows shown (the counts are complete)")

    @field_validator("files")
    @classmethod
    def _some(cls, v: list[str]) -> list[str]:
        if not v:
            raise ValueError("name at least one file or folder: --files <path> (repeatable)")
        return v


class ImportOut(Output):
    market: str
    files_folder: str = Field(description="where the files were copied: $CHATLMP_IESO_FILES, else "
                                          "$CHATLMP_DATA/ieso/files")
    counts: dict = Field(description="files per status: imported, unchanged, refused")
    files: list[dict] = Field(description="per file: file, source, report, status (imported, unchanged or refused), the "
                                          "reason, and the path it was copied to")
    total: int = Field(description="files considered (before --limit)")
    notes: list[str]
    attribution: str = Field(description="the notice IESO requires on anything reproduced from these files")
    partial: bool | None = Field(None, description="cancelled: the paths finished so far")


def run_import(inp: ImportIn, ctx) -> dict:
    d = K.data(_market())  # IesoData: `import_files` is the hook the shared layer's `markets import` calls too
    root = d.files_dir()
    rows: list[dict] = []
    for i, p in enumerate(inp.files):
        if ctx.cancelled():
            break
        rows += d.import_files([p])["files"]
        if ctx.progress:
            ctx.progress(i + 1, len(inp.files))
    counts = {s: sum(r["status"] == s for r in rows) for s in ("imported", "unchanged", "refused")}
    notes = [STATEMENTS["terms"], STATEMENTS["retention"]]
    if not rows:
        notes.insert(0, "no file was found at the paths given")
    out = {"market": MARKET_ID, "files_folder": str(root), "counts": counts, "files": rows[: inp.limit],
           "total": len(rows), "notes": [*notes, STATEMENTS["attribution"]], "attribution": ATTRIBUTION}
    if ctx.cancelled():
        out["partial"] = True
    # it reads the files given, never the files folder's invented world, so nothing it reports is marked synthetic
    out["provenance"] = K.provenance(ctx, _market(), {"files": len(rows), "files_folder": str(root)}, [TERMS_CODE],
                                     reads=())
    return K.plain(out)


def _import_extra(inp) -> dict:
    """`hash_extra`: the folder written and the size and time of each path given, so a run is never mistaken for
    another (the op is not cached: it writes)."""
    from ..data.imports import files_root

    stamps = []
    for p in inp.files:
        try:
            st = os.stat(p)
            stamps.append([p, st.st_size, st.st_mtime_ns])
        except (OSError, ValueError):
            stamps.append([p, None, None])
    return {"files_folder": str(files_root()), "paths": stamps, "terms": TERMS_CODE}


register(LeadingOp("ieso.import", "Copy IESO public reports you downloaded yourself into the files folder every IESO op "
            "reads: only file names this package recognises, each checked against its report's format; per file "
            "imported, unchanged (same bytes already there) or refused with the reason. Never contacts the network; a "
            "different file under a name already there takes the name, and the earlier one is kept beside it as "
            "<stem>__<sha12>.<ext>, never lost",
            ImportIn, run_import, output=ImportOut, group=GROUP, side_effects=True, hash_extra=_import_extra,
            examples=_help("ieso.import", "chatlmp ieso import --files ~/Downloads/PUB_DAHourlyEnergyLMP_20261106.csv",
                           "chatlmp ieso import --files ~/Downloads/ieso",
                           "chatlmp ieso import --files ~/Downloads/PUB_Demand_2026.csv "
                           "--files ~/Downloads/PUB_DemandZonal_2026.csv"),
            next=["chatlmp markets decompose --market ieso", "chatlmp ieso interties", "chatlmp doctor"]))
