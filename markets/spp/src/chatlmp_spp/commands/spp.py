"""SPP's own ops, registered with the core's op registry: only what the generic `markets.*` ops do not cover.

| Op | Reads | Answers |
|---|---|---|
| `spp.areas` | the parameter tables, one day's price file when there is one | the two balancing areas, each one's MEC, reference, and the East-West transfer limit |
| `spp.dc-ties` | the tables, the DC-tie flow files | the West DC Tie catalogue on a day; per tie and day, flow, direction, shadow price, intervals at limit |
| `spp.curves` | the tables, the posted scarcity-curve files | the demand curves for one hour, per product and area, checked against the rule where the tables alone give it |
| `spp.import` | the files you name | copies SPP files you downloaded into your SPP files folder (`commands/import_files.py`) |

Every op here: examples and `next`; an output model; a refusal with the reason (`unavailable`, naming the missing files
or parameter; `not_found`, naming the days there are); `partial` when cancelled, and the issues of any file it read in
`notes`; writes nothing (`side_effects=False`; `spp.import` is the one write op, in its own module);
`hash_extra` stamps every parameter table and archive file read, and whether the archive is marked invented; a `provenance`
block with the terms codes and what was inferred, and `synthetic` when what it read is invented. Each is a `MarketOp`, so its
result leads with what must be read first (`K.READ_FIRST`).
None contacts a host. Nothing here computes a price: what these report is what SPP posted, or the tables.
"""
from __future__ import annotations

import datetime as dt
from collections.abc import Iterable, Sequence
from pathlib import Path
from typing import Any, Literal

from pydantic import Field

from chatlmp.agent.errors import AgentError
from chatlmp.agent.ops import Input, register
from chatlmp_markets.commands import common as K

from .. import files as F
from . import facts

GROUP = "spp"
MARKET = "spp"
CURVE_PRODUCTS = {"or": "spp.curve-or", "regup": "spp.curve-regup", "regdn": "spp.curve-regdn",
                  "uncertainty": "spp.curve-uncup", "ramp_up": "spp.curve-ramp", "ramp_dn": "spp.curve-ramp"}
TIE_PRODUCTS = {"da": "spp.dc-tie-da", "rt": "spp.dc-tie-rt"}
PRICE_SOURCE = {"da": "da_lmp_by_location", "rt": "rtbm_lmp_by_location"}
TIES_LIVE = dt.date(2026, 4, 1)  # SPP West and its DC ties joined the market (timeline.rto_west_live)
AT_LIMIT_TOL = 0.5  # MW: a flow within half a megawatt of the tie's limit counts as at the limit
PRICE_TOL = 0.005  # $/MW: posted curve prices are published to the cent
Process = Literal["da", "rt"]
HELP_DAY = "the operating day, YYYY-MM-DD (default: the last day on file)"
HELP_PROCESS = "`da` (day-ahead, the default) or `rt` (real-time balancing market)"
HELP_CURRENCY = "ISO 4217 code every price and money figure in this result is in: the market's own, never converted"
ALL = "must_know"


# What every market's agent must be told, in the shared notes' own words (facts.py has SPP's values).
SHARED_NOTES = ("masked", "terms", "network", "inferred", "synthetic")


def _help(line: str) -> str:
    """An op's help: its one line, what every agent must be told about SPP (commands/facts.py), then the shared notes every
    market's op carries. Plain text with no percent sign, because argparse expands those in help."""
    return (f"{line}\n\nWhat to know before you read or quote SPP numbers:\n{facts.help_block()}\n\n"
            f"As for every market: {K.notes(*SHARED_NOTES)}")


def _must_know() -> list[str]:
    """The statements of `--help`, as a list."""
    return [*facts.statements(), *(K.NOTE[k] for k in SHARED_NOTES)]


# ---- what the ops share ----------------------------------------------------------------------------------------------
def _ctx():
    m = K.market(MARKET)
    return m, K.data(m)


def _refuse_param(e: Exception, day: dt.date, what: str) -> AgentError:
    """A value `what` needs has no row on `day`: a rule read in the current document is dated there, and a missing earlier
    row means unknown, never the same value (AGENTS.md)."""
    from ..tables import PARAMS

    return AgentError("unavailable", f"market 'spp': {what} is not known on {day}: {e}",
                      "a missing earlier row means unknown, not the same as later (parameters are never backdated); "
                      f"`chatlmp markets params --market spp --at {day}` lists what is known that day, and "
                      f"`chatlmp spp areas --day {_first_built()}` the earliest day the whole market builds",
                      {"market": MARKET, "needs": "the parameter tables", "tables": PARAMS.name})


def _first_built() -> str:
    from ..market import FIRST_BUILT

    return FIRST_BUILT.isoformat()


def _no_archive(what: str) -> AgentError:
    from ..backcast.data import NO_ARCHIVE_FIX, ROOT_ENV

    return AgentError("unavailable", f"market 'spp': {what} needs SPP's portal files, and your SPP files folder "
                      f"(${ROOT_ENV}, else <data root>/spp/files) holds none. The package fetches none: you "
                      "download them yourself under SPP's terms", NO_ARCHIVE_FIX,
                      {"market": MARKET, "needs": f"${ROOT_ENV}",
                       "terms": "chatlmp markets params --market spp --prefix data.terms."})


def _usable(d) -> bool:
    return d.root() is not None and d.root().is_dir() and d.files().any()


def _days(d, product: str) -> list[dt.date]:
    return list(d.files().days(product))


def _pick_day(d, product: str, day: dt.date | None, what: str) -> dt.date:
    """The day asked (or the last on file); refused with the range when the file is not there."""
    have = _days(d, product)
    if not have:
        if not _usable(d):
            raise _no_archive(what)
        raise AgentError("not_found", f"market 'spp': no {what} file on disk (product {product})",
                         f"download it yourself ({F.page(product)}) and copy it in with `chatlmp spp import --files PATH` "
                         f"(it lands in ${_root_env()} under its portal name)", {"market": MARKET, "product": product})
    if day is None:
        return have[-1]
    if day not in set(have):
        why = ("the West DC ties joined the market on 2026-04-01" if product in TIE_PRODUCTS.values() and day < TIES_LIVE
               else "a day missing inside the portal's history is a gap in your files, not lost data")
        raise AgentError("not_found", f"market 'spp' has no {what} for {day} (product {product})",
                         f"{len(have)} day(s) on disk, from {have[0]} to {have[-1]}; omit --day for the last; {why}",
                         {"market": MARKET, "first": have[0].isoformat(), "last": have[-1].isoformat()})
    return day


def _root_env() -> str:
    from ..backcast.data import ROOT_ENV

    return ROOT_ENV


def _terms(d, products: Iterable[str]) -> list[str]:
    return sorted({c for c in map(F.terms_code, products) if c})


def _stamp(paths: Iterable[Path | None]) -> list[dict]:
    """Name, size and mtime of every file read: the run hash changes when one of them does."""
    out = []
    for p in sorted({x for x in paths if x is not None}, key=str):
        try:
            st = p.stat()
        except OSError:
            continue
        out.append({"file": p.name, "bytes": st.st_size, "mtime_ns": st.st_mtime_ns})
    return out


def _confidence(r, *keys: str) -> list[dict]:
    """Parameters behind a result whose confidence is below `high`: what `provenance.inferred` shows."""
    out = []
    for k in keys:
        try:
            p = r.param(k)
        except Exception:  # a key absent on this day is already reported by the op
            continue
        if p.confidence != "high":
            out.append({"parameter": k, "confidence": p.confidence, "note": p.note})
    return out


def _prov(ctx, m, read: dict, terms: Sequence[str], inferred: list, reads: Sequence[str]) -> dict:
    """`reads` names the archive data the result rests on, for the engine's synthetic mark: empty when only the tables were
    read, because those are cited real documents even beside an invented archive. `credit` is the citation SPP's terms
    ask for (`files.CREDIT`), on every result."""
    p = K.provenance(ctx, m, read, terms, inferred, reads=reads)
    p["credit"] = F.CREDIT
    return p


def _table_stamp(d) -> Any:
    return K.file_stamp(d.params_dir())


class SppOut(K.Out):
    """What every `spp.*` result carries: SPP's citation at the top level, so table output (which leaves out
    `provenance`, where it also sits) shows it."""

    credit: str = Field(description="the citation SPP's terms ask for (\"with appropriate citation\"), verbatim: keep it "
                                    "with anything you show or reproduce from this result")


def _credited(out: dict) -> dict:
    """`out` with SPP's citation first (`files.CREDIT`)."""
    return {"credit": F.CREDIT, **out}


# ---- spp.areas -------------------------------------------------------------------------------------------------------
class AreasIn(Input):
    day: dt.date | None = Field(None, description="the operating day, YYYY-MM-DD (default: the last day with prices, "
                                                  "else today, UTC)")
    process: Process = Field("da", description=HELP_PROCESS + ": which price file the MECs are read from")


class AreasOut(SppOut):
    market: str
    currency: str = Field(description=HELP_CURRENCY)
    day: str
    areas: list[dict] = Field(description="per balancing area: id, code in the files, interconnection, the name of its "
                                          "energy price and its reference (a weight set, never one bus)")
    ties: list[str] = Field(description="the West DC Ties SCED dispatches on the day; `spp dc-ties` has their state")
    transfer_limit_mw: float | None = Field(description="the East-West transfer limit (the in-market ties' limits, summed)")
    mec: list[dict] | None = Field(description="per area, the day's published MEC: intervals, min, mean, max ($/MWh); "
                                               "None when no price file for the day is on disk")
    mec_spread: dict | None = Field(description="East minus West MEC over the day: mean and largest absolute difference")
    source: str | None = Field(description="the price source the MECs came from")
    notes: list[str]
    must_know: list[str] = Field(description="what every agent must be told about SPP (the same statements as --help)")
    partial: bool | None = Field(None, description="cancelled before the price file was read: the structure only")


def _areas_day(d, inp) -> dt.date:
    if inp.day is not None:
        return inp.day
    try:
        days = _days(d, _price_product(inp.process))
    except AgentError:
        days = []
    return days[-1] if days else dt.datetime.now(dt.timezone.utc).date()


def _price_product(process: str) -> str:
    from ..backcast.data import _LMP

    return _LMP[PRICE_SOURCE[process]]


def run_areas(inp: AreasIn, ctx) -> dict:
    from ..rules import areas as A
    from ..tables import MissingParam, Reader

    m, d = _ctx()
    day = _areas_day(d, inp)
    r = Reader(day)
    try:
        rec = A.areas(r)
        by_ic = A.interconnections(r)
    except MissingParam as e:
        raise _refuse_param(e, day, "the structure of its balancing areas") from None
    from ..data._read import AREA_OF_CODE  # the published format: the files' BAA code for each area

    codes = {area: code for code, area in AREA_OF_CODE.items() if area in {a.id for a in rec}}
    ties, limit = [], None
    if r.flag("timeline.rto_west_live") if r.has("timeline.rto_west_live") else False:
        ties = list(A.west_dc_ties(r))
        limit = K.num(A.transfer_capability(r))
    areas = [{"id": a.id, "file_code": codes.get(a.id), "interconnection": by_ic[a.id], "energy_name": a.energy_name,
              "reference": {"kind": a.reference_da.kind, "weights": a.reference_da.weights}} for a in rec]
    notes: list[str] = []
    if len(areas) == 1:
        notes.append(f"{day} is before SPP West joined (2026-04-01): one balancing area and one MEC")
    mec, spread, read_files = None, None, []
    source = PRICE_SOURCE[inp.process]
    path = d.files().at(_price_product(inp.process), day)
    partial = ctx.cancelled()
    if partial:
        path = None
    if partial:
        notes.append("cancelled before the price file was read")
    elif path is None:
        notes.append(f"no {inp.process} price file for {day} on disk, so no published MEC here"
                     + ("" if _usable(d) else f" (${_root_env()} names no folder of SPP's files)"))
    else:
        from ..data import lmp as L

        parsed = d.read(path, _price_product(inp.process), day)
        frame = L.frame(parsed.records)
        read_files.append(path)
        notes += parsed.findings()
        mec = [{"area": str(a), "intervals": int(g["interval_end"].nunique()), "min": K.num(g["MEC"].min()),
                "mean": K.num(g["MEC"].mean()), "max": K.num(g["MEC"].max())} for a, g in frame.groupby("area", sort=True)]
        missing = sorted(set(by_ic) - {m["area"] for m in mec})
        if not mec:
            mec = None
            notes.append(f"{path.name} has no price rows")
        elif missing:
            notes.append(f"{path.name} has no rows for {', '.join(missing)}: no MEC for that area, and no East-West spread")
        if mec and len(mec) == 2:
            wide = frame.drop_duplicates(["interval_end", "area"]).pivot(index="interval_end", columns="area", values="MEC")
            gap = (wide.iloc[:, 0] - wide.iloc[:, 1]).dropna()
            spread = {"east_minus_west_mean": K.num(gap.mean()), "abs_max": K.num(gap.abs().max())}
            if len({m["intervals"] for m in mec}) > 1:
                notes.append(f"the two areas have different interval counts ({', '.join(str(m['intervals']) for m in mec)}): "
                             f"the spread covers the {len(gap)} they share")
        if mec:
            notes.append("each MEC is one area's energy price: quote it with the area, never as \"the SPP price\"")
    inferred = ["reference weights (the Distributed Load Bus weights are not published)",
                *_confidence(r, "area.energy_name", "dc_tie.east_west_transfer_limit_mw", "loss.reference_bus",
                             *(f"{A.tie_prefix(t)}.nominal_mw" for t in ties))]
    out = {"market": m.id, "currency": m.currency, "day": day.isoformat(), "areas": areas, "ties": ties, "transfer_limit_mw": limit, "mec": mec,
           "mec_spread": spread, "source": source if path is not None else None, "notes": notes,
           ALL: _must_know()}
    if partial:
        out["partial"] = True
    out["provenance"] = _prov(ctx, m, {"day": day, "params": _table_stamp(d) is not None, "prices": _stamp(read_files)},
                              _terms(d, [_price_product(inp.process)]) if path is not None else [], inferred,
                              ("prices",) if read_files else ())
    return K.plain(_credited(out))


def _areas_extra(inp: AreasIn) -> dict:
    m, d = _ctx()
    day = _areas_day(d, inp)
    path = d.files().at(_price_product(inp.process), day)
    return {"market": K.market_stamp(m), "day": day.isoformat(), "params": _table_stamp(d), "files": _stamp([path]),
            "synthetic": K.synthetic_state(m, *(("prices",) if path is not None else ()))}


register(K.MarketOp("spp.areas", _help("SPP's two balancing areas on a day: each one's energy price (MEC) and reference, and the "
                               "East-West transfer limit"), AreasIn, run_areas, output=AreasOut, group=GROUP,
            side_effects=False, hash_extra=_areas_extra,
            examples=["chatlmp spp areas", "chatlmp spp areas --day 2026-11-07 --process rt"],
            next=["chatlmp spp dc-ties --catalogue", "chatlmp markets decompose --market spp",
                  "chatlmp markets params --market spp --prefix data.terms.  # the terms of SPP files, cited"]))


# ---- spp.dc-ties -----------------------------------------------------------------------------------------------------
class DcTiesIn(Input):
    catalogue: bool = Field(False, description="only the tie catalogue from the tables: no files needed")
    day: dt.date | None = Field(None, description=HELP_DAY)
    days: int = Field(1, ge=1, le=366, description="how many days ending at --day (the flow files on disk in that window)")
    process: Process = Field("da", description=HELP_PROCESS)
    tie: str | None = Field(None, max_length=64, description="one tie by name, e.g. MILES_CITY")
    limit: int = Field(200, ge=1, le=100000, description="flow rows shown")


class DcTiesOut(SppOut):
    market: str
    currency: str = Field(description=HELP_CURRENCY)
    day: str = Field(description="the day the catalogue is read on, and the last day of the flows")
    catalogue: list[dict] = Field(description="per tie: in_market, nominal and limit MW with the limit's key, posted "
                                              "limit dates, status, pnodes (East and West converter locations)")
    transfer_limit_mw: float | None = Field(description="the East-West transfer limit (the in-market ties' limits, summed)")
    loss_curve: str = Field(description="`not_public`: the tie loss curves and ramp parameters are not published")
    process: str | None = Field(description="the flows' process; None with --catalogue")
    days: list[str] = Field(description="the operating days read")
    flows: list[dict] | None = Field(description="per day and tie: intervals, net MW East to West (mean, min, max), "
                                                 "intervals in each direction, intervals at the limit, shadow price "
                                                 "(nonzero intervals, largest and mean absolute value, $/MW)")
    total: int = Field(description="flow rows before --limit")
    notes: list[str]
    partial: bool | None = Field(None, description="cancelled: the days finished so far")


def _catalogue(r) -> tuple[list[dict], float | None]:
    from ..rules import areas as A
    from ..tables import MissingParam

    ties = list(A.west_dc_ties(r))
    known = sorted({*ties, *(k.split(".")[1].upper() for k in _tie_keys(r))})
    rows = []
    for t in known:
        p = A.tie_prefix(t)
        posted = r.has(f"{p}.limit_mw")
        try:
            limit = r.number(f"{p}.limit_mw") if posted else r.number(f"{p}.nominal_mw")
        except MissingParam:
            limit = None
        nominal = r.number(f"{p}.nominal_mw") if r.has(f"{p}.nominal_mw") else None
        rows.append({"tie": t, "in_market": t in ties, "nominal_mw": K.num(nominal), "limit_mw": K.num(limit),
                     "limit_key": A.tie_limit_key(r, t), "posted_limit": posted,
                     "pnodes": list(r.items(f"{p}.pnodes")) if r.has(f"{p}.pnodes") else [],
                     "status": "in the market" if t in ties else (f"posted at {K.num(limit)} MW, out of the market" if posted
                                                                  else "out of the market on this day (dc_tie.in_market); "
                                                                       "whether it flowed is what your DC-tie files say")})
    return rows, K.num(A.transfer_capability(r)) if ties else None


def _tie_keys(r) -> list[str]:
    return [k for k in r.table.keys() if k.startswith("dc_tie.") and k.endswith(".nominal_mw")]


def _tie_days(d, inp: DcTiesIn) -> list[dt.date]:
    last = _pick_day(d, TIE_PRODUCTS[inp.process], inp.day, f"{inp.process} DC-tie flow")
    have = set(_days(d, TIE_PRODUCTS[inp.process]))
    return [x for x in ((last - dt.timedelta(days=i)) for i in range(inp.days - 1, -1, -1)) if x in have]


def _tie_row(day: dt.date, process: str, tie: str, recs: list, limit: float | None) -> dict:
    """One tie's day. `recs` are `interchange.in_force` rows: one per direction and interval, each MW signed east to west."""
    from statistics import fmean

    from ..data.interchange import net_east_to_west

    net = net_east_to_west(recs)
    signed = list(net.values())
    shadow = [abs(r.shadow_price) for r in recs if r.shadow_price not in (None, 0.0)]
    return {"day": day.isoformat(), "process": process, "tie": tie, "intervals": len(net),
            "net_ew_mw": {"mean": K.num(fmean(signed)), "min": K.num(min(signed)), "max": K.num(max(signed))},
            "ew_intervals": sum(v > 0 for v in signed), "we_intervals": sum(v < 0 for v in signed),
            "at_limit_intervals": None if not limit else sum(abs(v) >= limit - AT_LIMIT_TOL for v in signed),
            "shadow_price": {"nonzero_intervals": len(shadow), "max_abs": K.num(max(shadow) if shadow else 0.0),
                             "mean_abs": K.num(fmean(shadow) if shadow else 0.0)}}


def run_dc_ties(inp: DcTiesIn, ctx) -> dict:
    from ..tables import MissingParam, Reader

    m, d = _ctx()
    days: list[dt.date] = []
    if not inp.catalogue:
        days = _tie_days(d, inp)
    anchor = days[-1] if days else (inp.day or dt.datetime.now(dt.timezone.utc).date())
    r = Reader(anchor)
    try:
        cat, limit = _catalogue(r)
        loss = r.text("dc_tie.loss_curve")
    except MissingParam as e:
        raise _refuse_param(e, anchor, "the West DC Tie catalogue (the ties joined the market on 2026-04-01)") from None
    notes = ["limits are the tables' posted limit, else the nominal split of the 310 MW transfer (medium confidence): "
             "see `provenance.inferred`"]
    known = {c["tie"] for c in cat}
    if inp.tie and inp.tie not in known and inp.catalogue:
        raise AgentError("invalid_input", f"market 'spp' has no DC tie {inp.tie!r} on {anchor}",
                         f"its ties: {', '.join(c['tie'] for c in cat)}", {"ties": [c["tie"] for c in cat]})
    flows, read, partial = None, [], False
    seen: set[str] = set()
    if not inp.catalogue:
        from ..data.interchange import DcTieFlow, in_force

        flows = []
        limits = {c["tie"]: c["limit_mw"] for c in cat}
        product = TIE_PRODUCTS[inp.process]
        finished = []
        for day in days:
            if ctx.cancelled():
                partial = True
                break
            path = d.files().at(product, day)
            if path is None:  # listed a moment ago, and gone now
                notes.append(f"the {inp.process} DC-tie file for {day} disappeared while it was being read")
                continue
            read.append(path)
            parsed = d.read(path, product, day)
            notes += parsed.findings()
            by: dict[str, list[DcTieFlow]] = {}
            for rec in parsed.records:
                by.setdefault(rec.tie, []).append(rec)
            seen |= set(by)
            for tie in sorted(by):
                if inp.tie and tie != inp.tie:
                    continue
                kept, left_out = in_force(by[tie])  # one row per direction and interval: a repeat never doubles a flow
                if left_out:
                    end, why = min(left_out.items())
                    notes.append(f"{day} {tie}: {len(left_out)} interval(s) left out of the flows, first "
                                 f"{end.isoformat()}: {why}")
                if kept:
                    flows.append(_tie_row(day, inp.process, tie, kept, limits.get(tie)))
            finished.append(day)
        days = finished
        if inp.tie and inp.tie not in known | seen:
            raise AgentError("invalid_input", f"market 'spp' has no DC tie {inp.tie!r} on {anchor}",
                             f"its ties: {', '.join(c['tie'] for c in cat)}", {"ties": [c["tie"] for c in cat]})
        if seen - known:
            notes.append(f"in the files but not the tables: {', '.join(sorted(seen - known))} (no limit, so no at-limit count)")
    if inp.catalogue:
        notes.append("--catalogue: the tables only; no file read")
    elif not flows and not partial:
        notes.append(f"no flow row for {inp.tie}" if inp.tie else "the day's file had no rows")
    r2 = _confidence(r, "dc_tie.east_west_transfer_limit_mw", "dc_tie.miles_city.nominal_mw", "dc_tie.stegall.nominal_mw",
                     "dc_tie.loss_curve")
    out = {"market": m.id, "currency": m.currency, "day": anchor.isoformat(), "catalogue": cat, "transfer_limit_mw": limit, "loss_curve": loss,
           "process": None if inp.catalogue else inp.process, "days": [x.isoformat() for x in days],
           "flows": None if flows is None else flows[: inp.limit], "total": len(flows or ()), "notes": notes}
    if partial:
        out["partial"] = True
    out["provenance"] = _prov(ctx, m, {"params": _table_stamp(d) is not None, "flows": _stamp(read)},
                              _terms(d, [TIE_PRODUCTS[inp.process]]) if not inp.catalogue else [], r2,
                              ("flows",) if read else ())
    return K.plain(_credited(out))


def _dc_extra(inp: DcTiesIn) -> dict:
    m, d = _ctx()
    out: dict[str, Any] = {"market": K.market_stamp(m), "params": _table_stamp(d)}
    if inp.catalogue:
        out["day"] = (inp.day or dt.datetime.now(dt.timezone.utc).date()).isoformat()
        return out
    try:
        days = _tie_days(d, inp)
    except AgentError:
        return out  # the op itself refuses with the reason
    product = TIE_PRODUCTS[inp.process]
    out["days"] = [x.isoformat() for x in days]
    out["files"] = _stamp(d.files().at(product, x) for x in days)
    out["synthetic"] = K.synthetic_state(m, "flows")
    return out


register(K.MarketOp("spp.dc-ties", _help("SPP's West DC Ties: the catalogue on a day (limits, in or out of the market) and, per "
                                 "tie and day, flow, direction, shadow price and intervals at the limit. `net_ew_mw` is "
                                 "net of direction, positive East to West"), DcTiesIn,
            run_dc_ties, output=DcTiesOut, group=GROUP, side_effects=False, hash_extra=_dc_extra,
            examples=["chatlmp spp dc-ties --catalogue", "chatlmp spp dc-ties --day 2026-11-07",
                      "chatlmp spp dc-ties --day 2026-11-07 --days 7 --process rt --tie STEGALL"],
            next=["chatlmp spp areas", "chatlmp markets params --market spp --prefix dc_tie.",
                  "chatlmp markets params --market spp --prefix data.terms.  # the terms of SPP files, cited"]))


# ---- spp.curves ------------------------------------------------------------------------------------------------------
class CurvesIn(Input):
    day: dt.date | None = Field(None, description=HELP_DAY)
    interval: str | None = Field(None, max_length=40, description="the hour shown: its end (ISO, UTC) or its index in the "
                                                                  "day, from 0 (default: the first)")
    product: Literal["all", "or", "regup", "regdn", "uncertainty", "ramp_up", "ramp_dn"] = Field(
        "all", description="one demand curve: `or` is Operating Reserve, `regup` and `regdn` regulation, `uncertainty` the "
                           "uncertainty product, `ramp_up` and `ramp_dn` ramping (default: every one on disk)")
    area: str | None = Field(None, max_length=8, description="one balancing area: SWPP or SWPW (default: both)")


class CurvesOut(SppOut):
    market: str
    currency: str = Field(description=HELP_CURRENCY)
    day: str
    interval: str = Field(description="the time the curves are read at (UTC): an hour end, unless --interval named a time "
                                      "inside the hour")
    curves: list[dict] = Field(description="per product and area: start and end (UTC), requirement MW, points (MW short of "
                                           "the requirement, $/MW), the distinct shapes in the day, and `rule`")
    missing: list[dict] = Field(description="products with no curve for this hour, each with the reason")
    notes: list[str]
    partial: bool | None = Field(None, description="cancelled: the products finished so far")


def _product_list(inp: CurvesIn) -> list[str]:
    return list(CURVE_PRODUCTS) if inp.product == "all" else [inp.product]


def _curve_days(d, inp: CurvesIn) -> dt.date:
    """The day asked (or the last with any curve file); refused with the range when none is on disk."""
    products = sorted({CURVE_PRODUCTS[p] for p in _product_list(inp)})
    have = sorted({x for p in products for x in _days(d, p)})
    if not have:
        if not _usable(d):
            raise _no_archive("the posted scarcity curves")
        raise AgentError("not_found", "market 'spp': no scarcity-curve file on disk",
                         f"put them under ${_root_env()} in their portal names", {"market": MARKET})
    if inp.day is None:
        return have[-1]
    if inp.day not in set(have):
        raise AgentError("not_found", f"market 'spp' has no scarcity curves for {inp.day}",
                         f"{len(have)} day(s) on disk, from {have[0]} to {have[-1]}; omit --day for the last. A day "
                         "missing inside the portal's history is a gap in your files, not lost data",
                         {"market": MARKET, "first": have[0].isoformat(), "last": have[-1].isoformat()})
    return inp.day


def _at_interval(curves: list, text: str | None, day: dt.date) -> dt.datetime:
    """The hour asked: its end (ISO, UTC) or index in the day, among the hourly curves' ends."""
    ends = sorted({c.end for c in curves if c.period is None}) or sorted({c.end for c in curves})
    if text is None:
        return ends[0]
    t = text.strip()
    if t.lstrip("-").isdigit():
        i = int(t)
        if not -len(ends) <= i < len(ends):
            raise AgentError("invalid_input", f"interval index {i} is outside the day's {len(ends)} hours",
                             f"use 0 to {len(ends) - 1}, or an hour end such as {K.iso(ends[0])}")
        return ends[i]
    try:
        at = dt.datetime.fromisoformat(t.replace("Z", "+00:00"))
    except ValueError:
        raise AgentError("invalid_input", f"interval {text!r} is neither an ISO time nor an index",
                         f"use 0 to {len(ends) - 1}, or an hour end such as {K.iso(ends[0])}") from None
    if at.tzinfo is None:
        raise AgentError("invalid_input", f"interval {text!r} has no time zone: SPP's curves are read in UTC",
                         f"give it in UTC, such as {K.iso(ends[0])}")
    try:
        at = at.astimezone(dt.timezone.utc)
    except OverflowError:
        raise AgentError("invalid_input", f"interval {text!r} is outside the range of a UTC time",
                         f"give an hour end such as {K.iso(ends[0])}") from None
    if not any(c.start < at <= c.end for c in curves):
        raise AgentError("not_found", f"no scarcity curve covers {K.iso(at)} on {day}",
                         f"the day's hours end from {K.iso(ends[0])} to {K.iso(ends[-1])}")
    return at


def _or_rule(r) -> dict:
    """The Operating Reserve curve's prices from the tables, for comparison with the posted one (IMP §4.1.5.2)."""
    from ..rules.demand_curves import contingency
    from ..tables import MissingParam

    try:
        c = contingency(r)
    except MissingParam as e:
        return {"name": "contingency", "checked": False, "note": f"not checked: {e}"}
    return {"name": "contingency", "checked": True, "expected_prices": [K.num(p) for _, p in c.steps]}


NOT_FROM_TABLES = {"regup": "the monthly Regulation Base Demand Price", "regdn": "the monthly Regulation Base Demand Price",
                   "uncertainty": "the monthly Regulation Base Demand Price",
                   "ramp_up": "the monthly ramp maximum scarcity price", "ramp_dn": "the monthly ramp maximum scarcity price"}


def _rule(product: str, c, r, or_rule: dict) -> dict:
    if product != "or":
        return {"name": product, "checked": False, "note": f"needs {NOT_FROM_TABLES[product]}, which the tables do not hold"}
    if not or_rule["checked"]:
        return or_rule
    prices = [K.num(p) for _, p in c.points]
    want = or_rule["expected_prices"]
    return {**or_rule, "posted_prices": prices,
            "matches": len(prices) == len(want) and all(abs(a - b) <= PRICE_TOL for a, b in zip(prices, want))}


def run_curves(inp: CurvesIn, ctx) -> dict:
    from ..rules import areas as A
    from ..tables import MissingParam, Reader

    m, d = _ctx()
    day = _curve_days(d, inp)
    r = Reader(day)
    try:
        ids = list(A.area_ids(r))
    except MissingParam as e:
        raise _refuse_param(e, day, "the balancing areas") from None
    if inp.area is not None and inp.area not in ids:
        raise AgentError("invalid_input", f"market 'spp' has no balancing area {inp.area!r} on {day}", f"its areas: {', '.join(ids)}",
                         {"areas": ids})
    or_rule = _or_rule(r)
    files = sorted({CURVE_PRODUCTS[p] for p in _product_list(inp)})
    by_product: dict[str, list] = {}
    read, read_keys, file_notes = [], [], []
    for key in files:
        path = d.files().at(key, day)
        if path is not None:
            read.append(path)
            read_keys.append(key)
            parsed = d.read(path, key, day)
            file_notes += parsed.findings()
            for c in parsed.records:
                by_product.setdefault(c.product, []).append(c)
    if not by_product:
        raise AgentError("not_found", f"market 'spp' has no such scarcity curve for {day}",
                         "omit --product for every curve on disk; `chatlmp spp import --files PATH` copies in a curve file you "
                         "downloaded",
                         {"market": MARKET})
    at = _at_interval([c for cs in by_product.values() for c in cs], inp.interval, day)
    rows, missing, partial = [], [], False
    for p in _product_list(inp):
        if ctx.cancelled():
            partial = True
            break
        cs = by_product.get(p, [])
        if not cs:
            missing.append({"product": p, "reason": f"no {CURVE_PRODUCTS[p]} file for {day} on disk"
                            if CURVE_PRODUCTS[p] not in read_keys else f"the day's {CURVE_PRODUCTS[p]} file has no rows for {p}"})
            continue
        got = 0
        for area in ([inp.area] if inp.area else ids):
            mine = [c for c in cs if c.area == area]
            if not mine:
                missing.append({"product": p, "area": area, "reason": "the day's file has no row for this area"})
                continue
            hit = next((c for c in mine if c.start < at <= c.end), None)
            if hit is None:
                missing.append({"product": p, "area": area, "reason": f"no curve in force at {K.iso(at)}"})
                continue
            got += 1
            rows.append({"product": p, "area": area, "start": K.iso(hit.start), "end": K.iso(hit.end),
                         "requirement_mw": K.num(hit.requirement_mw),
                         "points": [{"mw": K.num(a), "price": K.num(b)} for a, b in hit.points],
                         "shapes_in_day": len({c.points for c in mine}), "period": hit.period,
                         "rule": _rule(p, hit, r, or_rule)})
    notes = ["points are (MW short of the requirement, $/MW) in file order", *file_notes]
    out = {"market": m.id, "currency": m.currency, "day": day.isoformat(), "interval": K.iso(at), "curves": rows, "missing": missing, "notes": notes}
    if partial:
        out["partial"] = True
    inferred = _confidence(r, "curve.contingency.base_price", "curve.contingency.factors",
                           "curve.contingency.breakpoints_share")
    out["provenance"] = _prov(ctx, m, {"day": day, "params": _table_stamp(d) is not None, "curves": _stamp(read)},
                              _terms(d, read_keys), inferred, ("curves",))
    return K.plain(_credited(out))


def _curves_extra(inp: CurvesIn) -> dict:
    m, d = _ctx()
    out: dict[str, Any] = {"market": K.market_stamp(m), "params": _table_stamp(d)}
    try:
        day = _curve_days(d, inp)
    except AgentError:
        return out  # the op itself refuses with the reason
    out["day"] = day.isoformat()
    out["files"] = _stamp(d.files().at(key, day) for key in sorted({CURVE_PRODUCTS[p] for p in _product_list(inp)}))
    out["synthetic"] = K.synthetic_state(m, "curves")
    return out


register(K.MarketOp("spp.curves", _help("SPP's scarcity demand curves for one hour, per product and balancing area, as posted, with "
                                "the Operating Reserve curve checked against its rule"), CurvesIn, run_curves,
            output=CurvesOut, group=GROUP, side_effects=False, hash_extra=_curves_extra,
            examples=["chatlmp spp curves", "chatlmp spp curves --day 2026-11-07 --interval 0 --product or --area SWPP",
                      "chatlmp spp curves --day 2026-11-07 --interval 2026-11-07T14:00:00Z"],
            next=["chatlmp markets params --market spp --prefix curve.", "chatlmp spp areas",
                  "chatlmp markets constraints --market spp"]))
