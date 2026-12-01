"""NYISO's own ops, what the generic `markets.*` ops cannot answer: the proxy buses and CTS, and filing the files you
saved.

| Op | Reads | Answers |
|---|---|---|
| `nyiso.proxy` | filed generator-bus and zonal LBMP files, interface flows, the dated tables | each proxy bus's price by component over days, the external-zone copies, scheduled-interface flow against limit |
| `nyiso.cts` | the dated tables, filed real-time generator LBMP | the CTS counterparties, bid rules and enabled buses; with `--bid` and `--external-price`, how often the scheduling rule would have passed |
| `nyiso.import` | files and folders you name | each file's product, day and what became of it (`files.import_files`): filed, kept, versioned or skipped |

`nyiso.proxy` and `nyiso.cts` are jobs (`long`), so a repeat of the same request over the same files returns its stored result, a cancel
returns `partial` with the days finished, and a killed runner resumes. Neither writes beyond its result
(`side_effects=False`); the only writes are the job's own files in the agent store, already covered by the core's
`store.replace.*` and `jobs.*` test-hook points. `testhooks.at("nyiso.<op>.day")` marks each day finished, so a test
can stop a job at a known day. `hash_extra` stamps every archive file read, the parameter tables and the archive's
synthetic mark, so a stored result cannot outlive the mark. Both register `MarketOp`, so a result leads with what must be
read first (`READ_FIRST`, `chatlmp_markets.commands.common`).

No filed file is `unavailable` (exit 4) with the reason and what to do: download the files yourself and import them.
`nyiso.import` writes (`side_effects=True`): it copies your files under `files.files_root()` and never changes them.
`--start` names calendar days: one with no file, a file that cannot be read, or a price file that is not the whole day
(intervals missing, or RTC advisory rows because it was filed during the day: `_short`) goes under `days_without_data`
and adds nothing to the result (a day counts whole or not at all); if none of the days asked for has a file the op is
`not_found`. What the adapters noticed in the files read is in `issues`.
Parameter rows that start after a back-cast day are read on their first day (`_read_on`), as the market definition does
(KEYS.md, Gaps).
"""
from __future__ import annotations

import datetime as dt
from collections.abc import Iterable
from pathlib import Path
from typing import Any, Literal

from chatlmp.agent import testhooks
from chatlmp.agent.errors import AgentError
from chatlmp.agent.ops import Input, Op, Output, register
from chatlmp_markets.commands import common as K
from chatlmp_markets.commands.common import num
from pydantic import Field, field_validator

from .. import files as user_files
from .. import tables
from ..data._base import AdapterError
from ..data import flows, lbmp
from ..rules import components as comps
from ..rules import proxy_external as px
from . import facts

GROUP = "nyiso"
MARKET = "nyiso"
AREAS = tuple(px.EXTERNAL)
CTS_AREAS = tuple(a for a, v in px.EXTERNAL.items() if v[3])
GEN = {"da": "dam-lbmp-gen", "rt": "rt-lbmp-gen"}
ZONE = {"da": "dam-lbmp-zone", "rt": "rt-lbmp-zone"}
FLOWS = "interface-flows"
SCHEDULED = "SCH - "  # scheduled external interfaces in P-32
ARCHIVE_FIX = ("download NYISO's public files yourself (mis.nyiso.com/public), under its terms, then file them, e.g. "
               "`chatlmp nyiso import --files ~/Downloads/nyiso`; or point $CHATLMP_NYISO_ARCHIVE at a folder of files "
               "already filed")

START_HELP = "the first operating day, YYYY-MM-DD (default: the last --days recorded days)"
DAYS_HELP = "how many operating days"
PROCESS_HELP = "da: day-ahead (hourly); rt: RTD real time (irregular intervals, weighted by seconds)"


# ---- what the ops share ------------------------------------------------------------------------------------------
def _data():
    m = K.market(MARKET)
    return m, K.data(m)


def _read_on(table, key: str, day: dt.date) -> dt.date:
    """The day to read `key` on: `day`, or the key's first day when `day` is earlier. Rows start on the day their source
    was read (KEYS.md, Gaps), and a back-cast day often predates them."""
    return max(day, min(p.effective_from for p in table.history(key)))


def _structural(table, key: str, day: dt.date) -> Any:
    return table.value(key, _read_on(table, key, day))


def _proxy_rows(table) -> list[dict]:
    """Every proxy generator bus: key, posted name, kind and external area (its PTID comes from the files read). A row
    of kind `internal_bus` is a bus inside New York and is left out (`proxy_external.is_internal`)."""
    day = tables.latest_day(table)
    keys = [k for k in px.table_keys(table) if not px.is_internal(table, k, day)]
    return [{"key": k, "name": table.value(f"interchange.proxy.{k}.name", day),
             "kind": table.value(f"interchange.proxy.{k}.kind", day), "area": px.area_of(k)} for k in keys]


def _external_zones(table) -> list[dict]:
    """The four external zones: name, area and the posted name of the proxy bus each copies."""
    day = tables.latest_day(table)
    out = []
    for area, (_ic, _pre, zone, _cts) in px.EXTERNAL.items():
        key = _structural(table, f"aggregates.external_zone.{zone}.proxy_bus", day)
        out.append({"zone": table.value(f"aggregates.external_zone.{zone}.name", day), "area": area,
                    "proxy_bus": table.value(f"interchange.proxy.{key}.name", day)})
    return out


def _refuse(m, op_name: str, product: str, what: str) -> AgentError:
    return AgentError("unavailable", f"{op_name}: market {m.id!r} has no {what}: no `{product}` file is filed under "
                      f"{user_files.files_root()} (this package fetches nothing)", ARCHIVE_FIX,
                      {"market": m.id, "needs": product})


def _days(m, d, product: str, what: str, op_name: str, start: dt.date | None, n: int) -> list[dt.date]:
    """The days to read: the last `n` recorded, or the `n` calendar days from `start`, which may include days with no
    file (each is reported, never skipped silently). Refused with the reason when nothing asked for is recorded."""
    every = d.files.days(product)
    if not every:
        raise _refuse(m, op_name, product, what)
    if start is None:
        return every[-n:]
    asked = [start + dt.timedelta(days=i) for i in range(n)]
    if not set(asked) & set(every):
        raise AgentError("not_found", f"{op_name}: market {m.id!r} has no `{product}` file from {asked[0]} to {asked[-1]}",
                         f"its files run from {every[0]} to {every[-1]} ({len(every)} days); omit --start for the last",
                         {"market": m.id, "first": every[0].isoformat(), "last": every[-1].isoformat()})
    return asked


def _prov(m, d, read: dict, inferred: list[str]) -> dict:
    """The op's provenance beyond the core's, as on `markets.*`: the recorded files named in `read["products"]` are what an
    invented archive marks (the dated tables are real documents beside it), and `basis` is "published" only when nothing
    is inferred or marked. `terms` names the terms of those files (`NyisoData.terms`); a result that read only the
    tables names none."""
    state = K.synthetic_state(m, *read["products"])
    terms = K.terms_codes(d, what=read["products"] or ("params",))
    return K.plain({"market": {"id": m.id, "plugin": "nyiso", "title": m.title}, "read": read,
                    "terms": sorted(terms), "inferred": inferred, **K.synthetic_fields(state),
                    "basis": K.basis_of(inferred, state[0])})


def _stamps(m, d, products: Iterable[str], days: Iterable[dt.date]) -> dict:
    """What a run read: the market definition, the parameter tables and every recorded file behind `products`."""
    days, products = list(days), list(products)
    return {"market": K.market_stamp(m), "params": K.file_stamp(d.params_dir()),
            "terms": K.terms_codes(d, what=products or ("params",)),  # as `_prov` names them: a new code, a new run
            "synthetic": K.synthetic_state(m, *products), "days": [x.isoformat() for x in days],
            "files": {p: {x.isoformat(): d.files.stamp(p, x) for x in days} for p in products}}


GAPS = ("missing", "gap")  # the adapters' issue kinds for intervals a file lacks


def _short(table, product: str) -> str | None:
    """Why one day's price file cannot count as the whole day, or None: intervals are missing (a cut or interrupted
    download), or rows are RTC advisory prices (the file was filed during its day: `backcast.archive`)."""
    gaps = [i for i in table.issues if i.kind in GAPS]
    if gaps:
        return (f"its {product} file is not the whole day: intervals are missing at {len(gaps)} location(s) (first: "
                f"{gaps[0].detail})")
    adv = [r.interval_end for r in table.records if r.advisory]
    if adv:
        return (f"its {product} file was filed during the day: its {len(adv)} rows from {min(adv).isoformat()} on are "
                "RTC advisory prices, not RTD's")
    return None


def _found(day: dt.date, *tables) -> list[str]:
    """What the adapters noticed in a day's tables, one line each."""
    return [f"{day} {t.product}: {i.kind}: {i.detail}" for t in tables if t is not None for i in t.issues]


class Accum:
    """Seconds-weighted statistics of a series (real-time intervals are irregular, so a row is not a unit)."""

    __slots__ = ("seconds", "total", "low", "high", "intervals")

    def __init__(self):
        self.seconds, self.total, self.low, self.high, self.intervals = 0, 0.0, None, None, 0

    def add(self, value: float, seconds: int) -> None:
        self.seconds += seconds
        self.total += value * seconds
        self.intervals += 1
        self.low = value if self.low is None else min(self.low, value)
        self.high = value if self.high is None else max(self.high, value)

    @property
    def mean(self) -> float | None:
        return self.total / self.seconds if self.seconds else None


# ---- nyiso.proxy ---------------------------------------------------------------------------------------------------
class ProxyIn(Input):
    start: dt.date | None = Field(None, description=START_HELP)
    days: int = Field(1, ge=1, le=366, description=DAYS_HELP)
    process: Literal["da", "rt"] = Field("da", description=PROCESS_HELP)
    area: Literal["PJM", "ISONE", "IESO", "HQ"] | None = Field(None, description="only this external area's proxy buses. "
                                                                  "Areas, not zones: external zone NPX is ISONE, O H is "
                                                                  "IESO, H Q is HQ")
    proxy: str | None = Field(None, max_length=64, description="only proxy buses whose key or posted name contains this")
    noncompetitive: list[str] | None = Field(None, max_length=32, description="refused, with the reason: MST 17.1.6 "
                                             "prices a non-competitive proxy bus on RTC's constraint state and RTC's "
                                             "own proxy price, which NYISO does not publish")
    limit: int = Field(50, ge=1, le=1000, description="proxy buses shown, largest |mean congestion| first")
    wait_s: float | None = Field(None, ge=0, description="MCP and --wait: return the job handle after this long")


class ProxyOut(K.Out):
    market: str
    process: str
    days: list[str] = Field(description="the operating days read")
    days_without_data: list[dict] = Field(description="days asked for but not read, each with the reason")
    proxies: list[dict] = Field(description="per proxy bus: key, name, PTID (as the files read post it), kind, area, "
                                            "intervals and seconds; "
                                            "lbmp min/mean/max, energy, loss, posted congestion and tariff congestion "
                                            "(= -posted), all seconds-weighted $/MWh; whether its counterparty runs "
                                            "CTS")
    external_zones: list[dict] = Field(description="each external zone against the proxy bus it copies: intervals "
                                                   "compared, the largest difference, ok within the posted rounding")
    interfaces: list[dict] = Field(description="scheduled external interfaces (P-32 `SCH - ...`): MW flow min/mean/max, "
                                               "limits and intervals at a limit, over the days read")
    inferred: list[str] = Field(description="what this answer assumed rather than read")
    notes: list[str]
    conventions: dict[str, str] = Field(description="what an agent must know about NYISO prices and data")
    total: int = Field(description="proxy buses with prices, before --limit (a stored result keeps them all)")
    issues: list[str] = Field(default_factory=list, description="what the adapters noticed in the files read, per day")
    partial: bool | None = Field(None, description="cancelled: the days finished so far")


def _proxy_products(inp: ProxyIn) -> list[str]:
    return [GEN[inp.process], ZONE[inp.process], FLOWS]


def _proxy_extra(inp: ProxyIn) -> dict:
    m, d = _data()
    try:
        days = _days(m, d, GEN[inp.process], "generator-bus LBMP", "nyiso.proxy", inp.start, inp.days)
    except AgentError:
        return _stamps(m, d, _proxy_products(inp), [])  # the op itself refuses with the reason
    return _stamps(m, d, _proxy_products(inp), days)


NONCOMPETITIVE_REFUSAL = (
    "nyiso.proxy: --noncompetitive cannot be priced: MST 17.1.6.3 prices a non-competitive proxy bus at the RTD LBMP "
    "when RTC and RTD are unconstrained there, and otherwise by RTC's constraint direction and the sign of RTC's own "
    "proxy LBMP (adding RTC's External Interface Congestion, or taking the minimum of the RTD LBMP and zero on an "
    "import-constrained interval); NYISO does not publish RTC's constraint state or its proxy prices")


def _noncompetitive(inp: ProxyIn, every: list[dict], rows: list[dict]) -> None:
    """Checks the named buses, then refuses: the rule needs RTC's state (`NONCOMPETITIVE_REFUSAL`)."""
    want = list(inp.noncompetitive or [])
    if not want:
        return
    if inp.process != "rt":
        raise AgentError("invalid_input", "nyiso.proxy: --noncompetitive applies to real-time proxy prices only "
                         "(MST 17.1.6)", "add --process rt, or drop --noncompetitive")
    known = {r["key"] for r in every}
    bad = [k for k in want if k not in known]
    if bad:
        raise AgentError("invalid_input", f"nyiso.proxy: not proxy bus keys: {', '.join(bad)}",
                         f"keys: {', '.join(sorted(known))}")
    shown = {r["key"] for r in rows}
    outside = [k for k in want if k not in shown]
    if outside:
        raise AgentError("invalid_input", f"nyiso.proxy: --noncompetitive names buses outside --area/--proxy: "
                         f"{', '.join(outside)}", f"shown: {', '.join(sorted(shown))}")
    raise AgentError("unavailable", NONCOMPETITIVE_REFUSAL,
                     "drop --noncompetitive: every row shows the posted real-time LBMP and its components; with RTC's "
                     "state from elsewhere, chatlmp_nyiso.rules.proxy_external.rt_proxy_price applies the tables",
                     {"needs": "RTC constraint state and RTC proxy LBMP per interval", "rule": "MST 17.1.6.3"})


def _one_proxy_day(acc: dict, names: dict[str, str], table, ref: dict) -> None:
    """Add one day's generator-file rows to the accumulators (`acc`: bus key -> series)."""
    for r in table.records:
        if r.advisory or r.name not in names:
            continue
        energy = ref.get(r.interval_end)
        if energy is None:
            continue
        key = names[r.name]
        a = acc[key]
        a.setdefault("ptid", r.ptid)  # as the file read posts it
        for name, value in (("lbmp", r.lbmp), ("energy", energy), ("loss", r.losses), ("posted_congestion", r.congestion)):
            a[name].add(value, r.seconds)


def _flow_rows(acc: dict, table) -> None:
    for r in flows.latest(table.records):
        if not r.interface.startswith(SCHEDULED):
            continue
        e = acc.setdefault(r.interface, {"interface": r.interface, "ptid": r.ptid, "flow": Accum(), "pos": [], "neg": [],
                                         "at_limit": 0, "intervals": 0})
        e["flow"].add(r.flow_mw, r.seconds)
        e["intervals"] += 1
        pos, neg = r.positive_limit_mw, r.negative_limit_mw
        if r.limited(1):
            e["pos"].append(pos)
        if r.limited(-1):
            e["neg"].append(neg)
        if (r.limited(1) and r.flow_mw >= pos - 0.5) or (r.limited(-1) and r.flow_mw <= neg + 0.5):
            e["at_limit"] += 1


def _zone_check(checks: dict, zones: list[dict], zone_table, gen_table, tol: float) -> None:
    """Each external zone's posted LBMP against its proxy bus's, per interval (MST 17.1.5), matched by posted name."""
    by_name = {}
    for r in gen_table.records:
        if not r.advisory:
            by_name[(r.name, r.interval_end)] = r.lbmp
    names = {z["zone"]: z for z in zones}
    for r in zone_table.records:
        z = names.get(r.name)
        if z is None or r.advisory:
            continue
        other = by_name.get((z["proxy_bus"], r.interval_end))
        if other is None:
            continue
        e = checks.setdefault(z["zone"], {"zone": z["zone"], "area": z["area"], "proxy_bus": z["proxy_bus"],
                                          "intervals": 0, "max_abs": 0.0})
        e["intervals"] += 1
        e["max_abs"] = max(e["max_abs"], abs(r.lbmp - other))
    for e in checks.values():
        e["ok"] = e["max_abs"] <= tol + 1e-9


def _stats(s: Accum, digits: int = 3) -> dict:
    return {"min": num(s.low, digits), "mean": num(s.mean, digits), "max": num(s.high, digits)}


def run_proxy(inp: ProxyIn, ctx) -> dict:
    m, d = _data()
    table = tables.table()
    every = _proxy_rows(table)
    rows = every
    if inp.area:
        rows = [r for r in rows if r["area"] == inp.area]
    if inp.proxy:
        q = inp.proxy.lower()
        rows = [r for r in rows if q in r["key"].lower() or q in str(r["name"]).lower()]
    if not rows:
        raise AgentError("not_found", f"nyiso.proxy: no proxy bus matches area={inp.area!r} proxy={inp.proxy!r}",
                         f"areas: {', '.join(AREAS)}; `chatlmp nyiso proxy` lists every proxy bus")
    _noncompetitive(inp, every, rows)
    days = _days(m, d, GEN[inp.process], "generator-bus LBMP", "nyiso.proxy", inp.start, inp.days)
    names = {r["name"]: r["key"] for r in rows}
    acc = {r["key"]: {k: Accum() for k in ("lbmp", "energy", "loss", "posted_congestion")} for r in rows}
    flows: dict = {}
    checks: dict = {}
    zones = _external_zones(table)
    tol = comps.IDENTITY_TOLERANCE[inp.process]  # this package's choice, unverified (rules.components)
    read, without, notes, issues = [], [], [], []
    cancelled = False
    for i, day in enumerate(days):
        if ctx.cancelled():
            cancelled = True
            break
        try:  # every file of the day first: a day counts whole or not at all
            t = d.files.table(GEN[inp.process], day)
            zt = d.files.table(ZONE[inp.process], day) if t is not None else None
            ft = d.files.table(FLOWS, day) if t is not None else None
            ref = lbmp.reference(t) if t is not None else None
        except AdapterError as e:
            without.append({"day": day.isoformat(), "reason": f"cannot read its files: {e}"})
        else:
            issues += _found(day, t, zt, ft)
            short = _short(t, GEN[inp.process]) if t is not None else None
            if t is None:
                without.append({"day": day.isoformat(), "reason": f"no {GEN[inp.process]} file is recorded for this day"})
            elif short:
                without.append({"day": day.isoformat(), "reason": short})
            else:
                _one_proxy_day(acc, names, t, ref)
                if zt is not None:
                    _zone_check(checks, zones, zt, t, tol)
                if ft is not None:
                    _flow_rows(flows, ft)
                read.append(day)
        if ctx.progress:
            ctx.progress(i + 1, len(days))
        testhooks.at("nyiso.proxy.day")
    out_rows = []
    for r in rows:
        a = acc[r["key"]]
        if a["lbmp"].intervals == 0:
            continue
        row = {"key": r["key"], "name": r["name"], "ptid": a.get("ptid"), "kind": r["kind"], "area": r["area"],
               "intervals": a["lbmp"].intervals, "seconds": a["lbmp"].seconds, "lbmp": _stats(a["lbmp"]),
               "energy": num(a["energy"].mean), "loss": num(a["loss"].mean),
               "posted_congestion": num(a["posted_congestion"].mean),
               "congestion": num(-a["posted_congestion"].mean), "cts_counterparty": r["area"] in CTS_AREAS}
        out_rows.append(row)
    out_rows.sort(key=lambda x: -abs(x["posted_congestion"] or 0.0))
    if not out_rows and read:
        notes.append("no proxy bus row in these files: is the generator file complete?")
    ifaces = []
    for e in sorted(flows.values(), key=lambda x: x["interface"]):
        ifaces.append({"interface": e["interface"], "ptid": e["ptid"], "intervals": e["intervals"], "flow": _stats(e["flow"], 1),
                       "positive_limit": num(min(e["pos"]), 1) if e["pos"] else None,
                       "negative_limit": num(max(e["neg"]), 1) if e["neg"] else None, "at_limit": e["at_limit"]})
    if not checks and read:
        notes.append("no external-zone check: the zonal LBMP file is not recorded for these days")
    if not ifaces and read:
        notes.append("no scheduled-interface rows: P-32 (interface-flows) is not recorded for these days")
    out = {"market": m.id, "process": inp.process, "days": [x.isoformat() for x in read], "days_without_data": without,
           "proxies": out_rows, "external_zones": sorted(checks.values(), key=lambda e: e["zone"]),
           "interfaces": ifaces, "total": len(out_rows), "notes": notes, "issues": list(dict.fromkeys(issues))[:50],
           "conventions": facts.conventions(),
           "inferred": ["interface flow sign: positive is taken as into New York (confirm on a real P-32 file)",
                        "cts_counterparty names the external area, not a confirmed CTS-enabled bus (MST 4.4.4 not read)"]}
    if cancelled:
        out["partial"] = True
    out = K.plain(out)
    out["_prov"] = _prov(m, d, {"process": inp.process, "days": out["days"], "products": _proxy_products(inp)}, out["inferred"])
    out["credit"] = user_files.TERMS_NOTE  # the terms of the files it read, in words, beside the code in provenance
    return out


def _show_proxy(out: dict, inp: ProxyIn, _dir) -> dict:
    """--limit changes what is shown, not what was computed: a job stores every bus and a later call picks its cut."""
    return {**out, "proxies": out["proxies"][: inp.limit]}


FACTS_BLOCK = facts.block()

register(K.MarketOp("nyiso.proxy",
                    "NYISO proxy buses: each external proxy generator bus's price by component, the external zones that "
                    "copy them, and scheduled-interface flow against limit. In the result, each `proxies` row carries "
                    "`posted_congestion` (as posted) and `congestion` (tariff sign); each `external_zones` row carries "
                    "`intervals` (compared), `max_abs` (largest |zone - proxy bus|, $/MWh) and `ok` (within the posted "
                    "rounding), always for all four zones whatever --area says\n" + FACTS_BLOCK,
                    ProxyIn, run_proxy, output=ProxyOut, group=GROUP, long=True, job_prefix="nyp", side_effects=False,
                    hash_extra=_proxy_extra, reshow=_show_proxy,
                    examples=["chatlmp nyiso proxy", "chatlmp nyiso proxy --process rt --start 2026-07-14 --days 2 --limit 5",
                              "chatlmp nyiso proxy --area PJM --process rt"],
                    next=["chatlmp nyiso cts --bid 5 --external-price 30 --start <day>",
                          "chatlmp markets decompose --market nyiso --location PROXY",
                          "chatlmp markets params --market nyiso --prefix data_hosts", "chatlmp jobs results <job>"]))


# ---- nyiso.cts -----------------------------------------------------------------------------------------------------
class CtsIn(Input):
    start: dt.date | None = Field(None, description=START_HELP)
    days: int = Field(1, ge=1, le=366, description=DAYS_HELP)
    area: Literal["PJM", "ISONE"] | None = Field(None, description="only this CTS counterparty (default: both)")
    direction: Literal["import", "export"] = Field("import", description="import: NYCA is the sink; export: the source")
    bid: float | None = Field(None, allow_inf_nan=False, description="the interface bid, $/MWh; needs --external-price")
    external_price: float | None = Field(None, allow_inf_nan=False, description="your forecast of the other market's "
                                         "price at the interface, $/MWh (NYISO publishes none: P-42 is gone)")
    wait_s: float | None = Field(None, ge=0, description="MCP and --wait: return the job handle after this long")


class CtsOut(K.Out):
    market: str
    rule: dict = Field(description="the scheduling rule, the bid lead time and the bid limits, with their citations")
    counterparties: list[dict] = Field(description="per CTS counterparty: area, enabled on the last day read, since "
                                                   "when, its candidate CTS proxy bus and what the test found")
    days: list[str] = Field(description="the operating days read (none unless a test was asked for)")
    days_without_data: list[dict] = Field(description="days asked for but not read, each with the reason")
    test: dict | None = Field(description="the assumptions of the rule test, or None when no --bid was given")
    inferred: list[str] = Field(description="what this answer assumed rather than read")
    notes: list[str]
    conventions: dict[str, str] = Field(description="what an agent must know about NYISO prices and data")
    issues: list[str] = Field(default_factory=list, description="what the adapters noticed in the files read, per day")
    partial: bool | None = Field(None, description="cancelled: the days finished so far")


def _cts_extra(inp: CtsIn) -> dict:
    m, d = _data()
    if inp.bid is None:
        return _stamps(m, d, [], [])
    try:
        days = _days(m, d, GEN["rt"], "real-time generator-bus LBMP", "nyiso.cts", inp.start, inp.days)
    except AgentError:
        return _stamps(m, d, [GEN["rt"]], [])
    return _stamps(m, d, [GEN["rt"]], days)


def _rule(table, day: dt.date) -> dict:
    def row(key: str) -> dict:
        p = table.at(key, _read_on(table, key, day))
        return {"value": K.plain(p.value), "unit": p.unit, "effective_from": p.effective_from.isoformat(),
                "cite": f"{p.cite.doc}, {p.cite.section}", "confidence": p.confidence}

    return {"schedule_rule": row("interchange.cts.schedule_rule"), "bid_lead_min": row("interchange.cts.bid_lead_min"),
            "bid_min_usd_mwh": row("caps.cts_interface_bid.min_usd_mwh"),
            "bid_max_usd_mwh": row("caps.cts_interface_bid.max_usd_mwh")}


def _bus_for(rows: list[dict], area: str) -> dict | None:
    """The counterparty's AC interface: the bus CTS runs on (M-12 §6.1.1; the MST 4.4.4 table is an open item)."""
    return next((r for r in rows if r["area"] == area and r["kind"] == "ac_interface"), None)


def run_cts(inp: CtsIn, ctx) -> dict:
    m, d = _data()
    table = tables.table()
    if (inp.bid is None) != (inp.external_price is None):
        raise AgentError("invalid_input", "nyiso.cts: --bid and --external-price go together",
                         "give both to test the scheduling rule, or neither for the status")
    areas = [inp.area] if inp.area else list(CTS_AREAS)
    rows = _proxy_rows(table)
    today = tables.latest_day(table)
    if inp.bid is not None:
        low = float(table.value("caps.cts_interface_bid.min_usd_mwh", today))
        high = float(table.value("caps.cts_interface_bid.max_usd_mwh", today))
        if not low <= inp.bid <= high:
            raise AgentError("invalid_input", f"nyiso.cts: --bid {inp.bid:g} is outside the CTS bid limits "
                             f"[{low:g}, {high:g}] $/MWh", "give a bid inside them (markets.params --market nyiso "
                             "--prefix caps.cts)")
        days = _days(m, d, GEN["rt"], "real-time generator-bus LBMP", "nyiso.cts", inp.start, inp.days)
    else:
        days = []
    tests = {a: {"intervals": 0, "seconds": 0, "scheduled_intervals": 0, "scheduled_seconds": 0, "spread": Accum()}
             for a in areas}
    buses = {a: _bus_for(rows, a) for a in areas}
    read, without, issues = [], [], []
    cancelled = False
    for i, day in enumerate(days):
        if ctx.cancelled():
            cancelled = True
            break
        try:
            t = d.files.table(GEN["rt"], day)
            issues += _found(day, t)
            short = _short(t, GEN["rt"]) if t is not None else None
            if t is None or short:
                without.append({"day": day.isoformat(),
                                "reason": short or f"no {GEN['rt']} file is recorded for this day"})
                if ctx.progress:
                    ctx.progress(i + 1, len(days))
                testhooks.at("nyiso.cts.day")
                continue
            for a in areas:
                b = buses[a]
                if b is None:
                    continue
                for r in t.records:
                    if r.advisory or r.name != b["name"]:
                        continue
                    sink, source = (r.lbmp, inp.external_price) if inp.direction == "import" else (inp.external_price, r.lbmp)
                    spread = sink - source
                    e = tests[a]
                    e["intervals"] += 1
                    e["seconds"] += r.seconds
                    e["spread"].add(spread, r.seconds)
                    if px.cts_scheduled(sink, source, inp.bid):
                        e["scheduled_intervals"] += 1
                        e["scheduled_seconds"] += r.seconds
            read.append(day)
        except AdapterError as e:
            without.append({"day": day.isoformat(), "reason": f"cannot read its files: {e}"})
        if ctx.progress:
            ctx.progress(i + 1, len(days))
        testhooks.at("nyiso.cts.day")
    last = read[-1] if read else today
    rows_out = []
    for a in areas:
        key = px.EXTERNAL[a][3]
        first = min(p.effective_from for p in table.history(key))
        b = buses[a]
        row = {"area": a, "enabled": px.cts_enabled(table, a, last), "since": first.isoformat(),
               "cts_bus": None if b is None else {"key": b["key"], "name": b["name"]}}
        if inp.bid is not None:
            e = tests[a]
            row["test"] = {"intervals": e["intervals"], "seconds": e["seconds"],
                           "scheduled_intervals": e["scheduled_intervals"], "scheduled_seconds": e["scheduled_seconds"],
                           "scheduled_share": num(e["scheduled_seconds"] / e["seconds"], 4) if e["seconds"] else None,
                           "spread": _stats(e["spread"])}
        rows_out.append(row)
    notes = ["Published CTS forecast prices are unavailable: the 'RTC vs External RTO CTS Prices' page (P-42) was not "
             "reachable when checked, and CTS bids appear only in the masked transaction bids about four months later."]
    if inp.bid is None and (inp.start is not None or inp.days != 1):
        notes.append("--start and --days apply only to a rule test (--bid and --external-price); this is the status")
    test = None
    inferred = ["the CTS proxy bus of each counterparty is its AC interface (M-12 §6.1.1); the MST 4.4.4 table that "
                "names the CTS-enabled buses is an open item"]
    if inp.bid is not None:
        test = {"direction": inp.direction, "bid": inp.bid, "external_price": inp.external_price,
                "rule": "sink price - source price >= bid"}
        inferred += ["NYCA's forecast at the proxy bus is not public for past intervals: the posted RTD LBMP stands in "
                     "for it", "--external-price is your assumption, held flat over every interval"]
    out = {"market": m.id, "rule": _rule(table, last), "counterparties": rows_out, "days": [x.isoformat() for x in read],
           "days_without_data": without, "test": test, "inferred": inferred, "notes": notes,
           "conventions": facts.conventions(), "issues": list(dict.fromkeys(issues))[:50]}
    if cancelled:
        out["partial"] = True
    out = K.plain(out)
    out["_prov"] = _prov(m, d, {"days": out["days"], "products": [GEN["rt"]] if inp.bid is not None else []},
                       out["inferred"])
    if inp.bid is not None:  # it read your files: their terms, in words, beside the code in provenance
        out["credit"] = user_files.TERMS_NOTE
    return out


register(K.MarketOp("nyiso.cts",
                    "NYISO Coordinated Transaction Scheduling: which counterparties run it, the bid rules, and how often "
                    "the scheduling rule would have passed at a bid and an external price you give. The rule is sink price "
                    "- source price >= bid: on an import NYISO's posted real-time LBMP at the proxy bus is the sink and "
                    "--external-price the source, on an export the reverse. In the result, `counterparties[].test` carries "
                    "`scheduled_share` (by seconds) and `spread` (sink - source)\n" + FACTS_BLOCK,
                    CtsIn, run_cts, output=CtsOut, group=GROUP, long=True, job_prefix="nyc", side_effects=False,
                    hash_extra=_cts_extra,
                    examples=["chatlmp nyiso cts", "chatlmp nyiso cts --area PJM --bid 5 --external-price 38.5 --start "
                              "2026-07-14 --days 2", "chatlmp nyiso cts --direction export --bid 0 --external-price 30"],
                    next=["chatlmp nyiso proxy --process rt --area PJM --start <day>",
                          "chatlmp markets params --market nyiso --prefix interchange.cts", "chatlmp jobs results <job>"]))


# ---- nyiso.import --------------------------------------------------------------------------------------------------
class ImportIn(Input):
    files: list[str] = Field(default_factory=list, validate_default=True, max_length=10000,
                             description="NYISO files you downloaded, or folders of them (walked, hidden files left out): "
                                         "repeat --files for each path")
    root: str | None = Field(None, max_length=4096, description="the folder to file them under (default: "
                                                                "$CHATLMP_NYISO_ARCHIVE, else <data>/nyiso/files)")

    @field_validator("files")
    @classmethod
    def _named(cls, v: list[str]) -> list[str]:
        if not v:
            raise ValueError("name at least one file or folder: --files <path>")
        return v


class ImportOut(Output):
    root: str = Field(description="where the files are kept")
    rows: list[dict] = Field(description="one per file: file (as found), product, day (YYYY-MM-DD), status (filed, kept, "
                                         "versioned or skipped), path (where it is kept; null when skipped), reason")
    counts: dict[str, int] = Field(description="files by status")
    notes: list[str]


def _import_root(inp: ImportIn) -> Path:
    return Path(inp.root).expanduser() if inp.root else user_files.files_root()


def _import_extra(inp: ImportIn) -> dict:
    """What an import depends on beyond its flags: the folder it files into, each path given as it is now, and the
    clock (every request is its own run: it reads the user's files and copies them)."""
    def stat(p: str):
        try:
            st = Path(p).expanduser().stat()
        except (OSError, ValueError):
            return None
        return [st.st_size, st.st_mtime_ns]

    return {"root": str(_import_root(inp)), "files": {f: stat(f) for f in inp.files},
            "at": dt.datetime.now(dt.timezone.utc).isoformat()}


def run_import(inp: ImportIn, ctx) -> dict:
    root = _import_root(inp)

    def there(f: str) -> bool:
        try:
            return Path(f).expanduser().exists()
        except (OSError, ValueError):  # a name the file system refuses
            return False

    missing = [f for f in inp.files if not there(f)]
    if missing and len(missing) == len(inp.files):
        raise AgentError("not_found", f"nyiso.import: no such file or folder: {', '.join(missing[:5])}",
                         "check the path (a relative one starts in the working directory)", {"missing": missing[:20]})
    rows = [r.to_dict() for r in user_files.import_files(inp.files, root)]
    counts = {s: sum(r["status"] == s for r in rows) for s in user_files.STATUSES}
    return {"root": str(root), "rows": rows, "counts": counts,
            "notes": ["Your files are only read: never changed, moved or deleted; this op contacts no host.",
                      "A snapshot (a name list) is filed under the day it is imported, Eastern prevailing time.",
                      "A real-time daily file saved before its operating day ended is skipped: it holds only part of "
                      "the day."]}


register(Op("nyiso.import",
            "File NYISO public files you downloaded yourself (under NYISO's terms) where every NYISO op reads them: each "
            "file's product and delivery day come from its name, and it is copied to <root>/<product>/<YYYY-MM-DD>/. "
            "Status per file: filed, kept (the same bytes already there), versioned (new bytes under a name already "
            "filed, kept beside it as <stem>__<sha12>.<ext>; the newest is read) or skipped (with the reason). Your "
            "files are never changed and nothing is fetched. " + user_files.names_help(),
            ImportIn, run_import, output=ImportOut, group=GROUP, side_effects=True, per_request=True,
            hash_extra=_import_extra,
            examples=["chatlmp nyiso import --files ~/Downloads/nyiso  # a folder of saved NYISO files",
                      "chatlmp nyiso import --files 20261105damlbmp_gen.csv --files 20261105damlbmp_zone.csv",
                      "chatlmp nyiso import --files 20261101realtime_zone_csv.zip  # a month's zip fills its days"],
            next=["chatlmp nyiso proxy", "chatlmp markets decompose --market nyiso",
                  "python -m chatlmp_nyiso.backcast.run E0"]))
