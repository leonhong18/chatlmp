"""PJM's own agent ops: the things the generic `markets.*` ops do not cover. Everything else takes `--market pjm` on a
`markets.*` op.

| Op | Reads | Answers |
|---|---|---|
| `pjm.contingency-graph` | `pjm-contingency-list.xml` | the station graph its single-line contingencies imply; a station's neighbours; a contingency search |
| `pjm.reserves` | `da_reserve_market_results`, `reserve_market_results`, the parameter tables | clearing prices per requirement set and product, the cascade check, shortage and cap flags (a job) |
| `pjm.import` | the files you name | each file filed in the PJM files folder, or skipped with the reason (`files.py`) |

**The contract** (the core's docs/agents.md, "Conformance"). Each op has examples and `next`, an output model, a refusal
with the reason when something it needs is missing (`unavailable`, exit 4: the files folder, the file), `partial` on
cancellation, and `hash_extra` naming every file vintage it read. The two readers write nothing beyond their result
(`side_effects=False`); `pjm.import` copies the files you name into the files folder (`side_effects=True`, every request
its own run). None takes a case (no network is solved), none contacts a host.

The statements every PJM result must be read with (`guidance.py`) are in each reader's summary, so they reach `--help`
and the MCP tool description, which is where an agent outside this repository finds them. The readers register as
`MarketOp`, so a result leads with what must be read first (`READ_FIRST`) and says when its data is invented
(`synthetic_mark`).
"""
from __future__ import annotations

import datetime as dt
import time
from collections import Counter, defaultdict
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Literal

from chatlmp.agent import testhooks
from chatlmp.agent.errors import AgentError
from chatlmp.agent.ops import Input, Op, Output, register
from chatlmp_markets import registry
from chatlmp_markets.commands import common as K
from chatlmp_markets.commands.common import num
from chatlmp_markets.params import MissingParam
from pydantic import Field, field_validator

from .. import files as F
from ..backcast.provider import ARCHIVE_ENV, CONTINGENCY_LIST, FILL_FIX, RESERVE_FEEDS, STATIC_FIX
from ..data import reserves as reserve_adapter
from ..data.contingencies import edge_reason, station_edges
from ..guidance import help_block
from ..tables import MARKET_ID, table

GROUP = "pjm"
PENALTY_TOL = 0.005  # $/MWh: the rounding a price is compared with a penalty factor at
MW_TOL = 0.05  # MW: published to a tenth, so a smaller difference is rounding
ARCHIVE_FIX = (f"{FILL_FIX}; or point ${ARCHIVE_ENV} at a folder of plain exports (`<feed>.csv`), for example "
               f"`{ARCHIVE_ENV}=$HOME/pjm-files chatlmp pjm reserves`")


def _market():
    return K.market(MARKET_ID)


# the list's own next step, not a read-only status command
LIST_FIX = (f"save PJM's public contingency list from pjm.com as {CONTINGENCY_LIST} yourself, under PJM's terms, then "
            f"`chatlmp pjm import --files {CONTINGENCY_LIST}` and `chatlmp pjm contingency-graph --limit 20`; nothing here "
            "fetches it")


def _where() -> str:
    return f"{F.files_root()} (${ARCHIVE_ENV}, else <CHATLMP_DATA>/pjm/files)"


def _no_archive(what: str) -> AgentError:
    return AgentError("unavailable", f"market 'pjm' has no {what}: no folder of PJM files at {_where()}",
                      ARCHIVE_FIX, {"market": MARKET_ID, "needs": ARCHIVE_ENV})


# ---- pjm.contingency-graph ---------------------------------------------------------------------------------------
class GraphIn(Input):
    on: dt.date | None = Field(None, description="read the newest list dated on or before this day (default: the "
                                                 "newest list recorded)")
    station: str | None = Field(None, max_length=128, description="one station (exact, ignoring case): its neighbours "
                                                                  "and the contingencies that name it")
    q: str | None = Field(None, max_length=128, description="only contingencies whose name contains this text")
    kv: float | None = Field(None, ge=0, le=1200, description="only edges of this voltage (kV), e.g. 500")
    limit: int = Field(50, ge=1, le=100000, description="rows of each list")


class GraphOut(K.Out):
    as_of: str | None = Field(description="the list's own timestamp (EPT wall time, as published)")
    file: str = Field(description="the list file read")
    contingencies: dict = Field(description="total, active and inactive contingencies; by equipment type")
    graph: dict = Field(description="stations and edges (after --kv), edges by kV, edges_total (before --kv), and "
                                    "left_out: how many contingencies gave no edge and why (edges_total + left_out = "
                                    "the contingencies)")
    top_stations: list[dict] = Field(description="stations by degree: station, degree, the kV levels of its edges")
    station: dict | None = Field(description="with --station: found, degree, neighbours (station, the kV levels) and "
                                             "the contingencies naming it")
    matches: list[dict] = Field(description="with --q: seq, name, active, default, stations, equipment")
    edges: list[dict] = Field(description="edges shown: a, b, kV, the contingency sequence number")
    partial: bool | None = Field(None, description="cancelled: what was computed so far")
    issues: list[str] = Field(description="what the adapter noted about the file")
    notes: list[str]


def _edge_notes() -> list[str]:
    return ["Edges are inferred from breaker lists: only an active contingency with one line, no transformer and "
            "exactly two stations, both with equipment at the line's kV, gives an edge. No impedances, ratings, or "
            "coordinates exist here.",
            STATION_NAMES]


# What the station names are, and what PJM's terms allow (not "private to this machine", which nothing enforces: the
# CLI and MCP both hand them to the agent's model, which may run elsewhere).
STATION_NAMES = ("Station names are PJM's EMS names from its public contingency list, not map locations. pjm.com files "
                 "confer no licence: use them, and anything built from them, for your own work and do not republish them. "
                 "This result goes wherever your agent sends it, an MCP client's model included, which may run off this "
                 "machine.")


def run_graph(inp: GraphIn, ctx) -> dict:
    m = _market()
    d = K.data(m)
    if d.files() is None:
        raise AgentError("unavailable", f"market 'pjm' has no contingency list: no folder of PJM files at {_where()}",
                         f"{LIST_FIX}; or point ${ARCHIVE_ENV} at a folder holding it",
                         {"market": MARKET_ID, "needs": ARCHIVE_ENV})
    got = d.contingency_list(inp.on)
    if got is None:
        if d.files().has(CONTINGENCY_LIST):
            raise AgentError("not_found", f"market 'pjm' has no contingency list dated on or before {inp.on}",
                             "omit --on for the newest list saved", {"market": MARKET_ID})
        raise AgentError("unavailable", "market 'pjm' has no contingency list among its files (product "
                         "static-contingency-list)", LIST_FIX,
                         {"market": MARKET_ID, "needs": "static-contingency-list"})
    parsed, path = got
    records = parsed.records
    partial = False
    edges = []
    every = [] if ctx.cancelled() else station_edges(parsed)
    partial = ctx.cancelled()
    for a, b, kv, _, source in every:
        if inp.kv is None or kv == inp.kv:
            edges.append({"a": a, "b": b, "kv": kv, "seq": int(source.rsplit(":", 1)[1])})
    active = sum(c.active for c in records)
    left = Counter(r for c in records if (r := edge_reason(c)) is not None)
    neighbours: dict[str, dict[str, Any]] = defaultdict(lambda: defaultdict(set))
    for e in edges:
        neighbours[e["a"]][e["b"]].add(e["kv"])
        neighbours[e["b"]][e["a"]].add(e["kv"])
    top = sorted(neighbours, key=lambda s: (-len(neighbours[s]), s))[: inp.limit]
    station = None
    if inp.station:
        key = inp.station.strip().upper()
        match = next((s for s in sorted({*neighbours, *(x for c in records for x in c.stations())}) if s.upper() == key),
                     None)
        naming = [c for c in records if match is not None and match in c.stations()]
        station = {"station": match, "found": match is not None, "degree": len(neighbours.get(match, {})) if match else 0,
                   "neighbours": [{"station": n, "kv": sorted(k)} for n, k in sorted(neighbours.get(match, {}).items())
                                  ][: inp.limit] if match else [],
                   "contingencies": [{"seq": c.seq, "name": c.name, "active": c.active} for c in naming[: inp.limit]]}
    q = (inp.q or "").lower()
    matches = [c for c in records if q and q in c.name.lower()] if q else []
    out = {"market": m.id, "as_of": parsed.meta.get("as_of").isoformat() if parsed.meta.get("as_of") else None,
           "file": path.name,
           "contingencies": {"total": len(records), "active": active, "inactive": len(records) - active,
                             "equipment": dict(Counter(e.type for c in records for e in c.equipment))},
           "graph": {"stations": len(neighbours), "edges": len(edges), "edges_total": len(every),
                     "by_kv": dict(sorted(Counter(f"{e['kv']:g}" for e in edges).items())),
                     "left_out": dict(left)},
           "top_stations": [{"station": s, "degree": len(neighbours[s]),
                             "kv": sorted({k for v in neighbours[s].values() for k in v})} for s in top],
           "station": station,
           "matches": [{"seq": c.seq, "name": c.name, "active": c.active, "default": c.default,
                        "stations": sorted(c.stations()),
                        "equipment": [{"action": e.action, "type": e.type, "station": e.station,
                                       "kv": num(e.voltage_kv, 1), "name": e.name} for e in c.equipment]}
                       for c in matches[: inp.limit]],
           "edges": edges[: inp.limit], "issues": list(parsed.issues)[:50], "notes": _edge_notes()}
    if partial:
        out["partial"] = True
    out["provenance"] = K.provenance(ctx, m, {"file": path.name, "vintage": d.vintage("contingencies", None)},
                                     K.terms_codes(d, what="contingencies"),
                                     inferred=["graph.edges: a line's other terminal, read from the contingency's breakers"],
                                     reads=("contingencies",))
    out["credit"] = F.TERMS_NOTE  # the terms of the file it read, in words, beside the code in provenance
    return K.plain(out)


def _graph_extra(inp: GraphIn) -> dict:
    m = _market()
    d = K.data(m)
    return {"market": K.market_stamp(m), "contingencies": K.plain(d.vintage("contingencies", None)),
            "terms": K.terms_codes(d, what="contingencies"),  # a new terms code is a new run
            "synthetic": K.synthetic_state(m, "contingencies")}  # a new mark is a new run


GRAPH_SUMMARY = ("The station graph PJM's public contingency list implies (one edge per single-line contingency), "
                 "a station's neighbours, and a contingency search; no impedances, ratings or coordinates.\n\n"
                 + help_block())

register(K.MarketOp("pjm.contingency-graph", GRAPH_SUMMARY, GraphIn, run_graph, output=GraphOut, group=GROUP, side_effects=False,
            hash_extra=_graph_extra,
            examples=["chatlmp pjm contingency-graph --limit 20", "chatlmp pjm contingency-graph --station ALDERTON",
                      "chatlmp pjm contingency-graph --q L500 --kv 500 --on 2026-09-16"],
            next=["chatlmp markets constraints --market pjm --day <day>", "chatlmp markets sf --market pjm --day <day>",
                  f"chatlmp pjm import --files {CONTINGENCY_LIST}  (file a newer list you saved)"]))


# ---- pjm.reserves --------------------------------------------------------------------------------------------------
class ReservesIn(Input):
    day: dt.date | None = Field(None, description="the first operating day, YYYY-MM-DD (default: the last day with "
                                                  "results)")
    days: int = Field(1, ge=1, le=366, description="how many days from --day")
    run: Literal["da", "rt"] = Field("da", description="da (day-ahead, hourly) or rt (real-time) results")
    locale: str | None = Field(None, max_length=32, description="only this published locale, exact, e.g. PJM_RTO (sub-zones vary by day: "
                                                            "omit it to see the ones present)")
    wait_s: float | None = Field(None, ge=0, description="MCP and --wait: return the job handle after this long")


class ReservesOut(K.Out):
    market: str
    currency: str = Field(description="ISO 4217 code every price in this result is in: the market's own, never converted")
    run: str
    feed: str = Field(description="the Data Miner feed read")
    days: list[str] = Field(description="the days read")
    days_without_data: list[dict] = Field(description="days asked with no results, each with the reason")
    requirement_sets: list[dict] = Field(description="per published locale: the set (rto or subzone), the market "
                                                     "definition's requirements there, and per product: intervals, "
                                                     "clearing price (min, mean, max), capped price, requirement and "
                                                     "cleared MW (each min, mean, max over the intervals; compare like "
                                                     "with like), shortage_intervals (intervals whose published cleared "
                                                     "MW is below that interval's published requirement; null when the "
                                                     "file lacks them), the "
                                                     "price-only counts at or above each penalty step, the cap")
    other_services: list[dict] = Field(description="regulation and service codes with no reserve product")
    implied_mssc: dict | None = Field(description="the most severe single contingency implied by the RTO synchronized "
                                                  "requirement (inferred: PJM does not publish it)")
    cascade: dict = Field(description="locale-intervals where a price broke SR >= PR >= secondary; a published "
                                      "violation is a finding, not a bad file")
    notes: list[str]
    partial: bool | None = Field(None, description="cancelled: the days finished so far")


PRODUCT_ORDER = ("synchronized", "nonsynchronized", "secondary")
RTO_LOCALE = "PJM_RTO"


def _value(key: str, day: dt.date) -> float | None:
    """A dated parameter on `day`, or None when the tables have no row (the flag is then not raised)."""
    try:
        return float(table().value(key, day))
    except MissingParam:
        return None


def _reserve_feed(d, inp: ReservesIn) -> tuple[str, list[dt.date]]:
    feed = RESERVE_FEEDS[inp.run]
    if d.files() is None:
        raise _no_archive("reserve results")
    if not d.files().has(feed):
        raise AgentError("unavailable", f"market 'pjm' has no {feed} among its files at {d.files().root}", FILL_FIX,
                         {"market": MARKET_ID, "needs": feed})
    return feed, d.reserve_days(inp.run)


def _days(all_days: list[dt.date], inp: ReservesIn, feed: str) -> list[dt.date]:
    if not all_days:
        raise AgentError("unavailable", f"market 'pjm': {feed} has no rows", FILL_FIX,
                         {"market": MARKET_ID, "needs": feed})
    first = inp.day or all_days[-1]
    wanted = [first + dt.timedelta(days=i) for i in range(inp.days)]
    if not set(wanted) & set(all_days):
        raise AgentError("not_found", f"market 'pjm' has no {feed} for {wanted[0]}" + (
            f" to {wanted[-1]}" if len(wanted) > 1 else ""), f"its days run from {all_days[0]} to {all_days[-1]} "
            f"({len(all_days)} days); omit --day for the last", {"market": MARKET_ID, "first": all_days[0].isoformat(),
                                                                 "last": all_days[-1].isoformat()})
    return wanted


def _stats(values: list[float]) -> dict:
    return {"n": len(values), "min": num(min(values)), "mean": num(sum(values) / len(values)), "max": num(max(values))} \
        if values else {"n": 0, "min": None, "mean": None, "max": None}


def _requirements_on(m, day: dt.date) -> tuple[dict[str, list[dict]], list[str]]:
    """The definition's requirements by location set on `day`, and why not when that day has no definition."""
    try:
        dm = registry.on(m.id, day)
    except registry.MarketRegistryError as e:
        return {}, [f"requirements on {day} are not defined: {e}"]
    out: dict[str, list[dict]] = defaultdict(list)
    for r in dm.requirements:
        out["rto" if r.locations == "PJM" else r.locations].append(
            {"id": r.id, "products": sorted(r.products), "sense": r.sense, "quantity": r.quantity, "curve": r.curve})
    return out, []


def _set_of(locale: str) -> str:
    return "rto" if locale == RTO_LOCALE else "subzone"


def _product_row(product: str, day_rows: dict[dt.date, list], notes: set[str]) -> dict:
    mcp, capped, req, cleared, shortage, compared, at_step1, at_step2, flagged = [], [], [], [], 0, 0, 0, 0, 0
    cap = None
    for day, rows in day_rows.items():
        step1_price = _value("reserve_curve.step1_penalty_factor", day)
        step2_price = _value("reserve_curve.step2_penalty_factor", day)
        day_cap = _value(f"reserve_price_cap.{product}", day)
        cap = day_cap if day_cap is not None else cap
        if step1_price is None or step2_price is None:
            notes.add(f"no reserve penalty factors in the tables on {day}: price-at-step counts leave that day out")
        for r in rows:
            mcp.append(r.mcp)
            if r.mcp_capped is not None:
                capped.append(r.mcp_capped)
            if r.requirement_mw is not None:
                req.append(r.requirement_mw)
            q = r.quantity("total_mw")
            if q is not None:
                cleared.append(q)
                if r.requirement_mw is not None:
                    compared += 1
                    shortage += q < r.requirement_mw - MW_TOL
            if step1_price is not None and r.mcp >= step1_price - PENALTY_TOL:
                at_step1 += 1
            elif step2_price is not None and r.mcp >= step2_price - PENALTY_TOL:
                at_step2 += 1
            if day_cap is not None and r.mcp > day_cap + PENALTY_TOL:
                flagged += 1
    return {"product": product, "intervals": len(mcp), "mcp": _stats(mcp), "mcp_capped_max": num(max(capped)) if capped else None,
            "requirement_mw": _stats(req), "cleared_mw": _stats(cleared), "cleared_mw_max": num(max(cleared)) if cleared else None,
            "shortage_intervals": shortage if compared else None, "price_at_or_above_step1_intervals": at_step1,
            "price_step2_to_step1_intervals": at_step2, "cap": cap, "over_cap_intervals": flagged}


def run_reserves(inp: ReservesIn, ctx) -> dict:
    m = _market()
    d = K.data(m)
    feed, all_days = _reserve_feed(d, inp)
    days = _days(all_days, inp, feed)
    records: dict[dt.date, list] = {}
    without: list[dict] = []
    partial = False
    read_days: list[dt.date] = []
    for i, day in enumerate(days):
        testhooks.at("pjm.reserves.day")  # test-only: a kill or cancel point between days
        if ctx.cancelled():
            partial = True
            break
        read_days.append(day)
        rows = d.reserve_results(day, inp.run)
        if inp.locale:
            rows = [r for r in rows if r.locale == inp.locale]
        if rows:
            records[day] = rows
        else:
            without.append({"day": day.isoformat(), "reason": f"{feed} has no rows for {day}" + (
                f" at locale {inp.locale}" if inp.locale else "")})
        if ctx.progress:
            ctx.progress(i + 1, len(days))
    if inp.locale and not records and not partial:
        present = sorted({r.locale for day in read_days for r in d.reserve_results(day, inp.run)})
        raise AgentError("not_found", f"market 'pjm' has no {feed} rows at locale {inp.locale!r}",
                         f"locales there: {', '.join(present) or 'none'} (exact, as published); omit --locale for all",
                         {"market": MARKET_ID, "locales": present})
    notes: set[str] = set()
    every = [r for rows in records.values() for r in rows]
    rows_by = defaultdict(lambda: defaultdict(lambda: defaultdict(list)))
    other: dict[str, list] = defaultdict(list)
    unmapped = sorted({r.service for r in every if r.product is None and r.service != "REG"})
    for day, rows in records.items():
        for r in rows:
            if r.product:
                rows_by[r.locale][r.product][day].append(r)
            else:
                other[r.service].append(r)
    last = max(records) if records else None
    reqs, why = _requirements_on(m, last) if last else ({}, [])
    notes.update(why)
    sets = []
    for locale in sorted(rows_by, key=lambda x: (x != RTO_LOCALE, x)):
        name = _set_of(locale)
        sets.append({"set": name, "locale": locale, "requirements": reqs.get(name, []),
                     "products": [_product_row(p, rows_by[locale][p], notes) for p in PRODUCT_ORDER
                                  if p in rows_by[locale]]})
    implied = None
    rto_sync = rows_by.get(RTO_LOCALE, {}).get("synchronized", {})
    if rto_sync:
        vals = []
        for day, rows in rto_sync.items():
            mult = _value("reserve.sync_reliability_multiplier", day)
            vals += [r.requirement_mw / mult for r in rows if r.requirement_mw is not None and mult]
        if vals:
            implied = {**_stats(vals), "inferred": True, "from": "synchronized requirement / reserve multiplier on the day",
                       "caveat": "a requirement extended for a weather alert or emergency (the extra MW are not separately "
                                 "published here) overstates it"}
    if "secondary" not in {r.product for r in every}:
        notes.add("no secondary (30-minute) reserve rows: the feed's code for it is not in the API Guide; the code 30MIN "
                  "is read as it (unverified), and a row under any other code shows up in other_services")
    if unmapped:
        notes.add(f"service codes with no reserve product: {', '.join(unmapped)}")
    violations = reserve_adapter.cascade_violations(SimpleNamespace(records=every))
    notes.add("shortage_intervals compares published MW. The price_* counts compare only the clearing price with the "
              "penalty factors: a product's price sums every requirement it counts toward, so it can reach a step with no "
              "requirement short, and marginal cost can set a price between the steps.")
    out: dict[str, Any] = {"market": m.id, "currency": m.currency, "run": inp.run, "feed": feed, "days": [x.isoformat() for x in records],
                           "days_without_data": without, "requirement_sets": sets,
                           "other_services": [{"service": s, "intervals": len(v), "mcp": _stats([x.mcp for x in v])}
                                              for s, v in sorted(other.items())],
                           "implied_mssc": implied,
                           "cascade": {"violations": len(violations), "examples": violations[:10]},
                           "notes": sorted(notes)}
    if partial:
        out["partial"] = True
    out = K.plain(out)
    read = {"feed": feed, "days": [x.isoformat() for x in read_days], "vintage": d.vintage("reserves", None)}
    inferred = ["implied_mssc: the synchronized requirement divided by the dated multiplier",
                "requirement_sets.set: any locale other than PJM_RTO is read as the active reserve sub-zone",
                "shortage_intervals: published total_mw against as_req_mw; how total_mw counts cascaded products is not "
                "confirmed on a recorded file"]
    state = K.synthetic_state(m, "reserves")
    out["_prov"] = K.plain({"market": {"id": m.id, "plugin": registry.owners().get(m.id), "title": m.title}, "read": read,
                            "terms": K.terms_codes(d, what="reserves"), "inferred": inferred,
                            **K.synthetic_fields(state), "basis": K.basis_of(inferred, state[0])})
    out["credit"] = F.TERMS_NOTE  # the terms of the files it read, in words, beside the code in provenance
    return out


def _reserves_extra(inp: ReservesIn) -> dict:
    m = _market()
    d = K.data(m)
    return {"market": K.market_stamp(m), "params": K.file_stamp(Path(d.params_dir())),
            "reserves": K.plain(d.vintage("reserves", None)),
            "terms": K.terms_codes(d, what="reserves"),  # a new terms code is a new run
            "synthetic": K.synthetic_state(m, "reserves")}  # a new mark is a new run


RESERVES_SUMMARY = ("PJM's reserve clearing by requirement set (RTO and active sub-zone) and product: prices, "
                    "requirements, cleared MW, shortage flags, the cascade check (a job: it waits and prints the result "
                    "unless you pass --detach).\n\n" + help_block())

register(K.MarketOp("pjm.reserves", RESERVES_SUMMARY, ReservesIn, run_reserves, output=ReservesOut, group=GROUP, long=True,
            job_prefix="pjr", side_effects=False, hash_extra=_reserves_extra,
            examples=["chatlmp pjm reserves", "chatlmp pjm reserves --day 2026-08-04 --days 7 --locale PJM_RTO",
                      "chatlmp pjm reserves --day 2026-08-04 --run rt --detach"],
            next=["chatlmp jobs results <job>", "chatlmp markets params --market pjm --prefix reserve.",
                  "chatlmp pjm import --files <folder>  (file the reserve results you saved from Data Miner 2)"]))


# ---- pjm.import ----------------------------------------------------------------------------------------------------
class ImportIn(Input):
    # Not required by the model, so the CLI takes it as the `--files` flag (a required `files` would be positional); the
    # validator still refuses an empty list.
    files: list[str] = Field(default_factory=list, max_length=1000, validate_default=True,
                             description="files you saved from PJM's public pages, or folders of them (walked for files; "
                                         "repeat --files for each), e.g. `--files da_hrl_lmps_20260804.csv`")

    @field_validator("files")
    @classmethod
    def _some(cls, v: list[str]) -> list[str]:
        if not v:
            raise ValueError("name at least one file or folder: --files <path> (repeatable)")
        return v


class ImportOut(Output):
    root: str = Field(description="the PJM files folder the files were filed in ($CHATLMP_PJM_ARCHIVE, else "
                                  "<CHATLMP_DATA>/pjm/files)")
    counts: dict = Field(description="files by status: filed, kept, versioned, skipped")
    rows: list[dict] = Field(description="one per file: file, product, day (YYYY-MM-DD), status (filed | kept: the same "
                                         "bytes were filed already | versioned: new bytes under a filed name, kept "
                                         "beside it as <stem>__<sha12>.<ext> | skipped: not recognised, never copied), "
                                         "path (where it is filed), reason")
    notes: list[str]


IMPORT_NOTES = (f"Undated files (the model files, an export not renamed with its day) are filed under today's date in "
                f"{F.CLOCK}, PJM's operating-day clock.",
                "Your own files are only read: never modified, moved or deleted. Nothing here contacts PJM.",
                "PJM's terms bar republishing its data and anything derived from it: the files folder is yours alone.")


def run_import(inp: ImportIn, ctx) -> dict:
    root = F.files_root()
    rows = F.import_files([Path(p).expanduser() for p in inp.files], root,
                          hook=lambda dest: testhooks.at("pjm.import.replace"))
    counts = {s: sum(r.status == s for r in rows) for s in F.STATUSES}
    return {"root": str(root), "counts": counts, "rows": [r.as_dict() for r in rows], "notes": list(IMPORT_NOTES)}


def _import_extra(inp: ImportIn) -> dict:
    return {"root": str(F.files_root()), "at": time.time_ns()}  # every request is its own run


IMPORT_SUMMARY = ("File PJM files you downloaded yourself (Data Miner 2 exports `<feed>.csv` or `<feed>_<YYYYMMDD>.csv`, "
                  "and the pjm.com model files) into the PJM files folder the other PJM ops read, by product and day; "
                  "one row per file: filed, kept, versioned or skipped with the reason. It never contacts PJM. "
                  f"{STATIC_FIX[0].upper()}{STATIC_FIX[1:]}.")

register(Op("pjm.import", IMPORT_SUMMARY, ImportIn, run_import, output=ImportOut, group=GROUP, side_effects=True,
            per_request=True, hash_extra=_import_extra,
            examples=["chatlmp pjm import --files pjm-downloads",
                      "chatlmp pjm import --files da_hrl_lmps_20260804.csv --files lmp-hub-definitions.xlsx"],
            next=["chatlmp markets decompose --market pjm --day <day>", "chatlmp pjm reserves --day <day>",
                  "chatlmp pjm contingency-graph --limit 20"]))
