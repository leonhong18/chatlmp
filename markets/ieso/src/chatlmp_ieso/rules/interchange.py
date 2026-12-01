"""Radial intertie zones, their limits, the NISL and the intertie congestion price (features F3, F11, F22).

Sources: MR Ch.7 s.3A.1.4 (each intertie meter feeds an isolated intertie zone over one line; limits net out loop
flows; NISL is the hour-to-hour net interchange change limit), s.4.2.1 (NISL may be disregarded for hour 1),
App. 7.5 s.23.3.2 (ExtLMP = IntLMP + ICP, ICP = PExtCong + PNISL), App. 7.6 s.4.2.10 and s.11.3.2 (real time fixes
intertie schedules and carries pre-dispatch's ICP); MM 4.4 (transmission rights settle on the DA external
congestion only). Rows `interchange.*`.

- **Zones** are read from the intertie pricing locations of your own `DAHourlyIntertieLMP` file (`zones(locations)`;
  the tables hold no location list): `<REGION>.<STATION>_<ZONE>`, with or without the file's `:LMP` suffix (invented
  example: `XA.ALPHAPORT_XASI`). Each zone is an `Area`; its own proxy location (the one whose region is the zone's
  first two letters) is its reference, the first in name order when several are, else the zone's first location.
  Wheel-through proxies (a location whose region is another zone's) sit in the zone named by their suffix.
- **Links** join Ontario to each zone (`radial_intertie`). `limit_ab` is the export (Ontario to zone) and `limit_ba`
  the import limit, each `builder:ieso.interchange.limit.<stem>.<export|import>` (`builders`), where the stem is the
  zone's own name in lower case (`xasi`).
- **Operative limits** are the hourly scheduling limits IESO publishes in DAIntertieSchedLimits2 (and its RT
  companion), read from your own files and given to a resolve as `hourly`, keyed by stem (`xasi.export`) or by the
  report's own zone names (`<ZONE>X` export, `<ZONE>N` import), mapped in one place (`stem_hourly`), which refuses a
  key that names no link. The tables hold no limit values (they are published data, not rules), so a limit with no
  hourly value is `MissingLimit`: a what-if gives the hourly limits from your file or states the one it assumes.
- **The NISL** is one `InjectionRow(kind="nisl", delta=True)` over every intertie (`market.py`). The table holds only its
  normal setting, plus or minus 700 MW (`interchange.nisl_limit`), which the IESO may change hour by hour, so a what-if
  study states the value it assumes (`limit_resolve(nisl=)`); 700 is the reference.

`add_interties` puts it all on a clearing problem: each zone an area and a node, the links, the NISL row. Prices:
`chatlmp_markets.clearing.intertie_split` (ExtLMP = IntLMP + external congestion + NISL price).
"""
from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, replace
from datetime import date, datetime

from chatlmp_markets import Resolver, parse_ref
from chatlmp_markets.clearing import AreaSpec, Node, injection_rows_from_market, links_from_market
from chatlmp_markets.timeline import operating_day

BUILDER = "ieso.interchange.limit."
NISL_KEY = "interchange.nisl_limit"
INTERCONNECTION = {"PQ": "quebec"}  # by the zone's region prefix; every other neighbour is the Eastern interconnection
SEASONS = ("summer", "winter")


@dataclass(frozen=True)
class Zone:
    id: str  # e.g. PQBE
    interconnection: str
    reference: str  # the zone's own proxy pricing location
    locations: tuple[str, ...]  # every intertie pricing location in the zone


def location_name(loc: str) -> str:
    """An intertie pricing location without the file's component suffix (`XA.ALPHAPORT_XASI:LMP` -> `XA.ALPHAPORT_XASI`)."""
    return str(loc).strip().split(":", 1)[0]


def zones(locations: Iterable[str]) -> tuple[Zone, ...]:
    """The intertie zones of these intertie pricing locations (read from your own `DAHourlyIntertieLMP` file), in name
    order. A name that is not `<REGION>.<STATION>_<ZONE>` raises `ValueError` naming it."""
    by: dict[str, set[str]] = {}
    for raw in locations:
        loc = location_name(raw)
        head, _, zone = loc.rpartition("_")
        if not head or "." not in head or not zone:
            raise ValueError(f"intertie pricing location {raw!r} is not <REGION>.<STATION>_<ZONE>")
        by.setdefault(zone, set()).add(loc)
    out = []
    for z in sorted(by):
        locs = sorted(by[z])
        own = [loc for loc in locs if loc.split(".", 1)[0] == z[:2]]
        out.append(Zone(z, INTERCONNECTION.get(z[:2], "east"), (own or locs)[0], tuple(locs)))
    return tuple(out)


def stem_of(zone_id: str) -> str:
    """The direction stem of a zone's link limits: its own name in lower case (`XASI` -> `xasi`), never its region's,
    which two zones of one region would share, so one hourly limit would bound both."""
    return zone_id.lower()


def link_limit_refs(zone: Zone) -> tuple[str, str]:
    """(export, import) references of a zone's link."""
    stem = stem_of(zone.id)
    return f"builder:{BUILDER}{stem}.export", f"builder:{BUILDER}{stem}.import"


REPORT_DIRECTION = {"N": "import", "X": "export"}  # DAIntertieSchedLimits2 zone names: <ZONE>N (import), <ZONE>X (export)


def stem_hourly(market, table, day: date, hourly: Mapping[str, float] | None) -> dict[str, float] | None:
    """The hourly limits keyed by direction stem (`xasi.export`), from a mapping keyed by stem or by the published
    report's zone names (`XASIX` export, `XASIN` import), mapped here and only here: a zone's stem is its own name in
    lower case (`stem_of`), as its link carries it. A key that names no link of this Market (a mistyped name; a report
    row with no link of its own, such as a joint limit over several zones or a zone with no pricing location:
    `published_hourly` leaves those out, with why) is refused; so is one stem given twice with different values."""
    if hourly is None:
        return None
    known = {parse_ref(t).name[len(BUILDER):] for x in market.links for t in (x.limit_ab, x.limit_ba)}
    stems = {z: stem_of(z) for z in {x.b for x in market.links}}
    out: dict[str, float] = {}
    bad: list[str] = []
    for key, v in hourly.items():
        stem = key if key in known else None
        if stem is None and key[:-1] in stems and key[-1:] in REPORT_DIRECTION:
            stem = f"{stems[key[:-1]]}.{REPORT_DIRECTION[key[-1]]}"
        if stem is None or stem not in known:
            bad.append(key)
            continue
        if stem in out and out[stem] != float(v):
            raise ValueError(f"hourly limit {stem!r} given twice with different values ({out[stem]} and {v}; key {key!r})")
        out[stem] = float(v)
    if bad:
        raise ValueError(f"hourly limits {sorted(bad)} name no link of this Market on {day}: give a direction stem "
                         f"({', '.join(sorted(known)[:4])}, ...) or a DAIntertieSchedLimits2 zone name of one of its "
                         "links; published_hourly builds the mapping from the report and says what it leaves out")
    return out


def published_hourly(market, records, hour_ending: int) -> tuple[dict[str, float], dict[str, str]]:
    """One hour of the published DAIntertieSchedLimits2 (`data.system.intertie_limits` records) as `hourly` for a
    what-if: ({report zone name: MW magnitude} for every zone of a link of `market`}, {zone name: why it is left out}).
    A row with no link of its own (a joint limit such as `XASI+XBSIN`, which bounds two links together; a zone with no
    pricing location) is left out and named, never applied to some other link or dropped unsaid."""
    from ..data.files import delivery_hour

    links = {x.b for x in market.links}
    out, left = {}, {}
    for r in records:
        if delivery_hour(r.interval_end)[1] != hour_ending:
            continue
        zone, direction = r.zone[:-1], r.zone[-1:]
        if direction not in REPORT_DIRECTION:
            left[r.zone] = "not a <ZONE>N or <ZONE>X row"
        elif zone in links:
            out[r.zone] = abs(float(r.mw))
        elif "+" in zone:
            left[r.zone] = "a joint limit over several links, which no single link of this Market can carry"
        else:
            left[r.zone] = "no link of this Market (the zone has no intertie pricing location)"
    return out, left


class MissingLimit(KeyError):
    """A link limit no hourly value gives (params/KEYS.md "Gaps": the tables hold no published limit)."""


def limit_of(table, day: date, stem: str, *, hourly: Mapping[str, float] | None = None,
             season: str | None = None) -> float:
    """The operative limit of a direction stem such as `xasi.export` (module docstring): the hourly value given, else a
    nominal key if a table ever holds one, else `MissingLimit`."""
    if hourly is not None and stem in hourly:
        return float(hourly[stem])
    v = nominal_limit(table, f"interchange.limit.{stem}", day, season)
    if v is None:
        raise MissingLimit(f"intertie limit {stem!r} on {day}: no hourly value given. The parameter tables hold no "
                           "published limit: give the hourly limits from your own DAIntertieSchedLimits2 file "
                           "(hourly=, see published_hourly) or state the limit you assume")
    return v


def builders(market) -> dict:
    """The `Resolver` builders of every link limit reference in `market`."""
    def one(stem: str):
        def build(table, day, **kw):
            return limit_of(table, day, stem, **kw)
        return build
    names = {parse_ref(t).name for x in market.links for t in (x.limit_ab, x.limit_ba)}
    return {n: one(n[len(BUILDER):]) for n in names}


def limit_resolve(market, table, *, hourly: Mapping[str, float] | None = None, season: str | None = None,
                  nisl: float | None = None, whole=None):
    """`resolve(text, interval_end)` for `links_from_market` and `injection_rows_from_market`: limits through the
    builders, and the NISL, whose value only a what-if study can assume. `hourly` is keyed by stem or by the published
    report's zone names (`stem_hourly`, checked against the links of `whole`, default `market`)."""
    res = Resolver(table, builders=builders(market))
    by_day: dict[date, dict[str, float] | None] = {}

    def at(text: str, interval_end: datetime):
        if text == NISL_KEY:
            if nisl is None:
                raise MissingLimit(f"the NISL value in force is open ({NISL_KEY} holds only the normal setting, which the IESO may "
                               "change); a what-if study must assume one: pass nisl=")
            return float(nisl)
        day = operating_day(interval_end, "EST")
        if day not in by_day:
            by_day[day] = stem_hourly(whole if whole is not None else market, table, day, hourly)
        return res.value(text, day, hourly=by_day[day], season=season)

    return at


def add_interties(problem, market, table, interval_end: datetime, ont_node: str, *, zones=None,
                  prior: Mapping[str, float] | None = None, hourly: Mapping[str, float] | None = None,
                  season: str | None = None, nisl: float | None = None, nisl_row: bool = True) -> dict[str, str]:
    """Add the intertie zones to a clearing problem: each zone an area with one node named for it, a link from
    `ont_node` (flow positive for an export) and, with `nisl_row`, the system NISL row over the links, a change from
    `prior` flows. `zones` limits it to some zones. Import and export transactions are the caller's offers and bids at
    the zone nodes. Returns {zone: link id}.

    The NISL row bounds the change from the hour before, so it needs `prior`: with none it is refused rather than read
    as 0 MW, which would hold net interchange to the NISL absolute. Where the NISL does not apply (`nisl_applies`, DAM
    hour 1), pass `nisl_row=False`."""
    wanted = set(zones) if zones is not None else {x.b for x in market.links}
    links = tuple(x for x in market.links if x.b in wanted)
    if {x.b for x in links} != wanted:
        raise ValueError(f"unknown intertie zones: {sorted(wanted - {x.b for x in links})}")
    rows = tuple(replace(g, links={k: v for k, v in g.links.items() if k in {x.id for x in links}})
                 for g in market.injection_rows)
    view = replace(market, links=links, injection_rows=rows)
    at = limit_resolve(view, table, hourly=hourly, season=season, nisl=nisl, whole=market)
    specs, extra = links_from_market(view, table, interval_end, "EST", attach={x.id: (ont_node, None) for x in links},
                                     resolve=at)
    if extra:
        raise ValueError("a link still names a NISL key: the NISL is the market's InjectionRow, never both")
    built = []
    if nisl_row:
        built = injection_rows_from_market(view, table, interval_end, "EST", prior=prior, resolve=at)
        if prior is None:
            raise ValueError("the NISL row bounds the change of net interchange from the hour before: give that hour's "
                             "link flows as prior=, or nisl_row=False where the NISL does not apply "
                             "(interchange.nisl_applies: DAM hour 1)")
        unpriored = missing_prior(built, prior)
        if unpriored:
            raise ValueError(f"the NISL row's prior= has no flow for {unpriored}: a link left out would be read as 0 MW; "
                             "give the hour before's flow on every link")
    for x in links:  # the problem changes only once every input is known
        problem.add_area(AreaSpec(x.b))
        problem.add_node(Node(x.b, x.b))
    for spec in specs:
        problem.add_link(spec)
    problem.add_rows(built)
    return {x.b: x.id for x in links}


def missing_prior(rows, prior: Mapping[str, float] | None) -> list[str]:
    """The links of the NISL rows among `rows` (`kind="aggregate"`, `component="nisl"`) that `prior` gives no flow
    for, sorted: the shared engine would read each as 0 MW."""
    have = set(prior or {})
    return sorted({lid for r in rows if getattr(r, "component", None) == "nisl" for lid in r.links} - have)


def limit_keys(stem: str, table) -> dict[str, str]:
    """{"all" | "summer" | "winter": key} of the nominal limit keys under a direction stem that exist in `table`."""
    return {s: f"{stem}.{s}" for s in ("all", *SEASONS) if f"{stem}.{s}" in table}


def nominal_limit(table, stem: str, day: date, season: str | None = None) -> float | None:
    """A nominal limit (MW) under a direction stem on `day`: its `.all` key, else its `season` key. None when the
    tables hold no such key or no value on `day`, which is always the case in this package: published limits are read
    from your own files, never copied into the tables. The season, if a key needs one, is passed explicitly."""
    from chatlmp_markets.params import MissingParam

    keys = limit_keys(stem, table)
    key = keys.get("all") or (keys.get(season) if season else None)
    if key is None:
        return None
    try:
        return float(table.value(key, day))
    except MissingParam:
        return None


def icp(ext_congestion: float, nisl: float) -> float:
    """The intertie congestion price ICP = PExtCong + PNISL (`interchange.icp_formula`)."""
    return ext_congestion + nisl


def nisl_applies(table, day: date, dam_hour_ending: int) -> bool:
    """Whether the NISL row binds a DAM hour: IESO may disregard it for hour 1 (`interchange.nisl_hour1_exempt`)."""
    return not (dam_hour_ending == 1 and bool(table.value("interchange.nisl_hour1_exempt", day)))
