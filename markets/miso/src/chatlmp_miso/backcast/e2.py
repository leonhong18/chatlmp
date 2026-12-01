"""Rung E2 for MISO: a regional (North, Central, South) copper plate of the masked offers, with the RDT (the shared
method is `chatlmp_markets.backcast.e2`).

**The plate.** Each region is one node with its fixed demand. North and Central are joined freely. Central and South
are joined by the RDT at its limits (`rdt.limit.*`), which is the whole Sub-Regional Power Balance Constraint on a
regional plate: North/Central's net injection is exactly the flow on that link. Supply is the masked stack, its
commitment inferred from the published aggregates (`E2Model`, variant `inferred`; `all_on` is the crude control).

**Areas come only from the published region.** An offer's region is the file's own North, Central or South; a blank
one (storage) is spread by the public fleet's shares, or pools the regions. A masked code is never placed.

**Local only.** E2 compares with the MEC in the user's own MISO files, on the user's machine: it is report-only, never
part of a verification label, and its results are not for publication (MISO's terms rule out a published price
comparison; `ladder.py`).

**What it is reported against.** The ex-ante MEC only (`ladder.SCORING_SOURCE`): ex-post prices come from the ELMP
pricing run and would be a different problem, so `published_mec` refuses them. On the plate each region has its own
price, so the published side is built the same way: `rdt.regional_prices` (MEC and the published RDT shadow prices,
with the load shares standing in for the reference's weights, an inference for a real day). Where the RDT does
not bind every region's price is MEC.

**Hour classes** come from published facts only (`MisoHourClassifier`): `flagged` for a known-bad day or an hour with an
ELMP effect (ex-post MEC away from ex-ante MEC by more than `ladder.ELMP_FLAG_USD`); `scarcity` when a penalty priced a
constraint or MEC reaches the lowest ORDC step in force.

**Missing inputs are never read as zero** (the shared rule, `E2Hour.missing`). An hour is not cleared, and its row says
what it lacks, when: no `da_pbc` report is filed for the day (the RDT's dual would read as 0 and the published regional
prices as MEC); no `da_bc` report is filed (every hour would class as uncongested); no ex-post file is filed, or it has
no price for the hour (an ELMP hour could not be flagged and would be scored); or the day's offers would be pooled (a
blank region and no `fleet.csv`) in an hour the RDT bound (the pool has no RDT). With both reports filed, an hour with
no RDT row is one the RDT did not bind. The stamp (`inputs_key`) holds every one of those files by content, so filing
one later re-clears the day.

**Reserves are not cleared here.** The requirements are not public (`market.SERIES`: "source file not yet
identified") and the masked reserve offers have no parser, so `products` is empty and no reserve MCP is scored.
"""
from __future__ import annotations

import datetime as dt
import math
from collections.abc import Callable
from dataclasses import InitVar, dataclass

from chatlmp.agent.errors import AgentError
from chatlmp_markets.backcast import E2Hour, E2Model, E2Options, HourClassifier
from chatlmp_markets.backcast.masked import MaskedError, SupplyMap
from chatlmp_markets.backcast.stamps import content_hash
from chatlmp_markets.clearing import AreaSpec, LinkSpec

from ..data._time import day_of, he_end
from ..rules import rdt, schedules
from ..tables import Unresolved, starts, value
from . import ladder as L
from . import masked as M
from .data import MisoData, rdt_key

AREAS = ("north", "central", "south")
REGIONS = {"North": "north", "Central": "central", "South": "south"}  # the file's region -> the plate's area
FREE_MW = 1e6  # North-Central have no published limit between them
HOURS = tuple(range(1, 25))  # EST: every day has HE 1..24
RULE_START = starts("time.base")[0]  # as market.RULE_START: the first day the rule tables answer for
EXPOST_SOURCE = "da_expost_lmp"  # the ELMP pricing run's prices: they decide the flagged hours, never a score


def scarcity_price(day: dt.date) -> float | None:
    """The lowest positive step of the ORDC in force on `day`, or None when the tables have no curve for the day."""
    try:
        steps = [p for _, p in schedules.ordc(day).points if p > 0]
    except Unresolved:
        return None
    return float(min(steps)) if steps else None


@dataclass(frozen=True)
class ElmpFlag:
    """The hour-level ELMP flag as the stamp sees it: its threshold and the file it reads (`threshold` and `source`
    are the stamp's view; the day's ex-post file itself is in `MisoE2Source.inputs_key`, by content). `lookup` is
    the source's reader of that file, kept off the stamp."""

    threshold: float
    source: str
    lookup: InitVar[Callable[[dt.datetime], bool] | None] = None

    def __post_init__(self, lookup):
        object.__setattr__(self, "_lookup", lookup)

    def __call__(self, interval_end: dt.datetime) -> bool:
        return bool(self._lookup is not None and self._lookup(interval_end))


@dataclass(frozen=True)
class MisoHourClassifier(HourClassifier):
    """The shared classifier, with an hour-level flag and a dated scarcity price (module docstring)."""

    flag: ElmpFlag | None = None

    def classify(self, interval_end, *, binding=0, energy=None, penalty_priced=False):
        if self.flag is not None and self.flag(interval_end):
            return "flagged"
        floor = scarcity_price(day_of(interval_end))
        if floor is not None and energy is not None and math.isfinite(energy) and energy >= floor:
            penalty_priced = True
        return super().classify(interval_end, binding=binding, energy=energy, penalty_priced=penalty_priced)


def _package(day: dt.date, read, *args):
    """A masked-supply table, read. A damaged one is an `unavailable` refusal naming it (as a damaged filed report is,
    `data._parse`), never an error blaming the caller's flags."""
    try:
        return read(*args)
    except (MaskedError, KeyError, ValueError) as e:
        raise AgentError("unavailable", f"market 'miso': the masked-supply package for {day} cannot be read: {e}",
                         "correct the package's tables (backcast/masked.py lists their columns) and run again",
                         {"market": "miso", "day": day.isoformat()}) from None


class MisoE2Source:
    """MISO's inputs to the shared E2 rung (`E2Source`). It reads a `MisoData`, and holds nothing but that and a
    per-day memory of what it has read."""

    market = "miso"
    areas = AREAS
    products: tuple[str, ...] = ()

    def __init__(self, data: MisoData):
        self.data = data
        self._day: dict[dt.date, dict] = {}

    # -- the protocol ------------------------------------------------------------------------------------------------
    def engine_sources(self):
        # `E2Model.engine_sources` derives the rest: every module this one reaches by import and the parameter tables.
        # Nothing this rung reads lies outside them, so there is nothing to add.
        return {}

    def days(self) -> list[dt.date]:
        priced = set(self.data.price_days())
        return [d for d in M.days(self.data.masked_root()) if d in priced]

    def hours(self, day):
        # before the rule rows start (most on 2024-09-30) the RDT limits and VOLL have no value: nothing to clear
        return list(HOURS) if day >= RULE_START else []

    def inputs_key(self, day):
        """Every per-day file a row depends on, by content: the package, the scored prices, the ex-post prices (they
        decide the ELMP-flagged hours) and both constraint reports (the RDT's dual and the hour classes). Filing or
        correcting any of them re-clears the day."""
        pkg = M.package_id(self.data.masked_root(), day)
        if pkg is None or day not in set(self.data.price_days()):
            return None

        def by_content(what):
            return [(p.name, content_hash(p)) for p in self.data.files(what, day)]

        return {"package": pkg, "prices": by_content("prices"), "expost": by_content(f"prices:{EXPOST_SOURCE}"),
                "constraints": by_content("constraints")}

    def masked(self, day):
        return _package(day, M.read_stack, self.data.masked_root(), day)

    def aggregates(self, day):
        pub = _package(day, M.read_aggregates, self.data.masked_root(), day)
        pub = pub.assign(area=pub["area"].map(lambda a: REGIONS.get(a, a)))
        return pub

    def placement(self, day):
        return _package(day, M.read_placement, self.data.masked_root(), day, self.areas)

    def areas_of(self):
        return dict(REGIONS)

    # -- reading a day -----------------------------------------------------------------------------------------------
    def published_mec(self, day: dt.date, source: str = L.SCORING_SOURCE) -> dict:
        """{hour-end UTC: MEC}. Ex-post prices are refused: an ex-ante back-cast is never scored against them."""
        if source in L.EX_POST_SOURCES:
            raise ValueError(f"E2 back-casts the dispatch run and is scored against {L.SCORING_SOURCE}; {source} is an "
                             "ex-post ELMP price and must not be scored against an ex-ante back-cast")
        frame = self.data.price_frame(day, source)
        if frame is None:
            raise Unresolved(f"miso E2: no {source} file on {day}")
        return self._mec(frame)

    @staticmethod
    def _mec(frame) -> dict:
        g = frame.groupby("interval_end")["MEC"]
        return {t.to_pydatetime(): float((lo + hi) / 2) for t, lo, hi in zip(g.min().index, g.min(), g.max())}

    def _read(self, day: dt.date) -> dict:
        if day in self._day:
            return self._day[day]
        cons = self.data.constraint_frame(day)
        mu = {}  # (hour end, published RDT name) -> canonical mu
        binding: dict = {}
        priced: dict = {}
        if cons is not None:
            for r in cons.itertuples(index=False):
                t = r.interval_end.to_pydatetime()
                binding[t] = binding.get(t, 0) + 1
                priced[t] = priced.get(t, False) or bool(r.penalty_priced)
                if r.kind == "power_balance":  # the RDT's posted sign is unverified: read its magnitude, as miso.rdt
                    mu[(t, rdt_key(r.name))] = mu.get((t, rdt_key(r.name)), 0.0) + abs(float(r.shadow_price))
        # What the day lacks, for every hour: never cleared as if the input were zero or present (module docstring,
        # "Missing inputs").
        lacking = []
        absent = self.data.missing_constraint_reports(day)
        if "da_pbc" in absent:
            lacking.append("constraints: no da_pbc report is filed for the day, so the RDT's dual (and the published "
                           "regional prices built from it) is unknown")
        if "da_bc" in absent:
            lacking.append("constraints: no da_bc report is filed for the day, so which hours were congested (the hour "
                           "classes) is unknown")
        expost = self.data.price_frame(day, EXPOST_SOURCE)
        flagged: set = set()
        ante = self.published_mec(day)
        unflaggable: set = set()
        if expost is None:
            lacking.append(f"expost: no {EXPOST_SOURCE} file is filed for the day, so the hours with an ELMP effect "
                           "cannot be flagged (they are never scored)")
        else:
            post = self._mec(expost)
            flagged = {t for t, v in ante.items() if t in post and abs(post[t] - v) > L.ELMP_FLAG_USD}
            unflaggable = {t for t in ante if t not in post}
        pub = self.aggregates(day)
        demand = {(int(r.hour), r.area): float(r.demand) for r in pub.itertuples(index=False)}
        stack = self.masked(day)
        pooled = SupplyMap.of(self.areas, self.placement(day), stack, self.areas_of()).pooled
        blank = len({o.code for o in stack.offers if o.area is None}) if pooled else 0
        out = {"mec": ante, "mu": mu, "binding": binding, "priced": priced, "flagged": flagged, "demand": demand,
               "lacking": tuple(lacking), "unflaggable": unflaggable, "pooled": pooled, "blank": blank}
        self._day[day] = out
        return out

    def elmp_flagged(self, interval_end: dt.datetime) -> bool:
        return interval_end in self._read(day_of(interval_end))["flagged"]

    def hour(self, day: dt.date, hour: int) -> E2Hour:
        d = self._read(day)
        end = he_end(day, hour)
        demand = {a: d["demand"].get((hour, a)) for a in AREAS}  # absent: `missing_inputs` names it
        lim = rdt.limits(day)
        names = lim.names
        mec = d["mec"].get(end, math.nan)
        missing = list(d["lacking"])
        if end in d["unflaggable"]:
            missing.append(f"expost: no {EXPOST_SOURCE} price for HE{hour}, so its ELMP effect cannot be flagged")
        # With both reports filed, an RDT with no row in an hour did not bind there: its dual is 0 as published.
        ns, sn = d["mu"].get((end, names[0]), 0.0), d["mu"].get((end, names[1]), 0.0)
        if d["pooled"] and (ns or sn):
            missing.append(f"placement: {d['blank']} offer code(s) publish no region and the package has no fleet.csv, "
                           "so the regions are pooled and the RDT, which bound in this hour, cannot bind")
        known = all(v is not None and math.isfinite(v) for v in demand.values())
        sides = rdt.regional_prices(mec, ns, sn, rdt.weights_of(demand)) if math.isfinite(mec) and known else {}
        cap = float(value("voll.pricing", day))
        links = (LinkSpec("north_central", "ac_transfer", "north", "central", FREE_MW, FREE_MW),
                 LinkSpec("rdt", "ac_transfer", "central", "south", lim.north_to_south_mw, lim.south_to_north_mw))
        published = {"north": sides.get(rdt.FROM, math.nan), "central": sides.get(rdt.FROM, math.nan),
                     "south": sides.get(rdt.TO, math.nan)}
        return E2Hour(hour, end, tuple(AreaSpec(a, price_cap=cap) for a in AREAS),
                      {a: v for a, v in demand.items() if v is not None}, links=links,
                      published_lambda=published, binding=d["binding"].get(end, 0),
                      penalty_priced=d["priced"].get(end, False), missing=tuple(dict.fromkeys(missing)))


INFERRED_INPUTS = ("unit commitment, from the published aggregates (variant `inferred`)",
                   "the region of a masked offer the file leaves blank, from public fleet shares (or the regions pooled)",
                   "the published side's regional prices: load shares stand in for the reference's unpublished weights",
                   "the RDT's dual: the magnitude of the posted shadow price (MISO posts -mu; the sign on RDT rows is "
                   "unverified, so a positive post is read the same way, as miso.rdt reads it, and the constraint read "
                   "notes the hour)")


def model(data: MisoData, **options) -> E2Model:
    """MISO's E2 rung as a `chatlmp_markets.backcast.HourModel` (`Harness`, `markets.backcast`)."""
    source = MisoE2Source(data)
    flag = ElmpFlag(L.ELMP_FLAG_USD, EXPOST_SOURCE, source.elmp_flagged)
    classifier = MisoHourClassifier(base=L.BASE, flagged=L.FLAGGED_WINDOWS, flag=flag)
    out = E2Model(source, variants=options.get("variants"), classifier=classifier)
    out.inferred_inputs = INFERRED_INPUTS  # what markets.backcast names in provenance.inferred
    return out


__all__ = ["AREAS", "EXPOST_SOURCE", "ElmpFlag", "FREE_MW", "HOURS", "MisoE2Source", "MisoHourClassifier", "REGIONS",
           "model", "scarcity_price"]
