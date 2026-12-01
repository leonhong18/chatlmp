"""Reserve clearing results: `da_reserve_market_results` (hourly) and `reserve_market_results` (real time).

One row per locale (`PJM_RTO`, `MAD`: the API Guide's values) and service (`SR` synchronized, `PR` primary, `REG`
regulation), with the clearing price `mcp`, the capped price
`mcp_capped`, the requirement `as_req_mw` and the cleared quantities. The service codes map to the market's
products in `SERVICE_PRODUCT`; a code not listed there is kept as published and reported.

**Time.** Day-ahead results are hourly. Real-time results are assumed five-minute (RT settles every five minutes);
the API Guide does not state it, so the reader measures the row spacing and uses it when it differs.

The cascade identity (synchronized ≥ primary ≥ secondary price) is checked by `cascade_violations`, not enforced on
parse: a published violation is a finding for the back-cast, not a bad file.
"""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from .common import AdapterError, Parsed, number, series_issues, text
from .dataminer import read_rows, require, series_kind

# PJM's service codes (API Guide, reserve_market_results "Service": PR, REG, SR) -> the market's product ids
# (market.PRODUCTS); REG is regulation, which has no product in the Market. The secondary (30-minute) reserve's code
# is not listed in the guide: `30MIN` is read as it by its name (UNVERIFIED), so the cascade check can test it, and every
# file that carries it says so in its issues until a recorded file and the guide confirm it.
SERVICE_PRODUCT = {"SR": "synchronized", "PR": "nonsynchronized", "30MIN": "secondary", "REG": None}
UNVERIFIED_CODES = {"30MIN": "the secondary (30-minute) reserve"}
QUANTITIES = ("as_req_mw", "total_mw", "as_mw", "ss_mw", "tier1_mw", "ircmwt2", "dsr_as_mw", "nsr_mw", "regd_mw",
              "reg_ccp", "reg_pcp")


@dataclass(frozen=True)
class ReserveResult:
    feed: str
    interval_end: datetime
    seconds: int
    locale: str
    service: str
    product: str | None  # the market's product id, None for regulation or an unknown code
    mcp: float
    mcp_capped: float | None
    requirement_mw: float | None
    quantities: tuple[tuple[str, float | None], ...]

    def quantity(self, name: str) -> float | None:
        return dict(self.quantities).get(name)


def parse(feed: str, src: str | bytes | Path) -> Parsed:
    spec, rows, issues = read_rows(src, feed)
    kept: dict[tuple, ReserveResult] = {}
    unknown = set()
    dupes = 0
    for r in rows:
        w = f"{feed} line {r.line}"
        require(r.cells, ("locale", "service"), w)
        svc = text(r.get("service")).upper()
        if svc not in SERVICE_PRODUCT:
            unknown.add(svc)
        q = tuple((n, number(r.get(n), f"{w} {n}", blank_ok=True)) for n in QUANTITIES if n in r.cells)
        rec = ReserveResult(feed, r.end, r.seconds, text(r.get("locale")), svc, SERVICE_PRODUCT.get(svc),
                            number(r.get("mcp"), f"{w} mcp"), number(r.get("mcp_capped"), f"{w} mcp_capped",
                                                                     blank_ok=True),
                            dict(q).get("as_req_mw"), q)
        k = (rec.locale, rec.service, rec.interval_end)
        if k in kept:
            if kept[k] != rec:
                raise AdapterError(w, f"{rec.locale} {rec.service} at {rec.interval_end.isoformat()} appears twice "
                                      "with different values")
            dupes += 1
            continue
        kept[k] = rec
    if unknown:
        issues.append(f"{feed}: service codes not mapped to a product: {', '.join(sorted(unknown))}")
    for code in sorted({x.service for x in kept.values()} & set(UNVERIFIED_CODES)):
        issues.append(f"{feed}: service code {code} is read as {UNVERIFIED_CODES[code]} by its name; the API Guide does "
                      "not list it, so the mapping is unverified")
    if dupes:
        issues.append(f"{feed}: {dupes} exact duplicate row(s) dropped")
    by = defaultdict(list)
    for x in kept.values():
        by[(x.locale, x.service)].append((x.interval_end, x.seconds))
    lengths = {x.seconds for x in kept.values()}
    issues += series_issues(feed, by, series_kind(lengths.pop() if len(lengths) == 1 else None))
    return Parsed(feed, tuple(kept.values()), {"rows": len(rows)}, tuple(issues))


def cascade_violations(results: Parsed, tol: float = 0.005) -> list[str]:
    """Locale-intervals where the synchronized price is below the primary price, or primary below secondary (the
    cascade SR ⊂ PR ⊂ 30-minute makes the prices non-increasing down the cascade)."""
    by: dict[tuple, dict[str, float]] = defaultdict(dict)
    for x in results.records:
        if x.product:
            by[(x.locale, x.interval_end)][x.product] = x.mcp
    out = []
    for (loc, t), p in sorted(by.items()):
        for hi, lo in (("synchronized", "nonsynchronized"), ("nonsynchronized", "secondary")):
            if hi in p and lo in p and p[hi] + tol < p[lo]:
                out.append(f"{loc} {t.isoformat()}: {hi} {p[hi]} < {lo} {p[lo]}")
    return out

