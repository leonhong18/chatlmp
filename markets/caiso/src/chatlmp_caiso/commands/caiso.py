"""CAISO's own agent ops: what the generic `markets.*` ops do not cover, and the way your OASIS files get in.

| Op | Reads | Answers |
|---|---|---|
| `caiso.files` | the files folder | which OASIS reports and days are there, CAISO's terms and the credit line |
| `caiso.import` | the paths you give | copies OASIS files you downloaded into the files folder: `imported`, `unchanged` or `refused` per file |
| `caiso.footprint` | the dated footprint tables, your `ATL_APNODE` file if one is in the folder | which BAAs clear in which processes on a day, each one's entry dates and, from the file, its ELAP start |
| `caiso.ghg` | published prices (MGHG), GHG allowance prices | the GHG component per BAA and location over days, which GHG areas were active, and any value that breaks the dated rule |
| `caiso.ir` | `DAM_CAP_PRC_GRP` prices, requirements and awards if present | imbalance reserve and reliability capacity prices per EDAM BAA and product, with their parts and the parameters in force |

**The contract** (the core's docs/agents.md "Conformance"; `tests/test_ops.py`):
- each has examples, `next` and an output model, and its input model forbids unknown fields;
- **no op contacts a host** (the user downloads OASIS files by hand): everything is read from the files folder
  (`files.files_root()`, `$CHATLMP_CAISO_FILES`). Only `caiso.import` writes (`side_effects=True`), and only inside that
  folder; the others write nothing beyond their result;
- **a refusal says why and what would fix it:** no files of the product is `unavailable` (exit 4), naming the download
  page and `chatlmp caiso import`; a window with no day in the folder is `not_found` (3) with the range; a day before a
  product or the tables exist is `invalid_input` (2); a BAA the op cannot answer for is `not_found` (3) with the reason.
  CAISO's ops take no `--case` and read no network. A window is calendar days: a day inside it with no readable file is
  listed in `days_without_data` with the reason, never replaced by another day;
- `caiso.ghg` and `caiso.ir` are jobs over a window of days: cancelled between days, they answer `partial` with the days
  finished; `caiso.footprint` answers `partial` if cancelled before it reads the pricing-node list;
- **`hash_extra` names every file vintage read** (name, size, mtime), so a new or changed file changes the run hash;
- every result carries `credit` at its top level ("Source: California ISO (OASIS)", which CAISO's terms require wherever
  its content is shown; table output shows it), and its provenance carries `must_know` (`notes.py`, a dict, which the
  MCP size cap does not cut), `inferred`, the terms and the credit again, so an agent that never reads the help still
  sees them;
- each read op is a `MarketOp`, so its result leads with what must be read first, and with `synthetic` when what it read is
  marked invented (the shared `synthetic_mark`; `provenance.synthetic` and `basis` say the same). `caiso.footprint` reads
  the folder only for the pricing-node list; its tables alone are cited documents and stay unmarked.
"""
from __future__ import annotations

import datetime as dt
from collections.abc import Sequence
from typing import Any, Literal

import numpy as np
from pydantic import Field, field_validator

from chatlmp.agent import testhooks
from chatlmp.agent.errors import AgentError
from chatlmp.agent.ops import Input, register

from chatlmp_markets import active_areas
from chatlmp_markets.commands import common as K
from chatlmp_markets.commands.common import num
from chatlmp_markets.data import unread

from .. import files as F
from ..backcast import provider as P
from ..backcast.provider import CaisoData, node_area
from ..data import lmp as lmp_data
from ..rules import ghg as ghg_rules
from ..rules import imbalance
from ..rules.reserves import cascade
from ..tables import table
from . import notes

GROUP = "markets"
MARKET_ID = "caiso"
ATL_PRODUCT = "atl-apnode"
CAP_PRICE_PRODUCT = "dam-cap-prc-grp"
CAP_REQ_PRODUCT = "dam-cap-req-awrd"
GHG_ALLOWANCE = "ghg-allowance"
PROCESSES = ("da", "ruc", "hasp", "fmm", "rtd")
SOURCE_PROCESS = {"dam_lmp": "da", "hasp_lmp": "hasp", "fmm_lmp": "fmm", "rtd_lmp": "rtd"}
AREA_BASIS = ("the Market's locations, else the BAA whose energy price the node's day-ahead prices match, else the BAA id the "
              "node's name starts with, else CISO (data.provider.node_area, data.provider.CaisoData.node_areas)")
# never read more than this per area and day-interval into `series`
SERIES_MAX = 2000


class CaisoOut(K.Out):
    """What every `caiso.*` result carries: the credit CAISO's terms require, at the top level, so table output shows it
    too (the table leaves out `provenance`, which carries it as well)."""

    credit: str = Field(description="the credit CAISO's terms require on anything shown from this result")


def credited(out: dict) -> dict:
    """`out` with the credit line first."""
    return {"credit": notes.CREDIT, **out}


# ---- what every op shares ---------------------------------------------------------------------------------------------
def market():
    """The CAISO market and its data provider; a broken package or table is a refusal, never a crash."""
    m = K.market(MARKET_ID)
    try:
        d = K.data(m)
    except Exception as e:  # noqa: BLE001 - a table that will not load
        raise AgentError("unavailable", f"CAISO's data provider failed to start: {type(e).__name__}: {e}",
                         "`chatlmp doctor` shows what is wrong with the parameter tables",
                         {"market": MARKET_ID}) from None
    return m, d


def files_refusal(d: CaisoData, product: str, what: str) -> AgentError:
    """`unavailable`: the files folder has none of `product` (nothing is fetched: only an import fills it)."""
    return AgentError("unavailable",
                      f"CAISO has no {what}: {P.no_files_reason(product)}",
                      f"download {F.BY_KEY[product].report} files from {F.DOWNLOAD_PAGE} yourself, then "
                      "`chatlmp caiso import --files <the files or their folder>` (`chatlmp caiso files` lists what is "
                      "there)",
                      {"market": MARKET_ID, "needs": "files", "product": product,
                       "folder": str(d.files_dir())})


def window(days: Sequence[dt.date], start: dt.date | None, n: int) -> list[dt.date]:
    """The days asked: `n` calendar days from `start`, or with no `start` the last `n` days the folder holds."""
    days = sorted(days)
    if start is None:
        return list(days[-n:])
    out = [start]
    try:
        for i in range(1, n):
            out.append(start + dt.timedelta(days=i))
    except OverflowError:  # past the last date Python has
        pass
    return out


def picked(d: CaisoData, product: str, start: dt.date | None, n: int, what: str) -> tuple[list[dt.date], list[dt.date]]:
    """(days of the window with files of `product`, days of it without), refused with the range when none have any: an op
    never answers for a day other than the one asked."""
    have = d.days(product)
    if not have:
        raise files_refusal(d, product, what)
    asked = window(have, start, n)
    present = set(have)
    days = [x for x in asked if x in present]
    if not days:
        raise AgentError("not_found", f"your files folder has no {product} files for {asked[0]} to {asked[-1]}",
                         f"its days run from {have[0]} to {have[-1]} ({len(have)} days); omit --start for the last",
                         {"market": MARKET_ID, "first": have[0].isoformat(), "last": have[-1].isoformat()})
    return days, [x for x in asked if x not in present]


def capped(msgs: Sequence[str], n: int = 10) -> list[str]:
    unique = list(dict.fromkeys(msgs))
    return unique[:n] + ([f"... and {len(unique) - n} more"] if len(unique) > n else [])


def prov(m, read: dict, products: Sequence[str] = (), d: CaisoData | None = None, reads: Sequence[str] = ("data",)) -> dict:
    """The market half of a provenance block (the core adds the tool and run hash to a long op's). `reads` names what was
    read, as `synthetic_mark` is asked about it."""
    codes = (K.terms_codes(d, products) if d is not None else []) or [notes.TERMS_CODE]
    inferred = {"area": AREA_BASIS}
    state = K.synthetic_state(m, *reads)
    return K.plain({"market": {"id": m.id, "plugin": "caiso", "title": m.title}, "read": read, "terms": sorted(set(codes)),
                    "credit": notes.CREDIT, "inferred": inferred, **K.synthetic_fields(state),
                    "basis": K.basis_of(inferred, state[0]), "must_know": must_know()})


def must_know() -> dict[str, str]:
    """What an agent must be told, by id: a dict because the MCP size cap cuts long lists, not a dict's strings."""
    return dict(notes.FACTS)


def stamp_files(d: CaisoData, product: str, days: Sequence[dt.date | None]) -> dict:
    return {product: {str(x): d.stamp(product, x) for x in days}}


def safely(fn):
    """A hash_extra never fails a call: the op itself refuses with the reason."""
    def wrapped(inp) -> dict:
        m = K.market(MARKET_ID)
        out: dict[str, Any] = {"market": K.market_stamp(m)}
        try:
            out.update(fn(inp, m, K.data(m)))
        except AgentError:
            pass
        except Exception as e:  # noqa: BLE001 - the run itself refuses
            out["unstamped"] = type(e).__name__
        return out
    return wrapped


def _tick(ctx, i: int, total: int) -> None:
    if ctx.progress:
        ctx.progress(i, total)


# ---- caiso.footprint ---------------------------------------------------------------------------------------------------
class FootprintIn(Input):
    on: dt.date | None = Field(None, description="the operating day (default: today, UTC)")
    baa: str | None = Field(None, max_length=32, description="one balancing authority area (e.g. PACE; default: all)")
    limit: int = Field(200, ge=1, le=100000, description="BAA rows shown")


class FootprintOut(CaisoOut):
    on: str
    weim_active: bool = Field(description="whether the WEIM has started by this day")
    edam_active: bool = Field(description="whether the EDAM has started by this day")
    areas: list[dict] = Field(description="per BAA: role (CAISO, EDAM, WEIM or outside), the processes it clears in, its "
                                          "WEIM and EDAM entry days, its ELAP start (from your ATL_APNODE file; null "
                                          "without one) and any planned EDAM entry year")
    total: int = Field(description="BAAs before --baa and --limit")
    upcoming: list[dict] = Field(description="entries dated after this day: BAA, market and day")
    atl_check: dict | None = Field(description="the newest ATL_APNODE list in your files folder on or before this day: "
                                               "file day, aggregate nodes listed and ELAPs found for the footprint's "
                                               "BAAs; null when none")
    notes: list[str]
    partial: bool | None = Field(None, description="cancelled before the pricing-node list was read")


def _active_processes(m, t, on: dt.date) -> dict[str, list[str]]:
    return {p: list(active_areas(m, t, on, p)) for p in PROCESSES}


def _first_day(t, key: str) -> dt.date | None:
    return t.history(key)[0].effective_from if key in t else None


def _atl_day(d: CaisoData, on: dt.date) -> dt.date | None:
    days = [x for x in d.days(ATL_PRODUCT) if x <= on]
    return max(days) if days else None


def _atl_check(d: CaisoData, on: dt.date, areas: list[str]) -> tuple[dict | None, dict[str, str]]:
    """(the check, {BAA: ELAP start}) from the newest ATL_APNODE list in the folder on or before `on`: no ELAP date ships
    with the package, so they come from your own file."""
    from ..data import registry

    day = _atl_day(d, on)
    if day is None:
        return None, {}
    rows = registry.parse(d.files(ATL_PRODUCT, day)).records
    by = {r.id: r for r in rows}
    starts = {b: by[f"ELAP_{b}-APND"].effective_from.isoformat() for b in areas if f"ELAP_{b}-APND" in by}
    return {"file_day": day.isoformat(), "apnodes": len(rows), "elaps_found": len(starts)}, starts


def _footprint_reads(checked_list: bool) -> tuple[str, ...]:
    """What `caiso.footprint` read, as `synthetic_mark` is asked: the dated tables, and the folder when a list was read."""
    return ("params", "archive") if checked_list else ("params",)


def run_footprint(inp: FootprintIn, ctx) -> dict:
    m, d = market()
    t = table()
    on = inp.on or dt.datetime.now(dt.timezone.utc).date()
    first = t.history("weim.market.start")[0].effective_from
    if on < first:
        raise AgentError("invalid_input", f"CAISO's footprint tables start at the WEIM go-live, {first}; there is no row for {on}",
                         f"ask for a day from {first} on, e.g. `chatlmp caiso footprint --on {first}`",
                         {"market": MARKET_ID, "first": first.isoformat()})
    area_ids = [a.id for a in m.areas]
    if inp.baa is not None and inp.baa not in area_ids:
        raise AgentError("not_found", f"no balancing authority area {inp.baa!r} in CAISO's footprint tables",
                         f"one of {', '.join(area_ids)}", {"market": MARKET_ID})
    active = _active_processes(m, t, on)
    out_notes = ["WEIM-only BAAs clear in real time only: their nodes show $0 in day-ahead files and are not priced there."]
    partial = ctx.cancelled() and _atl_day(d, on) is not None  # only a skipped list makes the answer partial
    atl, elap = None, {}
    if not partial:
        try:
            atl, elap = _atl_check(d, on, area_ids)
        except Exception as e:  # noqa: BLE001 - a malformed list: named, the tables still answer
            out_notes.append(f"the ATL_APNODE list in your files folder could not be read: {type(e).__name__}: {e}")
    if atl is None and not partial:
        out_notes.append("no ATL_APNODE list is in your files folder for this day: ELAP starts are not shown (no node "
                         "list ships with the package; `chatlmp caiso import` adds yours)")
    rows, upcoming = [], []
    for b in area_ids:
        procs = [p for p in PROCESSES if b in active[p]]
        rt = [p for p in procs if p in ("hasp", "fmm", "rtd")]
        role = "CAISO" if b == "CISO" else ("EDAM" if "da" in procs else ("WEIM" if rt else "outside"))
        weim_key, edam_key = f"weim.member.{b}", f"edam.member.{b}"
        planned = f"edam.planned_entry_year.{b}"
        row = {"baa": b, "role": role, "processes": procs,
               "weim_start": (_first_day(t, weim_key).isoformat() if weim_key in t else None),
               "edam_start": (_first_day(t, edam_key).isoformat() if edam_key in t else None),
               "elap_start": elap.get(b),
               "planned_edam_year": t.history(planned)[-1].value if planned in t else None}
        for key, market_name in ((weim_key, "WEIM"), (edam_key, "EDAM")):
            first_day = _first_day(t, key)
            if first_day is not None and first_day > on and (inp.baa is None or inp.baa == b):
                upcoming.append({"baa": b, "market": market_name, "day": first_day.isoformat()})
        if inp.baa is None or inp.baa == b:
            rows.append(row)
    upcoming.sort(key=lambda u: (u["day"], u["baa"]))
    weim_start, edam_start = first, _first_day(t, "edam.member.CISO")
    p = K.provenance(ctx, m, {"on": on, "params": K.file_stamp(d.params_dir()) is not None,
                              "atl_apnode": _atl_day(d, on)}, K.terms_codes(d, [ATL_PRODUCT]) or [notes.TERMS_CODE],
                     reads=_footprint_reads(atl is not None))
    if p["synthetic"]:  # the result's lead says "what this read is invented": here that is the check, not the BAA rows
        out_notes.append("only `atl_check` read the files folder (with each row's `elap_start`); the rest of the BAA rows "
                         "are the real, cited tables")
    out = {"on": on.isoformat(), "weim_active": on >= weim_start, "edam_active": edam_start is not None and on >= edam_start,
           "areas": rows[: inp.limit], "total": len(area_ids), "upcoming": upcoming, "atl_check": atl, "notes": out_notes}
    if partial:
        out["partial"] = True
    p["inferred"] = {}  # the BAA rows are the dated tables: nothing is inferred, so `basis` is published
    p["credit"] = notes.CREDIT
    p["must_know"] = must_know()
    out["provenance"] = p
    return credited(K.plain(out))


def _footprint_extra(inp: FootprintIn, m, d) -> dict:
    on = inp.on or dt.datetime.now(dt.timezone.utc).date()
    day = _atl_day(d, on)
    return {"on": on.isoformat(), "params": K.file_stamp(d.params_dir()),
            "atl_apnode": stamp_files(d, ATL_PRODUCT, [day]) if day else None,
            "synthetic": K.synthetic_state(m, *_footprint_reads(day is not None)),  # a new mark is a new run
            "today": dt.datetime.now(dt.timezone.utc).date().isoformat() if inp.on is None else None}


register(K.MarketOp("caiso.footprint", "Which balancing authority areas are in the WEIM and the EDAM on a day: each one's role, "
            "the processes it clears in and its entry days, with each ELAP's start from your own pricing-node list when "
            "one is in your files folder (provenance.must_know holds the CAISO caveats)", FootprintIn, run_footprint, output=FootprintOut, group=GROUP, side_effects=False,
            hash_extra=safely(_footprint_extra),
            examples=["chatlmp caiso footprint --on 2026-11-01", "chatlmp caiso footprint --on 2026-11-01 --baa PACE"],
            next=["chatlmp caiso ghg --help", "chatlmp caiso ir --help", "chatlmp markets decompose --market caiso",
                  *notes.lines(notes.OPS["caiso.footprint"])]))


# ---- caiso.ghg --------------------------------------------------------------------------------------------------------
class WindowIn(Input):
    start: dt.date | None = Field(None, description="the first day (default: the last --days days the archive holds)")
    days: int = Field(1, ge=1, le=366, description="how many days")
    limit: int = Field(20, ge=1, le=100000, description="rows of each ranked list (areas, locations, allowance prices)")
    wait_s: float | None = Field(None, ge=0, description="MCP and --wait: return the job handle after this long")


class GhgIn(WindowIn):
    source: Literal["dam_lmp", "hasp_lmp", "fmm_lmp", "rtd_lmp"] = Field(
        "dam_lmp", description="the price run: dam_lmp (day-ahead), hasp_lmp, fmm_lmp or rtd_lmp (real time)")
    baa: str | None = Field(None, max_length=32, description="only this balancing authority area")
    location: str | None = Field(None, max_length=128, description="only locations whose id contains this text")


class GhgOut(CaisoOut):
    market: str
    currency: str = Field(description="what every price and money figure here is in (`Market.currency`); nothing is converted")
    source: str
    process: str
    days: list[str] = Field(description="the days read")
    days_without_data: list[dict] = Field(description="days asked but not read, each with the reason")
    regulation_areas: dict = Field(description="per day: the GHG regulation areas active in this process")
    dam_component_possible: dict = Field(description="per day: whether the day-ahead GHG component can be nonzero")
    areas: list[dict] = Field(description="per BAA: location-intervals, nonzero ones, and min, mean and max of the GHG "
                                          "component; largest |GHG| first")
    locations: list[dict] = Field(description="the locations with the largest |GHG| over the window: BAA, intervals, "
                                              "nonzero intervals, mean, min and max")
    total_locations: int = Field(description="locations seen before --limit")
    intervals: list[str] = Field(description="interval ends (UTC) of `series`, at most 2000")
    series: list[dict] = Field(description="per BAA: the mean GHG component at each of `intervals`")
    allowance: list[dict] = Field(description="published GHG allowance prices on the window, where archived")
    flags: list[str] = Field(description="values that break the dated rule, in words (empty when none)")
    notes: list[str]
    partial: bool | None = Field(None, description="cancelled: the days finished so far")


def run_ghg(inp: GhgIn, ctx) -> dict:
    m, d = market()
    product = P.PRICE_PRODUCTS[inp.source]
    process = SOURCE_PROCESS[inp.source]
    days, absent = picked(d, product, inp.start, inp.days, f"{inp.source} prices")
    area_ids = [a.id for a in m.areas]
    if inp.baa is not None and inp.baa not in area_ids:
        raise AgentError("not_found", f"no balancing authority area {inp.baa!r} in CAISO's footprint tables",
                         f"one of {', '.join(area_ids)}", {"market": MARKET_ID})
    t = table()
    ghg_col = next(k for k, v in lmp_data.items().items() if v == "ghg")
    if inp.baa is not None and inp.source == "dam_lmp":
        out_of_da = [x for x in days if inp.baa not in active_areas(m, t, x, "da")]
        if len(out_of_da) == len(days):
            raise AgentError("not_found", f"{inp.baa} clears no day-ahead market on {days[0]}: WEIM is real time only, "
                             "and WEIM-only nodes show $0 in day-ahead files",
                             "ask --source rtd_lmp, fmm_lmp or hasp_lmp for that BAA, or `chatlmp caiso footprint "
                             f"--on {days[0]}` for who is in the EDAM",
                             {"market": MARKET_ID, "baa": inp.baa})
    frames: list = []
    without: list[dict] = [{"day": x.isoformat(), "reason": f"no {inp.source} files for that day"} for x in absent]
    regions, possible, flags, allowance = {}, {}, [], []
    out_notes: list[str] = []
    done: list[dt.date] = []
    cancelled = False
    for i, day in enumerate(days):
        testhooks.at("caiso.ghg.day")  # a held or killed runner, between days (tests only)
        if ctx.cancelled():
            cancelled = True
            break
        regions[day.isoformat()] = ghg_rules.regions_active(day, process)
        possible[day.isoformat()] = ghg_rules.dam_component_possible(day)
        f, found = unread(d.prices(day, inp.source))
        if f is None or not len(f):
            without.append({"day": day.isoformat(), "reason": "; ".join(found) or f"no {inp.source} files for that day"})
            _tick(ctx, i + 1, len(days))
            continue
        out_notes += found
        if inp.baa is not None:
            f = f[f["area"] == inp.baa]
        if inp.location is not None:
            f = f[f["location"].astype(str).str.contains(inp.location, regex=False)]
        if not len(f):
            without.append({"day": day.isoformat(), "reason": "nothing matches --baa or --location that day"})
            _tick(ctx, i + 1, len(days))
            continue
        done.append(day)
        keep = f[["interval_end", "location", "area", ghg_col]].rename(columns={ghg_col: "ghg"})
        frames.append(keep.assign(_day=day))
        if inp.source == "dam_lmp" and not ghg_rules.dam_component_possible(day):
            nz = keep[keep["ghg"].fillna(0.0).abs() > 1e-9]
            if len(nz):
                flags.append(f"{day}: {len(nz)} location-intervals carry a nonzero day-ahead GHG component before the "
                             "EDAM go-live (2026-05-01), when it must be identically zero: check the file")
        rows_allowance, found = unread(d.parsed(GHG_ALLOWANCE, day))
        for row in (rows_allowance or []):
            allowance.append({"day": day.isoformat(), "item": row.item, "value": num(row.value, 4)})
        out_notes += found
        _tick(ctx, i + 1, len(days))
    area_rows, loc_rows = [], []
    intervals: list = []
    series = []
    if frames:
        import pandas as pd

        all_rows = pd.concat(frames, ignore_index=True)
        for area, g in all_rows.groupby("area", sort=True):
            v = g["ghg"].astype(float)
            area_rows.append({"area": str(area), "n": int(v.notna().sum()), "nonzero": int((v.abs() > 1e-9).sum()),
                              "min": num(v.min()), "mean": num(v.mean()), "max": num(v.max())})
        area_rows.sort(key=lambda r: -max(abs(r["min"] or 0.0), abs(r["max"] or 0.0)))
        by_loc = all_rows.groupby(["location", "area"], sort=True)["ghg"]
        loc = by_loc.agg(["size", "mean", "min", "max", lambda s: int((s.abs() > 1e-9).sum())])
        loc.columns = ["n", "mean", "min", "max", "nonzero"]
        loc["abs"] = loc[["min", "max"]].abs().max(axis=1)
        for (location, area), r in loc.sort_values("abs", ascending=False).head(inp.limit).iterrows():
            loc_rows.append({"location": str(location), "area": str(area), "n": int(r["n"]), "nonzero": int(r["nonzero"]),
                             "mean": num(r["mean"]), "min": num(r["min"]), "max": num(r["max"])})
        pivot = all_rows.groupby(["area", "interval_end"], sort=True)["ghg"].mean().unstack("area").sort_index()
        all_ivs = list(pivot.index)
        ivs = all_ivs[-SERIES_MAX:]
        if len(all_ivs) > SERIES_MAX:
            out_notes.append(f"series keeps the last {SERIES_MAX} of {len(all_ivs)} intervals")
        intervals = [K.iso(t_.to_pydatetime() if hasattr(t_, "to_pydatetime") else t_) for t_ in ivs]
        p_ivs = pivot.loc[ivs]
        series = [{"area": str(a), "ghg": [num(x) for x in p_ivs[a]]} for a in p_ivs.columns]
        if inp.source == "dam_lmp" and not flags and all(not possible.get(x.isoformat(), True) for x in done):
            out_notes.append("the day-ahead GHG component is identically zero on these days: the rule predates the EDAM")
    if not frames and not cancelled:
        out_notes.append("no day had data to read")
    out = {"market": MARKET_ID, "currency": K.market_currency(m, done[-1] if done else None), "source": inp.source,
           "process": process, "days": [x.isoformat() for x in done],
           "days_without_data": without, "regulation_areas": regions, "dam_component_possible": possible,
           "areas": area_rows[: inp.limit], "locations": loc_rows, "total_locations": int(loc.shape[0]) if frames else 0,
           "intervals": intervals, "series": series, "allowance": allowance[: inp.limit], "flags": flags,
           "notes": capped(out_notes)}
    if cancelled:
        out["partial"] = True
    out = K.plain(out)
    read = {"source": inp.source, "days": [x.isoformat() for x in days], "products": [product, GHG_ALLOWANCE]}
    out["_prov"] = prov(m, read, [product], d, reads=("prices",))
    return credited(out)


def _ghg_extra(inp: GhgIn, m, d) -> dict:
    product = P.PRICE_PRODUCTS[inp.source]
    days = window(d.days(product), inp.start, inp.days)
    return {"days": [x.isoformat() for x in days], **stamp_files(d, product, days),
            **stamp_files(d, GHG_ALLOWANCE, days), "params": K.file_stamp(d.params_dir()),
            "synthetic": K.synthetic_state(m, "prices")}  # a new mark is a new run


register(K.MarketOp("caiso.ghg", "CAISO's greenhouse-gas price component over days: per BAA and location, which GHG regulation "
            "areas were active, the published allowance price, and any value that breaks the dated rule (a job; "
            "provenance.must_know holds the CAISO caveats)",
            GhgIn, run_ghg, output=GhgOut, group=GROUP, long=True, job_prefix="cghg", side_effects=False,
            hash_extra=safely(_ghg_extra),
            examples=["chatlmp caiso ghg --start 2026-10-01 --days 1",
                      "chatlmp caiso ghg --source rtd_lmp --baa PACW --start 2026-10-01 --days 7 --limit 50 --detach"],
            next=["chatlmp jobs results <job>", "chatlmp markets decompose --market caiso --day <day>",
                  "chatlmp caiso footprint --on <day>", *notes.lines(notes.OPS["caiso.ghg"])]))


# ---- caiso.ir ---------------------------------------------------------------------------------------------------------
class IrIn(WindowIn):
    baa: str | None = Field(None, max_length=32, description="only this EDAM balancing authority area")
    product: Literal["IRU", "IRD", "RCU", "RCD"] | None = Field(None, description="only this product")


class IrOut(CaisoOut):
    market: str
    currency: str = Field(description="what every price and money figure here is in (`Market.currency`); nothing is converted")
    days: list[str] = Field(description="the days read")
    days_without_data: list[dict] = Field(description="days asked but not read, each with the reason")
    products: list[dict] = Field(description="per BAA and product: nodes, node-intervals, mean, min and max of the "
                                             "marginal clearing price, the mean capacity, congestion and loss parts, "
                                             "and the largest |price - parts|")
    requirements: list[dict] = Field(description="published requirements and awards per BAA or region, product and item "
                                                 "(mean over the window), where archived")
    parameters: dict = Field(description="the rules in force on the last day: deployment factor, procurement curve cap, "
                                         "price parts, whether IR is in the AS cascade")
    notes: list[str]
    partial: bool | None = Field(None, description="cancelled: the days finished so far")


def _unpriced(rows) -> set[str]:
    """The nodes of a day's capacity file at $0 (or blank) in every item, product and hour: not priced there, as a node at
    $0 in every item of the day-ahead file is not (provider, "Zero nodes")."""
    priced: dict[str, bool] = {}
    for r in rows:
        priced[r.node] = priced.get(r.node, False) or any(v not in (None, 0.0) for v in (r.price, r.capacity,
                                                                                            r.congestion, r.loss))
    return {n for n, p in priced.items() if not p}


def _ir_first(t) -> dt.date:
    return t.history("reserves.ir.products")[0].effective_from


def _parameters(day: dt.date, t) -> dict:
    return {"as_of": day.isoformat(), "deployment_factor": imbalance.deployment_factor(day),
            "procurement_cap": imbalance.procurement_cap(day),
            "price_parts": {"IRU": list(imbalance.price_parts("iru", day)), "RCU": list(imbalance.price_parts("rcu", day))},
            "ir_in_as_cascade": bool(t.at("reserves.ir.in_as_cascade", day).value),
            "as_cascade": list(cascade(day))}


def run_ir(inp: IrIn, ctx) -> dict:
    from ..market import MARKET

    m, d = market()
    t = table()
    first = _ir_first(t)
    if inp.start is not None and inp.start < first:
        raise AgentError("invalid_input", f"imbalance reserves and reliability capacity exist only from {first}: "
                         f"--start {inp.start} is before the EDAM go-live",
                         f"--start {first} or later", {"market": MARKET_ID, "first": first.isoformat()})
    days, absent = picked(d, CAP_PRICE_PRODUCT, inp.start, inp.days, "imbalance reserve and reliability capacity prices")
    if all(x < first for x in days):
        raise AgentError("invalid_input", f"imbalance reserves and reliability capacity exist only from {first}: the "
                         f"archive's {CAP_PRICE_PRODUCT} days in this window end on {days[-1]}",
                         f"--start {first} or later, once the archive holds such a day",
                         {"market": MARKET_ID, "first": first.isoformat()})
    area_ids = [a.id for a in m.areas]
    if inp.baa is not None and inp.baa not in area_ids:
        raise AgentError("not_found", f"no balancing authority area {inp.baa!r} in CAISO's footprint tables",
                         f"one of {', '.join(area_ids)}", {"market": MARKET_ID})
    if inp.baa is not None and not any(inp.baa in active_areas(m, t, x, "da") for x in days if x >= first):
        raise AgentError("not_found", f"{inp.baa} is in no EDAM day of this window: WEIM is real time only, and imbalance "
                         "reserves and reliability capacity clear in the day-ahead market",
                         f"`chatlmp caiso footprint --on {days[-1]}` says who is in the EDAM", {"market": MARKET_ID, "baa": inp.baa})
    known = {loc.id: loc.area for loc in MARKET.locations}
    acc: dict[tuple[str, str], dict] = {}
    reqs: dict[tuple[str, str, str], list[float]] = {}
    without: list[dict] = [{"day": x.isoformat(), "reason": f"no {CAP_PRICE_PRODUCT} files for that day"} for x in absent]
    out_notes: list[str] = []
    done: list[dt.date] = []
    cancelled = False
    outside: set[str] = set()
    for i, day in enumerate(days):
        testhooks.at("caiso.ir.day")  # a held or killed runner, between days (tests only)
        if ctx.cancelled():
            cancelled = True
            break
        if day < first:
            without.append({"day": day.isoformat(), "reason": f"before the products exist ({first})"})
            continue
        edam = set(active_areas(m, t, day, "da"))
        if inp.baa is not None and inp.baa not in edam:
            without.append({"day": day.isoformat(), "reason": f"{inp.baa} is not in the EDAM that day (`chatlmp caiso "
                                                              "footprint`)"})
            continue
        res, found = unread(d.parsed(CAP_PRICE_PRODUCT, day))
        if not res:
            without.append({"day": day.isoformat(), "reason": "; ".join(found) or f"no {CAP_PRICE_PRODUCT} files for that day"})
            continue
        out_notes += found
        unpriced = _unpriced(res)
        if unpriced:
            out_notes.append(f"{day}: {len(unpriced)} nodes at $0 in every item and hour of the capacity file left out: "
                             "not priced there (WEIM-only BAAs and transfer nodes), as in the day-ahead prices "
                             f"({', '.join(sorted(unpriced)[:5])}{' and more' if len(unpriced) > 5 else ''})")
        n_day = 0
        by_price = d.node_areas(day)
        for r in res:
            if r.node in unpriced:
                continue
            loc = r.node.removesuffix(lmp_data.APND)
            area = by_price.get(loc) or node_area(loc, area_ids, known)
            if area not in edam:
                outside.add(area)
                continue
            if (inp.baa is not None and area != inp.baa) or (inp.product is not None and r.product != inp.product):
                continue
            n_day += 1
            e = acc.setdefault((area, r.product), {"nodes": set(), "n": 0, "sum": {}, "count": {}, "min": None, "max": None,
                                                   "residual": None})
            e["nodes"].add(r.node)
            e["n"] += 1
            for k, v in (("price", r.price), ("capacity", r.capacity), ("congestion", r.congestion), ("loss", r.loss)):
                if v is not None:
                    e["sum"][k] = e["sum"].get(k, 0.0) + v
                    e["count"][k] = e["count"].get(k, 0) + 1
            if r.price is not None:
                e["min"] = r.price if e["min"] is None else min(e["min"], r.price)
                e["max"] = r.price if e["max"] is None else max(e["max"], r.price)
            if r.residual is not None:
                e["residual"] = max(e["residual"] or 0.0, abs(r.residual))
        if not n_day:
            without.append({"day": day.isoformat(), "reason": "no capacity price matches --baa or --product that day"})
            continue
        done.append(day)
        rows_req, found = unread(d.parsed(CAP_REQ_PRODUCT, day))
        out_notes += found
        for v in (rows_req or []):
            if v.value is None:
                continue
            if inp.product is not None and v.code != inp.product:
                continue
            if inp.baa is not None and v.region != inp.baa:
                continue
            reqs.setdefault((v.region, v.code, v.item), []).append(float(v.value))
        _tick(ctx, i + 1, len(days))
    prods = []
    for (area, product), e in sorted(acc.items()):
        avg = lambda k: num(e["sum"][k] / e["count"][k]) if e["count"].get(k) else None  # noqa: E731
        prods.append({"area": area, "product": product, "nodes": len(e["nodes"]), "n": e["n"], "mean": avg("price"),
                      "min": num(e["min"]), "max": num(e["max"]), "capacity_mean": avg("capacity"),
                      "congestion_mean": avg("congestion"), "loss_mean": avg("loss"), "max_residual": num(e["residual"], 5)})
    prods.sort(key=lambda r: (-(abs(r["mean"]) if r["mean"] is not None else 0.0), r["area"], r["product"]))
    requirements = [{"region": a, "product": p, "item": i, "n": len(v), "mean": num(np.mean(v))}
                    for (a, p, i), v in sorted(reqs.items())]
    if not done and not cancelled:
        out_notes.append("no day had data to read")
    if done and not requirements:
        out_notes.append(f"no readable {CAP_REQ_PRODUCT} files for these days: prices only, without requirements and awards")
    if outside:
        out_notes.append(f"nodes of BAAs outside the day's EDAM ({', '.join(sorted(outside))}) were left out: "
                         "WEIM is real time only")
    if {"RCU", "RCD"} <= {p for _, p in acc}:  # the published sign convention of the capacity file's layout
        out_notes.append("RCU and RCD prices can be published with opposite signs: a negative RCU mean may be that "
                         "published convention; compare magnitudes, never add the two")
    params_day = done[-1] if done else next(x for x in reversed(days) if x >= first)
    out = {"market": MARKET_ID, "currency": K.market_currency(m, done[-1] if done else None),
           "days": [x.isoformat() for x in done], "days_without_data": without,
           "products": prods[: inp.limit], "requirements": requirements[: inp.limit], "parameters": _parameters(params_day, t),
           "notes": capped(out_notes)}
    if cancelled:
        out["partial"] = True
    out = K.plain(out)
    out["_prov"] = prov(m, {"days": [x.isoformat() for x in days], "products": [CAP_PRICE_PRODUCT, CAP_REQ_PRODUCT]},
                        [CAP_PRICE_PRODUCT], d, reads=("prices",))
    return credited(out)


def _ir_extra(inp: IrIn, m, d) -> dict:
    days = window(d.days(CAP_PRICE_PRODUCT), inp.start, inp.days)
    return {"days": [x.isoformat() for x in days], **stamp_files(d, CAP_PRICE_PRODUCT, days),
            **stamp_files(d, CAP_REQ_PRODUCT, days), "params": K.file_stamp(d.params_dir()),
            "synthetic": K.synthetic_state(m, "prices")}  # a new mark is a new run


register(K.MarketOp("caiso.ir", "Imbalance reserve (IRU, IRD) and reliability capacity (RCU, RCD) prices per EDAM BAA, with "
            "their parts, published requirements and awards, and the parameters in force (a job; provenance.must_know "
            "holds the CAISO caveats)", IrIn, run_ir,
            output=IrOut, group=GROUP, long=True, job_prefix="cir", side_effects=False, hash_extra=safely(_ir_extra),
            examples=["chatlmp caiso ir --start 2026-11-01 --days 1",
                      "chatlmp caiso ir --start 2026-11-01 --days 7 --baa PACE --product IRU --detach"],
            next=["chatlmp jobs results <job>", "chatlmp markets params --market caiso --at <day> --prefix ir.",
                  "chatlmp caiso footprint --on <day>", *notes.lines(notes.OPS["caiso.ir"])]))


# ---- caiso.files and caiso.import --------------------------------------------------------------------------------------
def _terms() -> dict:
    return {"url": F.TERMS_URL, "read_on": F.TERMS_READ_ON.isoformat(), "quote": list(F.TERMS_QUOTES),
            "credit": F.CREDIT, "download_page": F.DOWNLOAD_PAGE, "code": notes.TERMS_CODE}


class FilesIn(Input):
    limit: int = Field(100, ge=1, le=100000, description="product rows shown")


class FilesOut(CaisoOut):
    folder: str = Field(description="the files folder ($CHATLMP_CAISO_FILES, else <data>/caiso/files)")
    env: str = Field(description="the variable that names the folder")
    exists: bool
    products: list[dict] = Field(description="per OASIS report the folder holds: product, title, report, files, days, "
                                             "first and last day")
    unrecognised: int = Field(description="files under the folder whose name is not an OASIS download this package reads")
    terms: dict = Field(description="CAISO's terms: url, the day read, the quoted lines, the credit line every output "
                                    "showing OASIS content carries, and the page to download files from by hand")
    notes: list[str]


def run_files(inp: FilesIn, ctx) -> dict:
    m, d = market()
    root = d.files_dir()
    index, unknown = P.scan(root)
    rows = []
    for p in F.PRODUCTS:
        days = sorted(index.get(p.key, {}))
        if days:
            rows.append({"product": p.key, "title": p.title, "report": p.report,
                         "files": sum(len(v) for v in index[p.key].values()), "days": len(days),
                         "first": days[0].isoformat(), "last": days[-1].isoformat()})
    out_notes = []
    if not root.is_dir():
        out_notes.append("the folder does not exist yet: `chatlmp caiso import --files PATH` makes it")
    elif not rows:
        out_notes.append("no OASIS file the package reads is in the folder yet")
    if unknown:
        shown = ", ".join(str(f.relative_to(root)) for f in unknown[:5])
        out_notes.append(f"{len(unknown)} files are not read (not an OASIS download name this package knows, or more "
                         f"than one day per file): {shown}{' and more' if len(unknown) > 5 else ''}")
    out = K.plain({"folder": str(root), "env": F.FILES_ENV, "exists": root.is_dir(), "products": rows[: inp.limit],
                   "unrecognised": len(unknown), "terms": _terms(), "notes": out_notes})
    out["provenance"] = _short_prov(ctx, m, {"folder": str(root)}, ("data",))
    return credited(out)


def _short_prov(ctx, m, read: dict, reads: tuple[str, ...]) -> dict:
    """The provenance of a short op (the core adds one only to jobs): the shared block, the terms code, the credit line
    and what an agent must know."""
    p = K.provenance(ctx, m, read, [notes.TERMS_CODE], reads=reads)
    p["credit"] = notes.CREDIT
    p["must_know"] = must_know()
    return p


def _files_extra(inp: FilesIn, m, d) -> dict:
    root = d.files_dir()
    index, unknown = P.scan(root)
    return {"folder": str(root), "files": sorted((str(f.relative_to(root)), f.stat().st_size, f.stat().st_mtime_ns)
                                                 for days in index.values() for fs in days.values() for f in fs),
            "unknown": len(unknown), "synthetic": K.synthetic_state(m, "data")}


register(K.MarketOp("caiso.files", "Which OASIS files are in your CAISO files folder (per report: files, days, first and "
            "last day), with CAISO's terms and the credit line; nothing is fetched (provenance.must_know holds the CAISO "
            "caveats)", FilesIn, run_files, output=FilesOut, group=GROUP, side_effects=False,
            hash_extra=safely(_files_extra),
            examples=["chatlmp caiso files", "chatlmp caiso files --limit 10"],
            next=["chatlmp caiso import --files <file or folder>", "chatlmp markets decompose --market caiso",
                  "chatlmp caiso footprint --on <day>", *notes.lines(notes.OPS["caiso.files"])]))


class ImportIn(Input):
    # Not required by the model, so the CLI takes it as the `--files` flag (a required `files` would be positional); the
    # validator still refuses an empty list.
    files: list[str] = Field(default_factory=list, max_length=10000, validate_default=True,
                             description="OASIS files you downloaded (zips as OASIS serves them, or a single report's "
                                         "CSV), or folders of them (walked for files; repeat --files for each), e.g. "
                                         "`--files 20261103_20261103_DAM_LMP_GRP_N_N_v1_csv.zip`")
    limit: int = Field(200, ge=1, le=100000, description="file rows shown")

    @field_validator("files")
    @classmethod
    def _some(cls, v: list[str]) -> list[str]:
        if not v:
            raise ValueError("name at least one file or folder: --files <path> (repeatable)")
        return v


class ImportOut(CaisoOut):
    folder: str = Field(description="the files folder the files were copied into")
    imported: int = Field(description="files copied in")
    unchanged: int = Field(description="files whose same bytes were already there under that name")
    refused: int = Field(description="files not copied, each with its reason")
    files: list[dict] = Field(description="per file: path given, name, status (imported, unchanged or refused), product, "
                                          "day, reason, and where it is stored inside the folder")
    total: int = Field(description="files considered before --limit")
    notes: list[str]


def run_import(inp: ImportIn, ctx) -> dict:
    m, d = market()
    got = d.import_files(list(inp.files))  # the provider's import hook, the one the shared layer is to call too
    out_notes = [f"nothing was fetched: the files came from the paths given; {F.CREDIT} — credit the California ISO "
                 "wherever you show their content"]
    if got["hidden"]:
        out_notes.append(f"{got['hidden']} hidden files in the folders given were skipped")
    if got["refused"]:
        out_notes.append("a refused file was not copied; its reason says what to do")
    rows = sorted(got["files"], key=lambda o: ({"refused": 0, "imported": 1, "unchanged": 2}[o["status"]], o["path"]))
    out = K.plain({"folder": got["folder"], **{s: got[s] for s in ("imported", "unchanged", "refused")},
                   "files": rows[: inp.limit], "total": len(rows), "notes": out_notes})
    out["provenance"] = _short_prov(ctx, m, {"folder": got["folder"], "paths": len(inp.files)}, ("params",))
    return credited(out)


register(K.MarketOp("caiso.import", "Copy OASIS files you downloaded yourself (or folders of them) into your CAISO files "
            "folder: each is read with its report's own reader first, then imported, unchanged (same bytes already "
            "there) or refused with the reason; never overwrites a different file the readers can read and never "
            "contacts a host (provenance.must_know holds the CAISO caveats)",
            ImportIn, run_import, output=ImportOut, group=GROUP, side_effects=True, per_request=True,
            hash_extra=lambda inp: {"at": dt.datetime.now(dt.timezone.utc).isoformat()},
            examples=["chatlmp caiso import --files ~/Downloads/20261103_20261103_DAM_LMP_GRP_N_N_v1_csv.zip",
                      "chatlmp caiso import --files ~/Downloads/oasis/ --files ~/Downloads/more/"],
            next=["chatlmp caiso files", "chatlmp markets decompose --market caiso --day <day>",
                  *notes.lines(notes.OPS["caiso.import"])]))

