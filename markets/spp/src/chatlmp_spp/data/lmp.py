"""LMPs with their components: DA and RTBM, by settlement location and by bus (products `spp.da-lmp-sl`,
`spp.da-lmp-bus`, `spp.rtbm-lmp-sl`, `spp.rtbm-lmp-bus`; the multi-day forecast file has the same columns).

Columns, found by name: `Interval` (CPT, display), `GMTIntervalEnd` (the time base), `BAA` (from 2026-04-01; absent
before, when there was one area), `Settlement Location` (settlement-location files only), `Pnode`, `LMP`, `MLC`,
`MCC`, `MEC`. Signs: LMP = MEC + MLC + MCC, every component added as published (`loss.lmp_formula`), so no sign
adapter flips anything; the identity is checked on every row to the published rounding (four decimals, half a step
per value) and a miss is an `identity` issue.

Records carry the canonical UTC interval end, the location (the settlement location, or the pnode in a bus file),
its pnode, the market's area id (`SWPP` or `SWPW`), and the four prices. The area is the `BAA` cell, except for a
location that cell contradicts: when a location's `BAA` names one area while its MEC is the other area's in every
interval the two MECs differ, taking the cell would give one area two energy prices, so the location is read as the
area it is priced in and reported as an `area_mismatch` issue. `frame()` gives E0's frame: one row per
location-interval in the source's own column names, the interval column holding UTC ends.
"""
from __future__ import annotations

from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass, replace
from datetime import date, datetime

from ._read import FormatError, Issue, Parsed, area, read_table, req, series_issues, text, timed

PRODUCTS = {  # product key -> (E0 source key of market.PRICE_SOURCES, interval seconds, by location?)
    "spp.da-lmp-sl": ("da_lmp_by_location", 3600, True),
    "spp.da-lmp-bus": ("da_lmp_by_bus", 3600, False),
    "spp.rtbm-lmp-sl": ("rtbm_lmp_by_location", 300, True),
    "spp.rtbm-lmp-bus": ("rtbm_lmp_by_bus", 300, False),
}
STEP = 0.0001  # the published format writes prices to four decimals (files.PRICE_DECIMALS)
TOL = 4 * STEP / 2 + 1e-9
MEC_MATCH = 0.001  # $: a row is priced at an area's energy when within this of its modal MEC (each location's price is
# rounded on its own, so one area's MEC column can sit a published step or two apart)
MEC_DIFFER = 0.01  # $: an interval says nothing about a location's area unless the two modal MECs differ by more


@dataclass(frozen=True, slots=True)
class LmpRecord:
    interval_end: datetime
    location: str
    pnode: str
    area: str
    lmp: float
    mec: float
    mlc: float
    mcc: float


def parse(source, product: str, *, day: date | None = None, name: str = "", version: str | None = None
          ) -> Parsed[LmpRecord]:
    """One LMP file. `day`: the operating day it holds (from the file name), which turns on the completeness check
    (23, 24 or 25 hours on the DST days)."""
    if product not in PRODUCTS:
        raise FormatError(f"{product!r} is not an LMP product ({', '.join(PRODUCTS)})")
    _, seconds, by_location = PRODUCTS[product]
    need = ["GMTIntervalEnd", "Pnode", "LMP", "MLC", "MCC", "MEC"] + (["Settlement Location"] if by_location else [])
    t = read_table(source, need, name=name)
    c_loc = t.col("Settlement Location") if by_location else t.col("Pnode")
    c_pn, c_lmp, c_mlc, c_mcc, c_mec = (t.col(c) for c in ("Pnode", "LMP", "MLC", "MCC", "MEC"))
    c_baa = t.col("BAA") if t.has("BAA") else None
    issues: list[Issue] = []
    recs: list[LmpRecord] = []
    keyed = []
    for ln, end, cells in timed(t, ["GMTIntervalEnd"], ["Interval"], issues, key=lambda c: text(c[c_loc])):
        loc = text(cells[c_loc])
        if not loc:
            raise FormatError(f"{t.name}: line {ln}: empty location")
        lmp, mlc, mcc, mec = (req(cells[c], t.name, ln) for c in (c_lmp, c_mlc, c_mcc, c_mec))
        if abs(lmp - (mec + mlc + mcc)) > TOL:
            issues.append(Issue("identity", f"LMP {lmp} != MEC + MLC + MCC = {mec + mlc + mcc:.4f}", ln, loc))
        recs.append(LmpRecord(end, loc, text(cells[c_pn]), area(cells[c_baa] if c_baa is not None else None,
                                                                 t.name, ln), lmp, mec, mlc, mcc))
        keyed.append((loc, end, ln))
    issues.extend(series_issues(keyed, seconds, day))
    recs = _read_areas_from_energy(recs, issues)
    return Parsed(product, tuple(recs), tuple(issues), t.name, day, version)


def _read_areas_from_energy(recs: list[LmpRecord], issues: list[Issue]) -> list[LmpRecord]:
    """`recs` with each location whose `BAA` cell its own MEC contradicts moved to the area it is priced in: it never
    matches its stated area's modal MEC and always matches the other's, over the intervals where the two differ."""
    if len({r.area for r in recs}) < 2:
        return recs
    counts: dict[tuple[datetime, str], Counter] = {}
    for r in recs:
        counts.setdefault((r.interval_end, r.area), Counter())[round(r.mec, 3)] += 1
    mode = {k: c.most_common(1)[0][0] for k, c in counts.items()}
    seen: dict[str, list[int]] = {}  # location -> [intervals that tell, matches of the stated area, of the other]
    other: dict[str, str] = {}
    for r in recs:
        o = "SWPW" if r.area == "SWPP" else "SWPP"
        own, far = mode.get((r.interval_end, r.area)), mode.get((r.interval_end, o))
        if own is None or far is None or abs(own - far) <= MEC_DIFFER:
            continue
        s = seen.setdefault(r.location, [0, 0, 0])
        other[r.location] = o
        s[0] += 1
        s[1] += abs(r.mec - own) <= MEC_MATCH
        s[2] += abs(r.mec - far) <= MEC_MATCH
    moved = {loc: other[loc] for loc, (n, mine, theirs) in seen.items() if n and not mine and theirs == n}
    if not moved:
        return recs
    for loc, to in sorted(moved.items()):
        issues.append(Issue("area_mismatch", f"listed under the other BAA but priced at {to}'s MEC in all {seen[loc][0]} "
                            f"intervals where the two differ: read as {to}", None, loc))
    return [replace(r, area=moved[r.location]) if r.location in moved else r for r in recs]


def frame(records: Iterable[LmpRecord]):
    """E0's frame (chatlmp_markets.backcast.check_e0): `interval_end` (UTC), `location`, `area`, then `LMP`, `MEC`,
    `MLC`, `MCC` under the published column names."""
    import pandas as pd

    rows = [(r.interval_end, r.location, r.area, r.lmp, r.mec, r.mlc, r.mcc) for r in records]
    return pd.DataFrame(rows, columns=["interval_end", "location", "area", "LMP", "MEC", "MLC", "MCC"])


def key(r: LmpRecord):
    return (r.location, r.interval_end)
