"""Masked public bids: `PUB_BID` inside the groups `PUB_DAM_GRP` and `PUB_RTM_GRP`, posted 90 days after the trading
day (`data.pub_bid.lag_days`). The offer side of the E2 re-clear.

**Masked, and kept that way.** The only identifiers are `SCHEDULINGCOORDINATOR_SEQ` and `RESOURCEBID_SEQ`, both
masked; there is no location, unit name, award or commitment. The masked ids are stable across days, so a resource
can be followed over time. **Never infer which unit or location sits behind one** (AGENTS.md;
`chatlmp_markets.nodes.matcher.guard` refuses masked codes): `BidRow.masked` is always True, and nothing here joins
a bid to a node.

**Layout** (the published file format, DAM): `STARTTIME, STOPTIME, STARTTIME_GMT, STOPTIME_GMT, STARTDATE,
MARKET_RUN_ID, RESOURCE_TYPE, SCHEDULINGCOORDINATOR_SEQ, RESOURCEBID_SEQ, TIMEINTERVALSTART, TIMEINTERVALEND,
TIMEINTERVALSTART_GMT, TIMEINTERVALEND_GMT, PRODUCTBID_DESC, PRODUCTBID_MRID, MARKETPRODUCT_DESC, MARKETPRODUCTTYPE,
SELFSCHEDMW, SCH_BID_TIMEINTERVALSTART, SCH_BID_TIMEINTERVALSTOP, SCH_BID_TIMEINTERVALSTART_GMT,
SCH_BID_TIMEINTERVALSTOP_GMT, SCH_BID_XAXISDATA, SCH_BID_Y1AXISDATA, SCH_BID_Y2AXISDATA, SCH_BID_CURVETYPE,
MINEOHSTATEOFCHARGE, MAXEOHSTATEOFCHARGE`. A row is either
- a **self-schedule**: the `TIMEINTERVAL*` stamps and `SELFSCHEDMW` filled (a blank `SELFSCHEDMW` is kept with no MW
  and reported as a `missing` issue, as a published file can carry such rows; E2 does not clear those hours); or
- a **bid-curve point**: the `SCH_BID_TIMEINTERVAL*` stamps, x = MW, y1 = price (y2 a second price where the curve
  type has one) and the curve type (`BIDPRICE`, ...).

The interval comes from whichever GMT pair is filled; the local stamps (no offset) are not used. `curves()` groups
curve points into one `BidCurve` per masked resource, product and interval, sorted by MW. **A point starts a segment**
and the last pair closes the curve (`BidCurve.segments`, Tariff App. A "Energy Bid Curve").

**Not every group is one curve.** Some energy groups in a published file have prices that fall as MW rises, which an
Energy Bid Curve may not (App. A: monotonically increasing, decreasing for demand). Their shapes are several configurations' curves under one code
(each restarting at a lower price), and no published column separates them; on interties a falling curve is an export
bid. The file is published that way: what E2 does with them is its stated policy (`backcast.e2`).

**A row can span several hours.** A row can cover 2 to 24 hours (a curve point or self-schedule that holds over
consecutive hours is published once, its GMT pair the whole span). `parse` expands such a
row into one record per hour, so every record has a day-ahead hour of its own. Points of one curve often have different
spans, which is why an hour's curve is the union of the rows covering it. Each record's `seconds` is 3,600; a span that
is not a whole number of hours is an `interval_length` issue and stays one record.
"""
from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path

from . import oasis as O
from .long import _paths

REQUIRED = ("STARTTIME_GMT", "STOPTIME_GMT", "MARKET_RUN_ID", "RESOURCE_TYPE", "SCHEDULINGCOORDINATOR_SEQ",
            "RESOURCEBID_SEQ", "MARKETPRODUCTTYPE", "TIMEINTERVALSTART_GMT", "TIMEINTERVALEND_GMT", "SELFSCHEDMW",
            "SCH_BID_TIMEINTERVALSTART_GMT", "SCH_BID_TIMEINTERVALSTOP_GMT", "SCH_BID_XAXISDATA",
            "SCH_BID_Y1AXISDATA", "SCH_BID_CURVETYPE")
SECONDS = {"DAM": 3600}


@dataclass(frozen=True, slots=True)
class BidRow:
    market_run: str
    resource_type: str  # GENERATOR, INTERTIE, LOAD
    sc: str  # masked SCHEDULINGCOORDINATOR_SEQ
    resource: str  # masked RESOURCEBID_SEQ
    product: str  # MARKETPRODUCTTYPE: EN, RU, RD, SR, NR, IRU, IRD, RCU, RCD, RMU, RMD, GHG, ...
    kind: str  # "self_schedule" or "curve"
    interval_end: datetime
    seconds: int
    self_schedule_mw: float | None = None
    mw: float | None = None  # x
    price: float | None = None  # y1
    price2: float | None = None  # y2
    curve_type: str = ""
    min_eoh_soc: float | None = None
    max_eoh_soc: float | None = None
    masked: bool = True


@dataclass(frozen=True)
class BidCurve:
    sc: str
    resource: str
    resource_type: str
    product: str
    market_run: str
    interval_end: datetime
    curve_type: str
    points: tuple[tuple[float, float | None], ...]  # (MW, price), by MW, as published

    def segments(self) -> tuple[tuple[float, float], ...]:
        """The curve as steps, `(end MW, price)` in MW order: **each published point starts a segment** that runs to
        the next point's MW, and the last pair closes the curve at its maximum. A lone point is one segment ending
        at its MW. Points without a price are skipped and zero-width segments dropped (they offer no MW).

        Why: Tariff Appendix A (as of 2026-05-29), "Energy Bid Curve", p. 85: a staircase "consisting of no more than
        10 segments defined by 11 pairs of MW operating points and $/MWh" (n segments from n + 1 pairs): the last pair
        repeats the last price at the curve's maximum."""
        pts = [(float(x), float(p)) for x, p in self.points if p is not None]
        if len(pts) == 1:
            return (pts[0],)
        return tuple((b[0], a[1]) for a, b in zip(pts, pts[1:]) if b[0] > a[0])


def parse(paths: Path | str | Iterable[Path | str]) -> O.ParseResult[BidRow]:
    out: list[BidRow] = []
    issues: list[O.Issue] = []
    files: list[str] = []
    for p in _paths(paths):
        for t in O.tables(p, required=REQUIRED):
            files.append(t.name)
            issues.extend(t.issues)
            for line, row in t.rows:
                curve = bool(row["SCH_BID_TIMEINTERVALSTART_GMT"])
                if curve:
                    a, b = "SCH_BID_TIMEINTERVALSTART_GMT", "SCH_BID_TIMEINTERVALSTOP_GMT"
                elif row["TIMEINTERVALSTART_GMT"]:
                    a, b = "TIMEINTERVALSTART_GMT", "TIMEINTERVALEND_GMT"
                else:
                    issues.append(O.Issue("bad_time", t.name, line, "neither a self-schedule nor a curve interval"))
                    continue
                run = row["MARKET_RUN_ID"]
                st = O.stamp(row, issues, t.name, line, start=a, end=b, labels=False)
                if st is None:
                    continue
                n = lambda c: O.number(row.get(c, ""), issues, t.name, line, c)  # noqa: E731
                common = dict(market_run=run, resource_type=row["RESOURCE_TYPE"],
                              sc=row["SCHEDULINGCOORDINATOR_SEQ"], resource=row["RESOURCEBID_SEQ"],
                              product=row["MARKETPRODUCTTYPE"], min_eoh_soc=n("MINEOHSTATEOFCHARGE"),
                              max_eoh_soc=n("MAXEOHSTATEOFCHARGE"))
                if curve:
                    kw = dict(kind="curve", mw=n("SCH_BID_XAXISDATA"), price=n("SCH_BID_Y1AXISDATA"),
                              price2=n("SCH_BID_Y2AXISDATA"), curve_type=row["SCH_BID_CURVETYPE"])
                else:
                    kw = dict(kind="self_schedule", self_schedule_mw=n("SELFSCHEDMW"))
                    if not (row.get("SELFSCHEDMW") or "").strip():  # blank: the MW is unknown, not 0
                        issues.append(O.Issue("missing", t.name, line, f"self-schedule of {row['RESOURCE_TYPE']} "
                                                                       f"{row['RESOURCEBID_SEQ']} has a blank SELFSCHEDMW"))
                step = SECONDS.get(run)
                if step is None or st.seconds == step:
                    out.append(BidRow(interval_end=st.end, seconds=st.seconds, **common, **kw))
                elif st.seconds % step == 0:
                    for i in range(st.seconds // step):  # a span of hours: one record per hour, first hour first
                        end = st.end - timedelta(seconds=st.seconds - step * (i + 1))
                        out.append(BidRow(interval_end=end, seconds=step, **common, **kw))
                else:
                    issues.append(O.Issue("interval_length", t.name, line, f"{st.seconds} s, not a whole number of "
                                                                           f"{step}-second intervals"))
                    out.append(BidRow(interval_end=st.end, seconds=st.seconds, **common, **kw))
    return O.ParseResult(out, issues, files, O.terms_code())


def curves(rows: Iterable[BidRow]) -> list[BidCurve]:
    """The curve points grouped into one curve per masked resource, product, market run and interval (module
    docstring: a group may hold several configurations' points)."""
    g: dict[tuple, list[BidRow]] = {}
    for r in rows:
        if r.kind == "curve" and r.mw is not None:
            g.setdefault((r.sc, r.resource, r.resource_type, r.product, r.market_run, r.interval_end, r.curve_type),
                         []).append(r)
    out = []
    for (sc, res, rt, prod, run, end, ct), rs in sorted(g.items(), key=lambda kv: (kv[0][5], kv[0][:5])):
        pts = tuple(sorted(((r.mw, r.price) for r in rs), key=lambda x: x[0]))
        out.append(BidCurve(sc, res, rt, prod, run, end, ct, pts))
    return out


__all__ = ["BidRow", "BidCurve", "parse", "curves"]
