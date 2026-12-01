"""`miso.elmp-effect`: ex-post minus ex-ante, from the published day-ahead files.

Ex-ante prices are the dispatch run's; ex-post prices come from a separate ELMP pricing pass and are the ones that
settle (`rules/elmp.py`). The op reads both files and reports the difference, for energy (MEC), losses (MLC), congestion
(MCC) and the LMP: per interval and per CPNode. An hour whose MEC moved by more than `ladder.ELMP_FLAG_USD` is flagged,
which is the same rule that keeps it out of E2's bars.

Real time is not offered: only ex-post RT LMP files are published (`files.PATTERNS`), so RT has no ex-ante
file to compare with. A job (`--detach`, `jobs status`, `jobs cancel`). A cancelled one answers `partial`.
"""
from __future__ import annotations

import datetime as dt
from typing import Any

import pandas as pd
from pydantic import Field

from chatlmp.agent.errors import AgentError
from chatlmp.agent.ops import Input, Output, register
from chatlmp_markets.commands.common import CREDIT_HELP, SYNTHETIC_HELP, ReadFirstOp, iso, num, plain
from chatlmp_markets.data import unread

from ..backcast import ladder as L
from ..backcast.data import MisoData
from ..data._meta import TERMS_NOTE
from ..data._time import to_he
from ..rules import elmp
from ..tables import Unresolved
from . import common as C
from .notes import with_notes

EX_ANTE, EX_POST = L.SCORING_SOURCE, "da_expost_lmp"
COLUMNS = ("LMP", "MEC", "MLC", "MCC")


class ElmpIn(Input):
    day: dt.date | None = Field(None, description="the last operating day, YYYY-MM-DD, hour-ending EST with no DST "
                                                  "(default: the last day with prices)")
    days: int = Field(1, ge=1, le=366, description="how many price days, ending at --day")
    location: str | None = Field(None, max_length=128, description="only CPNodes whose name contains this text")
    limit: int = Field(20, ge=1, le=100000, description="CPNodes shown, largest mean |ex-post - ex-ante| LMP first")
    wait_s: float | None = Field(None, ge=0, description="MCP and --wait: return the job handle after this long")


class ElmpOut(Output):
    market: str
    synthetic: str | None = Field(None, description=SYNTHETIC_HELP)
    credit: str | None = Field(None, description=CREDIT_HELP)
    currency: str = Field(description="ISO 4217 code the prices and flag_usd are in; nothing is converted")
    days: list[str] = Field(description="the days compared, oldest first")
    days_without_data: list[dict] = Field(description="days asked but not read, each with the reason")
    ex_ante: str
    ex_post: str
    settles: str = Field(description="the price that settles on the last day: ex_post (the ELMP pass)")
    flag_usd: float = Field(description="an hour is flagged when |ex-post MEC - ex-ante MEC| exceeds this (per MWh, in `currency`)")
    intervals: list[dict] = Field(description="per interval: interval_end (UTC), hour_ending (EST), ex-ante and ex-post "
                                              "MEC, delta_mec, largest |delta LMP| across CPNodes, flagged")
    locations: list[dict] = Field(description="per CPNode: node_type and mean ex-post minus ex-ante LMP, MEC, MLC, MCC; "
                                              "largest |delta LMP| first")
    total_locations: int = Field(description="CPNodes before --limit (and after --location)")
    summary: dict = Field(description="intervals, flagged intervals, mean and max |delta MEC|, mean delta MEC")
    notes: list[str]
    partial: bool | None = Field(None, description="cancelled: the days finished so far")


def _files(d: MisoData, day: dt.date) -> tuple[pd.DataFrame, pd.DataFrame, list[str]]:
    (ante, ante_found), (post, post_found) = unread(d.prices(day, EX_ANTE)), unread(d.prices(day, EX_POST))
    for name, frame in ((EX_ANTE, ante), (EX_POST, post)):
        if frame is None or not len(frame):
            raise C.no_file(d, name, day)
    return ante, post, [f"{day}: {x}" for x in (*ante_found, *post_found)]


def _only_one_file(ante: pd.DataFrame, post: pd.DataFrame, day: dt.date) -> str | None:
    a, b = set(ante["location"]), set(post["location"])
    return None if a == b else (f"{day}: {len(a - b)} CPNode(s) only in {EX_ANTE} and {len(b - a)} only in {EX_POST} "
                                "are left out")


def _delta(ante: pd.DataFrame, post: pd.DataFrame) -> pd.DataFrame:
    """Rows of both files, joined on (interval, CPNode), with `<COLUMN>_ante`, `<COLUMN>_post` and `delta_<COLUMN>`."""
    keep = ["interval_end", "location", "node_type", *COLUMNS]
    joined = ante[keep].merge(post[keep], on=["interval_end", "location"], suffixes=("_ante", "_post"))
    joined["node_type"] = joined.pop("node_type_ante")
    joined = joined.drop(columns=["node_type_post"])
    for c in COLUMNS:
        joined[f"delta_{c}"] = joined[f"{c}_post"] - joined[f"{c}_ante"]
    return joined


def _per_interval(j: pd.DataFrame) -> pd.DataFrame:
    g = j.groupby("interval_end")
    out = g.agg(mec_ante=("MEC_ante", lambda s: (s.min() + s.max()) / 2),
                mec_post=("MEC_post", lambda s: (s.min() + s.max()) / 2),
                max_abs_delta_lmp=("delta_LMP", lambda s: s.abs().max())).reset_index()
    out["delta_mec"] = out["mec_post"] - out["mec_ante"]
    out["flagged"] = out["delta_mec"].abs() > L.ELMP_FLAG_USD
    return out


def _shown(out: dict, inp: Any, _d: Any = None) -> dict:
    """The stored rows cut to this call's --limit (the limit is presentation: never in the run hash)."""
    return {**out, "locations": out["locations"][: inp.limit]} if "locations" in out else out


def run_elmp(inp: ElmpIn, ctx) -> dict:
    m = C.market()
    d = C.data()
    days = C.window(d, f"{EX_ANTE} and {EX_POST} files", inp.day, inp.days)
    intervals, frames, scored, without = [], [], [], []
    notes = ["Ex-post (ELMP) prices settle; ex-ante prices are the dispatch run. Never score an ex-ante back-cast "
             "against ex-post prices.",
             "MEC is the derived residual LMP - MLC - MCC, the same at every CPNode in an interval.",
             "Real time has no ex-ante LMP file, so this op covers the day-ahead market only.",
             "In `intervals`, max_abs_delta_lmp is the largest change at any CPNode that hour, not a named node's; "
             "`locations` holds each node's means over the days asked, not one hour."]
    cancelled = False
    last_refusal: AgentError | None = None
    for i, day in enumerate(days):
        if ctx.cancelled():
            cancelled = True
            break
        try:
            ante, post, found = _files(d, day)
            notes += found
            j = _delta(ante, post)
            if not len(j):
                raise C.no_file(d, EX_POST, day, f"its CPNodes and hours match none of {EX_ANTE}'s")
            if (mismatch := _only_one_file(ante, post, day)):
                notes.append(mismatch)
        except AgentError as e:
            if e.code != "unavailable":
                raise
            without.append({"day": day.isoformat(), "reason": e.message})
            last_refusal = e
            continue
        intervals.append(_per_interval(j))
        frames.append(j)
        scored.append(day.isoformat())
        if ctx.progress:
            ctx.progress(i + 1, len(days))
    if not scored and not cancelled:
        raise last_refusal or C.no_file(d, EX_POST, days[-1])
    joined = pd.concat(frames, ignore_index=True) if frames else None
    per = pd.concat(intervals, ignore_index=True).sort_values("interval_end") if intervals else None
    interval_rows, loc_rows, total, summary = [], [], 0, _empty()
    if per is not None:
        interval_rows = [{"interval_end": iso(r.interval_end.to_pydatetime()), "hour_ending": to_he(r.interval_end.to_pydatetime())[1],
                          "ex_ante_mec": num(r.mec_ante, 4), "ex_post_mec": num(r.mec_post, 4),
                          "delta_mec": num(r.delta_mec, 4), "max_abs_delta_lmp": num(r.max_abs_delta_lmp, 4),
                          "flagged": bool(r.flagged)} for r in per.itertuples(index=False)]
        selected = joined[joined["location"].astype(str).str.contains(inp.location, case=False, regex=False)] \
            if inp.location else joined
        if inp.location and not len(selected):
            notes.append(f"no CPNode name contains {inp.location!r}")
        by = selected.groupby(["location", "node_type"], dropna=False).agg(**{f"delta_{c}": (f"delta_{c}", "mean") for c in COLUMNS})
        by = by.reset_index().assign(_o=lambda x: x["delta_LMP"].abs()).sort_values(["_o", "location"], ascending=[False, True])
        total = len(by)
        loc_rows = [{"location": str(r.location), "node_type": None if pd.isna(r.node_type) else str(r.node_type),
                     **{f"delta_{c.lower()}": num(getattr(r, f"delta_{c}"), 4) for c in COLUMNS}}
                    for r in by.itertuples(index=False)]
        summary = _stats(per)
    try:
        settles = elmp.settles(days[-1])
    except Unresolved as e:
        raise AgentError("unavailable", f"market 'miso': the parameter tables have no ELMP value for {days[-1]}: {e}",
                         "the tables' rows start at 2024-09-30 for most keys", {"market": "miso"}) from None
    out: dict[str, Any] = {"market": m.id, "currency": C.currency(days[-1]), "days": scored,
                           "days_without_data": without, "ex_ante": EX_ANTE,
                           "ex_post": EX_POST, "settles": settles, "flag_usd": L.ELMP_FLAG_USD,
                           "intervals": interval_rows, "locations": loc_rows, "total_locations": total,
                           "summary": summary, "notes": notes}
    if cancelled:
        out["partial"] = True
    out = plain(out)
    out["_prov"] = C.job_provenance({"days": [x.isoformat() for x in days], "products": [EX_ANTE, EX_POST]},
                                    ["MEC: derived as LMP - MLC - MCC (MISO publishes LMP, MLC and MCC)"],
                                    [EX_ANTE, EX_POST])
    out["credit"] = TERMS_NOTE  # the terms of the files it read, in words, beside the code in provenance
    return out


def _empty() -> dict:
    return {"intervals": 0, "flagged_intervals": 0, "mean_delta_mec": None, "mean_abs_delta_mec": None,
            "max_abs_delta_mec": None}


def _stats(per: pd.DataFrame) -> dict:
    a = per["delta_mec"].abs()
    return {"intervals": len(per), "flagged_intervals": int(per["flagged"].sum()),
            "mean_delta_mec": num(per["delta_mec"].mean(), 4), "mean_abs_delta_mec": num(a.mean(), 4),
            "max_abs_delta_mec": num(a.max(), 4)}


def _extra(inp: ElmpIn) -> dict:
    d = C.data()
    days = C.try_window(d, inp.day, inp.days)
    return C.stamp(d, ["prices", f"prices:{EX_POST}"], days, {"flag_usd": L.ELMP_FLAG_USD})


register(ReadFirstOp("miso.elmp-effect", "Ex-post minus ex-ante: how far MISO's ELMP pricing pass moved each hour's energy price "
            "and each CPNode's LMP from the dispatch run (ex-post prices settle)", ElmpIn, run_elmp,
            output=ElmpOut, group="markets", long=True, job_prefix="melmp", side_effects=False, hash_extra=_extra,
            reshow=_shown,
            examples=[with_notes("chatlmp miso elmp-effect --day 2026-03-02"),
                      "chatlmp miso elmp-effect --day 2026-03-02 --days 30 --detach   # a month: returns the job id",
                      "chatlmp miso elmp-effect --location HUB --limit 10"],
            next=["chatlmp markets backcast --market miso --rung E2", "chatlmp miso rdt --day <day>",
                  "chatlmp jobs results <job>"]))
