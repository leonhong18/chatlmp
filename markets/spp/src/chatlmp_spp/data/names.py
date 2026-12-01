"""SPP's file names: which product a file is, the operating day it holds, and whether it is a preliminary or final
version.

The products in `chatlmp_spp.files` match the files the package reads: daily roll-ups, day files and the files SPP
rewrites in place. The portal also holds other versions of the same data that you may download:

| Version | Names | Label |
|---|---|---|
| interval file | `RTBM-LMP-SL-YYYYMMDDHHMM.csv` (By_Interval), `*-latestInterval.csv` | `prelim` |
| daily roll-up, day file | `RTBM-LMP-DAILY-SL-YYYYMMDD.csv`, `DA-LMP-SL-YYYYMMDD0100.csv` | `final` |
| monthly roll-up | `DA-LMP-MONTHLY-SL-YYYYMM.csv`, `HOURLY_LOAD-YYYYMM.csv` | `final` |
| annual zip or file | `YYYY.zip`, `GenMix_YYYY.csv` | `final` |
| rolling two-hour generation mix | `GenMix2Hour.csv`, `GenMix2Hour_SWPW.csv` | `prelim` |
| repricing | files under `RePrice/` | `final` (a later fetch wins over the first final) |

"Final" is SPP's last published value for the interval; a price correction is a newer final. `merge` keeps, for each
record key, the value from the best version: final over prelim, and the later of two finals.
"""
from __future__ import annotations

import re
from collections.abc import Callable, Hashable, Iterable
from dataclasses import dataclass
from datetime import date, datetime

from .. import files as F
from ._read import Parsed

# RT interval files of the families that have them: (product key, interval-file regex with a `stamp` group).
_INTERVAL = (
    ("spp.rtbm-lmp-sl", r"RTBM-LMP-SL-(?P<stamp>\d{12})\.csv"),
    ("spp.rtbm-lmp-bus", r"RTBM-LMP-B-(?P<stamp>\d{12})\.csv"),
    ("spp.rtbm-mcp", r"RTBM-MCP-(?P<stamp>\d{12})\.csv"),
    ("spp.rtbm-or-cleared", r"RTBM-OR-(?P<stamp>\d{12})\.csv"),
    ("spp.rtbm-bc", r"RTBM-BC-(?P<stamp>\d{12})\.csv"),
)
_LATEST = (
    ("spp.rtbm-lmp-sl", "RTBM-LMP-SL-latestInterval.csv"),
    ("spp.rtbm-lmp-bus", "RTBM-LMP-B-latestInterval.csv"),
    ("spp.rtbm-mcp", "RTBM-MCP-latestInterval.csv"),
    ("spp.rtbm-or-cleared", "RTBM-OR-latestInterval.csv"),
    ("spp.rtbm-bc", "RTBM-BC-latestInterval.csv"),
    ("spp.genmix-365", "GenMix2Hour.csv"),
    ("spp.genmix-365-swpw", "GenMix2Hour_SWPW.csv"),
)
_MONTHLY = (
    ("spp.da-lmp-sl", r"DA-LMP-MONTHLY-SL-(?P<month>\d{6})\.csv"),
    ("spp.da-lmp-bus", r"DA-LMP-MONTHLY-B-(?P<month>\d{6})\.csv"),
    ("spp.rtbm-lmp-sl", r"RTBM-LMP-MONTHLY-SL-(?P<month>\d{6})\.csv"),
    ("spp.hourly-load", r"HOURLY_LOAD-(?P<month>\d{6})\.csv"),
)
GENMIX_ANNUAL = r"GenMix_(?:19|20)\d{2}\.csv"


@dataclass(frozen=True)
class FileName:
    """What a file name says: the product, the operating day (None for a snapshot, a month or an annual zip), the
    version label, the interval stamp of an interval file (CPT wall time as written), and the period kind."""

    product: str
    day: date | None
    version: str | None
    kind: str  # day | interval | latest | monthly | annual | snapshot
    stamp: datetime | None = None
    month: date | None = None


def identify(name: str) -> FileName:
    """The product and version of a portal file name (a repricing file reads like the day file it corrects: both
    are final, and `merge` lets the later one win). A second version kept beside the first, as
    `<stem>__<sha12>.<ext>` (`spp import` keeps a changed file that way), is the same product and day: its original
    name is matched, so a re-drop (a repricing downloaded under the day file's name) is read, the newest file winning
    (`backcast.data.Files`). Raises `ValueError` for a name no product has."""
    base = F.original_name(name.rsplit("/", 1)[-1])
    for key, pat in _INTERVAL:
        m = re.fullmatch(pat, base)
        if m:
            st = datetime.strptime(m.group("stamp"), "%Y%m%d%H%M")
            return FileName(key, None, "prelim", "interval", stamp=st)
    for key, fixed in _LATEST:
        if base == fixed:
            return FileName(key, None, "prelim", "latest")
    for key, pat in _MONTHLY:
        m = re.fullmatch(pat, base)
        if m:
            return FileName(key, None, "final", "monthly", month=datetime.strptime(m.group("month"), "%Y%m").date())
    if re.fullmatch(GENMIX_ANNUAL, base):
        return FileName("spp.genmix-annual", None, "final", "annual")
    hits = F.matching(base)
    if len(hits) > 1:
        raise ValueError(f"{base}: several products match ({', '.join(f.key for f in hits)})")
    if hits:
        f = hits[0]
        m = re.fullmatch(f.name, base)
        g = m.groupdict().get("day")
        try:
            day = datetime.strptime(g, "%Y%m%d").date() if g else None
        except ValueError:
            raise ValueError(f"{base}: {g} is not a calendar day") from None
        snapshot = f.kind == "snapshot"
        return FileName(f.key, day, None if snapshot else "final", "snapshot" if snapshot else "day")
    if re.fullmatch(r"(?:19|20)\d{2}\.zip", base):
        raise ValueError(f"{base}: an annual zip names no product by itself; its portal folder does")
    raise ValueError(f"{base}: not a file name of any SPP product the package reads (chatlmp_spp.files)")


RANK = {"prelim": 0, None: 1, "final": 2}


def merge(parsed: Iterable[Parsed], key: Callable[[object], Hashable]) -> list:
    """The records of several versions of the same data, one per `key(record)`: from the best version (final over
    prelim), and among equals from the later file in `parsed` order (a repricing read after the day file wins)."""
    best: dict[Hashable, tuple[int, int, object]] = {}
    for order, p in enumerate(parsed):
        r = RANK.get(p.version, 1)
        for rec in p.records:
            k = key(rec)
            cur = best.get(k)
            if cur is None or (r, order) >= (cur[0], cur[1]):
                best[k] = (r, order, rec)
    return [v[2] for v in best.values()]
