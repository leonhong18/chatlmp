"""`miso.rdt`: the Regional Directional Transfer as MISO published it, on an operating day or a run of them.

The RDT is MISO's North/Central-South Sub-Regional Power Balance Constraint (`rules/rdt.py`). It is an aggregate
injection row, not a link: its dual reaches every node's MCC through the injection coefficients. The op reads what MISO
publishes for it, and says what that dual did:

- each binding interval's shadow price (posted, and the canonical mu >= 0), its direction, and whether a penalty set it
  (a Schedule 28B step, or a step of the row's own posted curve) rather than redispatch;
- real time: the published intraregional scheduled flow, where the file has that interval;
- day ahead: MEC and the energy price on each side of the RDT (`rdt.regional_prices`), and what the dual added to
  each side's MCC. This needs the reference's weight on North/Central, which MISO does not publish: it is read from
  published regional load (`sr_la_rg`, then a masked-supply package's aggregates) or `--north-central-weight`, and is
  marked in `provenance.inferred`. Real time has no such prices here: the RT files are ex-post (ELMP) prices.

A job (`--detach`, `jobs status`, `jobs cancel`). A cancelled one answers `partial` with the days it finished.
"""
from __future__ import annotations

import datetime as dt
from typing import Any, Literal

from pydantic import Field

from chatlmp.agent.errors import AgentError
from chatlmp.agent.ops import Input, Output, register
from chatlmp_markets.commands.common import CREDIT_HELP, SYNTHETIC_HELP, ReadFirstOp, iso, num, plain

from ..backcast import ladder as L
from ..backcast.data import MisoData, rdt_key
from ..data._meta import TERMS_NOTE
from ..data._time import to_he
from ..rules import rdt, schedules
from ..tables import Unresolved
from . import common as C
from .notes import with_notes

PENALTY_TOL = 0.005  # $/MW: as markets.constraints
Run = Literal["da", "rt"]
PRODUCT: dict[Run, str] = {"da": "da_pbc", "rt": "rt_pbc"}


class RdtIn(Input):
    day: dt.date | None = Field(None, description="the last operating day, YYYY-MM-DD, hour-ending EST with no DST "
                                                  "(default: the last day with prices)")
    days: int = Field(1, ge=1, le=366, description="how many price days, ending at --day")
    run: Run = Field("da", description="da (hour-ending, with regional prices) or rt (5-minute, with scheduled flow)")
    north_central_weight: float | None = Field(None, ge=0, le=1, description="the reference's share on North/Central, "
                                               "instead of the published load share; used only for the regional prices")
    limit: int = Field(100, ge=1, le=100000, description="binding rows shown, largest mu first")
    wait_s: float | None = Field(None, ge=0, description="MCP and --wait: return the job handle after this long")


class RdtOut(Output):
    market: str
    synthetic: str | None = Field(None, description=SYNTHETIC_HELP)
    credit: str | None = Field(None, description=CREDIT_HELP)
    currency: str = Field(description="ISO 4217 code the prices, mu and penalty bands are in; nothing is converted")
    run: str
    days: list[str] = Field(description="the days scored, oldest first")
    days_without_data: list[dict] = Field(description="days asked but not read, each with the reason")
    limits: dict = Field(description="on the last day: MW north_to_south and south_to_north, the two published "
                                     "constraint names, how the row is modeled, the citation keys")
    penalty: dict = Field(description="on the last day: the rdt penalty class (Schedule 28B) and its band prices")
    binding: list[dict] = Field(description="per binding interval, largest mu first: interval_end (UTC), hour_ending "
                                            "(EST; da only), direction, posted, mu, penalty_priced; da: mec, "
                                            "north_central and south prices, rdt_in_mcc per side; rt: flow_mw")
    total: int = Field(description="binding rows before --limit")
    summary: dict = Field(description="intervals bound, per direction, penalty-priced, max and mean mu, mean side spread")
    notes: list[str]
    partial: bool | None = Field(None, description="cancelled: the days finished so far")


def _penalty_class(day: dt.date):
    for p in schedules.penalty_classes(day):
        if p.id == rdt.PENALTY_CLASS:
            return p
    raise Unresolved(f"no {rdt.PENALTY_CLASS} penalty class on {day}")


def _limits(day: dt.date) -> tuple[rdt.Limits, Any]:
    """The limits and penalty class in force, refused with the reason where the tables do not reach the day."""
    try:
        return rdt.limits(day), _penalty_class(day)
    except Unresolved as e:
        raise AgentError("unavailable", f"market 'miso': the parameter tables have no RDT value for {day}: {e}",
                         "the tables' rows start at 2024-09-30 for most keys; `chatlmp markets params --market miso "
                         "--prefix rdt.` shows them", {"market": "miso", "day": day.isoformat()}) from None


def _direction(name: str, lim: rdt.Limits) -> str | None:
    key = rdt_key(name)
    return "north_to_south" if key == lim.names[0] else "south_to_north" if key == lim.names[1] else None


def _is_penalty(mu: float, rec, bands) -> bool:
    prices = [p for _, p in rec.curve if p is not None] + [p for _, p in bands]
    return any(abs(abs(mu) - abs(p)) <= PENALTY_TOL for p in prices)


def _weights(d: MisoData, day: dt.date, given: float | None, inferred: list[str], notes: list[str],
             read: set[str]) -> dict | float | None:
    """The North/Central weight per hour, one number given by the caller, or None when nothing says."""
    if given is not None:
        inferred.append(f"north_central_weight {given:g}: given by the caller, not published")
        return given
    shares, source = d.region_shares(day)
    if shares is None:
        if source:
            notes.append(f"{day}: {source}")
        return None
    read.add("sr_la_rg" if source and source.startswith("sr_la_rg") else "masked-supply package")
    inferred.append(f"north_central_weight on {day}: the load share from {source}; MISO does not publish the "
                    "reference's own weights, so this is an inference")
    return shares


def _day_rows(d: MisoData, day: dt.date, inp: RdtIn, inferred: list[str], notes: list[str], read: set[str]) -> list[dict]:
    """One day's binding rows, or a refusal when its power-balance file is not filed. A filed report with no rows means
    the RDT did not bind that day."""
    lim, penalty = _limits(day)
    recs = d.power_balance(day, inp.run)
    if recs is None:
        raise C.no_file(d, PRODUCT[inp.run], day)
    read.add(PRODUCT[inp.run])
    flows = None
    if inp.run == "rt":
        flows = d.scheduled_flows(day)
        if flows is None:
            notes.append(f"{day}: no rt_irsf report is filed, so flow_mw is blank")
        else:
            read.add("rt_irsf")
    mec, shares = {}, None
    if inp.run == "da":
        frame = d.price_frame(day, L.SCORING_SOURCE)
        if frame is not None and len(frame):
            read.add(L.SCORING_SOURCE)
            g = frame.groupby("interval_end")["MEC"]
            mec = {t.to_pydatetime(): float((a + b) / 2) for t, a, b in zip(g.min().index, g.min(), g.max())}
        shares = _weights(d, day, inp.north_central_weight, inferred, notes, read)
    rows = []
    for rec in recs:
        direction = _direction(rec.name, lim)
        if direction is None:
            notes.append(f"{day}: {rec.name!r} is neither published RDT name ({', '.join(lim.names)}); left out")
            continue
        mu = abs(float(rec.shadow_price))  # read as posted -mu; a positive post is noted in run_rdt, never fatal
        row = {"day": day.isoformat(), "interval_end": iso(rec.interval_end), "constraint": rdt_key(rec.name),
               "direction": direction, "posted": num(rec.shadow_price, 4), "mu": num(mu, 4),
               "penalty_priced": _is_penalty(mu, rec, penalty.bands), "override": rec.override}
        if inp.run == "da":
            row["hour_ending"] = to_he(rec.interval_end)[1]
            row.update(_sides(rec.interval_end, mu, direction, mec, shares))
        else:
            f = None if flows is None else flows.get((rec.interval_end, rdt_key(rec.name)))
            row["flow_mw"] = num(f, 3) if f is not None else None
        rows.append(row)
    return rows


def _sides(end: dt.datetime, mu: float, direction: str, mec: dict, shares) -> dict:
    """The MEC, and each side's price and RDT term, for one binding interval; blanks when an input is missing."""
    blank = {"mec": None, "north_central": None, "south": None, "north_central_weight": None, "rdt_in_mcc": None}
    m = mec.get(end)
    w = shares if isinstance(shares, float) else (shares or {}).get(end)
    if m is None:
        return blank
    if w is None:
        return {**blank, "mec": num(m, 4)}
    ns, sn = (mu, 0.0) if direction == "north_to_south" else (0.0, mu)
    sides = rdt.regional_prices(m, ns, sn, w)
    return {"mec": num(m, 4), "north_central": num(sides[rdt.FROM], 4), "south": num(sides[rdt.TO], 4),
            "north_central_weight": num(w, 4),
            "rdt_in_mcc": {"north_central": num(sides[rdt.FROM] - m, 4), "south": num(sides[rdt.TO] - m, 4)}}


def _summary(rows: list[dict]) -> dict:
    mus = [r["mu"] for r in rows if r["mu"] is not None]
    spreads = [abs(r["south"] - r["north_central"]) for r in rows if r.get("south") is not None and
               r.get("north_central") is not None]
    return {"binding_intervals": len(rows),
            "by_direction": {x: sum(1 for r in rows if r["direction"] == x) for x in ("north_to_south", "south_to_north")},
            "penalty_priced": sum(1 for r in rows if r["penalty_priced"]),
            "max_mu": num(max(mus), 4) if mus else None, "mean_mu": num(sum(mus) / len(mus), 4) if mus else None,
            "mean_side_spread": num(sum(spreads) / len(spreads), 4) if spreads else None}


def _shown(out: dict, inp: Any, _d: Any = None) -> dict:
    """The stored rows cut to this call's --limit (the limit is presentation: never in the run hash)."""
    return {**out, "binding": out["binding"][: inp.limit]} if "binding" in out else out


def run_rdt(inp: RdtIn, ctx) -> dict:
    m = C.market()
    d = C.data()
    if inp.run == "rt" and inp.north_central_weight is not None:
        raise AgentError("invalid_input", "--north-central-weight applies to the day-ahead run only",
                         "drop it, or use --run da: the regional prices it weights are day-ahead only")
    days = C.window(d, f"{PRODUCT[inp.run]} files", inp.day, inp.days, _prefer(d, inp.run))
    read: set[str] = set()
    rows: list[dict] = []
    scored: list[str] = []
    without: list[dict] = []
    last_refusal: AgentError | None = None
    notes: list[str] = [
        "RDT duals sit inside every node's MCC: `rdt_in_mcc` is that term for a node on each side of the row.",
        "mu is the posted shadow price with its sign removed; interval_end is UTC, hours are hour-ending EST.",
        "No op says which side of the RDT a CPNode is on. A node's MCC equal to one side's `rdt_in_mcc` suggests that side "
        "only if nothing else bound that hour; say it is inferred."]
    inferred: list[str] = ["mu = |posted|, read as MISO's negative-posted dual (as in da_bc); the sign on RDT rows is "
                           "unverified until a real archive runs E1"]
    cancelled = False
    for i, day in enumerate(days):
        if ctx.cancelled():
            cancelled = True
            break
        try:
            rows += _day_rows(d, day, inp, inferred, notes, read)
            scored.append(day.isoformat())
        except AgentError as e:
            if e.code != "unavailable":
                raise
            without.append({"day": day.isoformat(), "reason": e.message})
            last_refusal = e
        if ctx.progress:
            ctx.progress(i + 1, len(days))
    if not scored and not cancelled:
        raise last_refusal or C.no_file(d, PRODUCT[inp.run], days[-1])
    if inp.run == "rt":
        notes.append("rt has no regional prices here: the RT LMP files are ex-post (ELMP) prices, and the ex-ante MEC "
                     "the regional formula needs is not published for real time.")
    positive = sum(1 for r in rows if (r["posted"] or 0.0) > 0)
    if positive:
        notes.append(f"{positive} row(s) posted a positive shadow price, the opposite of MISO's usual sign: read as its "
                     "magnitude; check them against the report")
    blank = [r for r in rows if r.get("mec") is not None and r.get("north_central") is None]
    if blank:
        notes.append(f"{len(blank)} binding row(s) have no regional prices, on {', '.join(sorted({r['day'] for r in blank}))}: "
                     "no published load share for those hours; pass --north-central-weight")
    rows.sort(key=lambda r: (-(r["mu"] or 0.0), r["interval_end"]))
    lim, pen = _limits(days[-1])
    out: dict[str, Any] = {
        "market": m.id, "currency": C.currency(days[-1]), "run": inp.run, "days": scored, "days_without_data": without,
        "limits": {"north_to_south_mw": lim.north_to_south_mw, "south_to_north_mw": lim.south_to_north_mw,
                   "names": {"north_to_south": lim.names[0], "south_to_north": lim.names[1]},
                   "modeled_as": lim.modeled_as, "keys": list(rdt.KEYS[:4])},
        "penalty": {"class": pen.id, "basis": pen.basis, "bands": [[s, p] for s, p in pen.bands]},
        "binding": rows, "total": len(rows), "summary": _summary(rows), "notes": sorted(set(notes), key=notes.index)}
    if cancelled:
        out["partial"] = True
    out = plain(out)
    out["_prov"] = C.job_provenance({"run": inp.run, "days": [x.isoformat() for x in days], "products": sorted(read)},
                                    sorted(set(inferred)), [PRODUCT[inp.run]])
    out["credit"] = TERMS_NOTE  # the terms of the files it read, in words, beside the code in provenance
    return out


def _prefer(d: MisoData, run: str):
    """Real time's default day is the last with its report filed (RT reports post a day after the DA prices)."""
    return (lambda day: d.has_report("rt_pbc", day)) if run == "rt" else None


def _extra(inp: RdtIn) -> dict:
    d = C.data()
    days = C.try_window(d, inp.day, inp.days, _prefer(d, inp.run))
    what = ["pbc:" + inp.run, *(["irsf"] if inp.run == "rt" else ["prices", "load", "masked"])]
    return C.stamp(d, what, days)


register(ReadFirstOp("miso.rdt", "The North/Central-South Regional Directional Transfer as MISO published it: shadow prices per "
            "direction, penalty flags, and the energy price each side sees (RDT duals sit inside every node's MCC)", RdtIn, run_rdt, output=RdtOut, group="markets", long=True, job_prefix="mrdt",
            side_effects=False, hash_extra=_extra, reshow=_shown,
            examples=[with_notes("chatlmp miso rdt --day 2026-03-02"),
                      "chatlmp miso rdt --run rt --day 2026-03-02 --limit 288",
                      "chatlmp miso rdt --day 2026-03-02 --days 30 --detach   # a month: returns the job id at once",
                      "chatlmp miso rdt --north-central-weight 0.75"],
            next=["chatlmp markets constraints --market miso --day <day>",
                  "chatlmp miso elmp-effect --day <day>", "chatlmp jobs results <job>"]))
