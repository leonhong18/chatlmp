"""Areas, the WEIM and EDAM footprint, and the transfers between balancing areas (per-BAA
balance with TSR links).

**Sources.** Tariff App. C A.2 (one power balance and one MEC per BAA), 33.7.2 (an EDAM transfer is a pair of
export and import Transfer System Resources with equal schedules and its own scheduling limit), 33.11.1 (transfer
rent); App. A "Market Area"; the WEIM and EDAM membership pages (docs/sources.md §4). Keys: `weim.member.<BAA>`,
`edam.member.<BAA>`, `weim.market.start`, `interchange.*`.

**What the shared engine must provide:** one balance row per area with its own dual (the MEC), link
variables between areas with directional limits, and the TSR rule that a transfer carries the average loss rate of its
two ends (`losses.tsr.mcl_rule`), so a transfer shows no MCL difference across it. The Market has no links yet: the
TSR pairs and their limits are published per interval (`ENE_EIM_TRANSFER_LIMITS[_TIE]`), not as a catalogue;
`transfer_links` builds them once a data adapter reads that report.

**Membership on interface v2.** Each area's `Area.active` key (`area.active.<BAA>`) lists the processes it clears in, so
`market_area` is `active_areas` of the Market. `edam_members` and `weim_members` read the source rows those are drawn
from (`tests/test_rules.py` keeps the two in step on every date a row starts or ends).

**Implemented here:** who is in which market on a day, and the market area of each process.
"""
from __future__ import annotations

from datetime import date
from typing import Literal

from . import NeedsEngine, reader

Process = Literal["da", "ruc", "hasp", "fmm", "rtd"]
DA_PROCESSES = ("da", "ruc")


def edam_members(day: date) -> list[str]:
    """The EDAM balancing areas on an operating day (`edam.member.<BAA>`); empty before the EDAM go-live."""
    r = reader()
    return [k.rsplit(".", 1)[1] for k in r.on(r.under("edam.member."), day)]


def weim_members(day: date) -> list[str]:
    """The WEIM entity BAAs on an operating day (`weim.member.<BAA>`), without CAISO itself."""
    r = reader()
    if not r.on(["weim.market.start"], day):
        return []
    return [k.rsplit(".", 1)[1] for k in r.on(r.under("weim.member."), day)]


def market_area(day: date, process: Process) -> list[str]:
    """The BAAs of the Market Area for a process on a day: the EDAM area in the day-ahead (IFM, RUC), the WEIM area
    (CAISO, the WEIM entities and the EDAM BAAs) in real time (`interchange.market_area`), CAISO first."""
    from chatlmp_markets import active_areas

    from ..market import MARKET

    reader(day).key("interchange.market_area")
    return list(active_areas(MARKET, reader().t, day, process))


def priced_in_dam(area: str, day: date) -> bool:
    """Whether an area's nodes carry a day-ahead price. WEIM-only nodes are published at $0 in the DAM files."""
    return area in market_area(day, "da")


def transfer_links(limits) -> list:
    """The Market's links from a published transfer-limit table (TSR pairs between BAAs, per interval).

    Needs: a reader of `ENE_EIM_TRANSFER_LIMITS[_TIE]` (and the EDAM transfer reports), and the clearing core's link variables
    with per-interval limits. A link's limits are series keys, so `Link.limit_ab` names the published series."""
    raise NeedsEngine("interchange.transfer_links", "F3 (areas and links) and a transfer-limit reader",
                      "TSR pairs and their scheduling limits are published per interval, not as a catalogue")
