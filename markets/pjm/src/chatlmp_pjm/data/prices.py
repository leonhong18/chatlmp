"""The LMP feeds: `da_hrl_lmps`, `rt_hrl_lmps`, `rt_fivemin_hrl_lmps` (verified) and `rt_unverified_fivemin_lmps`.

**Components and signs.** PJM's LMP is the system energy price plus the congestion price plus the loss price, each
published at every pnode, all with sign +1 (OA Sch.1 §2.5(c); `market.PRICE_FILES`, `market.SIGN`). A record keeps
the published columns under the shared component ids (`energy`, `congestion`, `loss`), already in canonical sign.
The unverified five-minute feed has no system energy price column, so its `energy` is None (implied as the
remainder, never stored as if published).

**Versions.** Each row has `version_nbr` and `row_is_current`. For one pnode and interval the reader keeps the row
marked current, else the highest version, and reports how many it superseded. Two different rows with the same
version are refused.

**Time.** Hourly feeds are 3,600 s and five-minute feeds 300 s, beginning at the stamped time; `interval_end` is
the canonical UTC end. The fall-back day has 25 hourly intervals (300 five-minute ones), the spring-forward day 23.

    p = parse("da_hrl_lmps", path)
    e0_rows(p.records)            # rows for chatlmp_markets' PriceSchema / check_e0, in the source's column names
"""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from .common import AdapterError, Parsed, flag, integer, kv, number, series_issues, text
from .dataminer import FEEDS, read_rows, series_kind

# feed -> {component id: column}; the canonical sign of every PJM component is +1 (market.SIGN).
COLUMNS: dict[str, dict[str, str]] = {
    "da_hrl_lmps": {"lmp": "total_lmp_da", "energy": "system_energy_price_da", "congestion": "congestion_price_da",
                    "loss": "marginal_loss_price_da"},
    "rt_hrl_lmps": {"lmp": "total_lmp_rt", "energy": "system_energy_price_rt", "congestion": "congestion_price_rt",
                    "loss": "marginal_loss_price_rt"},
    "rt_fivemin_hrl_lmps": {"lmp": "total_lmp_rt", "energy": "system_energy_price_rt",
                            "congestion": "congestion_price_rt", "loss": "marginal_loss_price_rt"},
    "rt_unverified_fivemin_lmps": {"lmp": "total_lmp_rt", "congestion": "congestion_price_rt",
                                   "loss": "marginal_loss_price_rt"},
}
SIGN = 1
VERIFIED = {"rt_fivemin_hrl_lmps": "verified", "rt_unverified_fivemin_lmps": "unverified"}


@dataclass(frozen=True)
class LmpRecord:
    """One pnode's price for one interval. `interval_end` is canonical UTC; `seconds` the interval length; prices in
    $/MWh; `energy` None where the feed publishes no system energy price."""

    feed: str
    interval_end: datetime
    seconds: int
    pnode_id: int
    pnode_name: str
    type: str
    zone: str
    voltage_kv: float | None
    equipment: str
    lmp: float
    energy: float | None
    congestion: float
    loss: float
    version: int | None
    current: bool | None

    @property
    def status(self) -> str:
        """`verified`, `unverified`, or `final` for the hourly feeds."""
        return VERIFIED.get(self.feed, "final")


def parse(feed: str, src: str | bytes | Path) -> Parsed:
    if feed not in COLUMNS:
        raise AdapterError(feed, "not an LMP feed")
    spec, rows, issues = read_rows(src, feed)
    cols = COLUMNS[feed]
    kept: dict[tuple[int, datetime], LmpRecord] = {}
    order: list[tuple[int, datetime]] = []
    superseded = dupes = 0
    for r in rows:
        w = f"{feed} line {r.line}"
        c = r.cells
        rec = LmpRecord(
            feed=feed, interval_end=r.end, seconds=r.seconds, pnode_id=integer(c.get("pnode_id", ""), w),
            pnode_name=text(c.get("pnode_name", "")), type=text(c.get("type", "")), zone=text(c.get("zone", "")),
            voltage_kv=kv(c.get("voltage", "")), equipment=text(c.get("equipment", "")),
            lmp=number(c.get(cols["lmp"], ""), f"{w} {cols['lmp']}"),
            energy=number(c.get(cols["energy"], ""), f"{w} {cols['energy']}") if "energy" in cols else None,
            congestion=number(c.get(cols["congestion"], ""), f"{w} {cols['congestion']}"),
            loss=number(c.get(cols["loss"], ""), f"{w} {cols['loss']}"),
            version=integer(c.get("version_nbr", ""), f"{w} version_nbr", blank_ok=True),
            current=flag(c.get("row_is_current", ""), f"{w} row_is_current"))
        k = (rec.pnode_id, rec.interval_end)
        old = kept.get(k)
        if old is None:
            kept[k] = rec
            order.append(k)
            continue
        if old == rec:
            dupes += 1
            continue
        if _rank(rec) == _rank(old):
            raise AdapterError(w, f"pnode {rec.pnode_id} at {rec.interval_end.isoformat()} appears twice with "
                                  f"different values and the same version ({rec.version})")
        superseded += 1
        if _rank(rec) > _rank(old):
            kept[k] = rec
    if superseded:
        issues.append(f"{feed}: {superseded} superseded version(s) dropped (kept row_is_current, else the highest "
                      "version_nbr)")
    stale = [kept[k] for k in order if kept[k].current is False]
    if stale:
        # the best figure the file holds, so it is kept, but never as if it were the current version
        eg = ", ".join(f"pnode {r.pnode_id} at {r.interval_end.isoformat()} (version {r.version})" for r in stale[:3])
        issues.append(f"{feed}: {len(stale)} row(s) kept are not current (row_is_current FALSE and no current row in the "
                      f"file), so they may have been superseded: {eg}")
    if dupes:
        issues.append(f"{feed}: {dupes} exact duplicate row(s) dropped")
    recs = tuple(kept[k] for k in order)
    by: dict[int, list] = defaultdict(list)
    for x in recs:
        by[x.pnode_id].append((x.interval_end, x.seconds))
    issues += series_issues(feed, by, series_kind(FEEDS[feed].seconds))
    return Parsed(feed, recs, {"rows": len(rows)}, tuple(issues))


def _rank(r: LmpRecord) -> tuple[int, int]:
    return (1 if r.current else 0, r.version if r.version is not None else -1)


def merge_verified(verified: Parsed | list[LmpRecord], unverified: Parsed | list[LmpRecord]) -> list[LmpRecord]:
    """Five-minute prices with verified rows over unverified ones, per pnode and interval (latest wins, verified over
    unverified). Unverified rows remain only where no verified row exists."""
    v = verified.records if isinstance(verified, Parsed) else verified
    u = unverified.records if isinstance(unverified, Parsed) else unverified
    have = {(r.pnode_id, r.interval_end) for r in v}
    out = list(v) + [r for r in u if (r.pnode_id, r.interval_end) not in have]
    return sorted(out, key=lambda r: (r.interval_end, r.pnode_id))


def e0_rows(records: list[LmpRecord] | Parsed) -> list[dict]:
    """Rows for the E0 check (`chatlmp_markets` `PriceSchema.check` / `check_e0`): one per pnode-interval, in the
    source's own column names, with `interval_end` (canonical UTC) and `location` (the pnode id as text). A feed
    without a published energy column leaves it out (E0 implies it)."""
    recs = records.records if isinstance(records, Parsed) else records
    out = []
    for r in recs:
        cols = COLUMNS[r.feed]
        row = {"interval_end": r.interval_end, "location": str(r.pnode_id), cols["lmp"]: r.lmp,
               cols["congestion"]: r.congestion, cols["loss"]: r.loss}
        if "energy" in cols:
            row[cols["energy"]] = r.energy
        out.append(row)
    return out
