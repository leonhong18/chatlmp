"""`IesoData`: IESO-format report files as the shared ops and the back-cast harness see them.

The files live under the files folder, `$CHATLMP_IESO_FILES` when set, else `$CHATLMP_DATA/ieso/files/`
(`imports.files_root`; any folder works: searched recursively, by IESO's own file names). You download the reports
yourself and copy them in with `chatlmp ieso import --files PATH`. Nothing here fetches. The highest version of a file wins; real-time shadow prices merge every version,
because each holds one hour (`constraints.merge_versions`). With no folder or no files, every member says the market
has no such data, so the ops refuse and the real-data tests skip with their reason.

A file that cannot be parsed strictly refuses that day (exit 4, `unavailable`) with the adapter's message: a broken
recording must not score as data, and must not stop the other days. What is readable but incomplete travels with the
read as a `Read` (`issues` in the generic ops' results): a real-time day with hours or versions still missing.

**Sources.** The ladder lists three price sources, day-ahead the default. `price_days`, `prices` and `constraints` answer
for each one: real-time prices have real-time constraints, and an intertie row's congestion has no list of its own
(`constraints` gives none, with the reason in `no_data_reason`).

**What the generic ops say about IESO** comes from `notes` and `next_steps` (`notes.OP_STATEMENTS`, `notes.NEXT_STEPS`),
and a refusal's reason from `no_data_reason`.

Rung E2 (a fundamental reference-price model, never a re-clear of offers) needs what IESO does not publish, filed in
`$CHATLMP_IESO_FUNDAMENTAL` (`backcast.inputs`), and keeps its modelled hours in `results_root()`.

The folder is read again when it is older than `RESCAN_S`, so a long-lived MCP server or API process sees files
imported after it started. A file that disappears between the scan and the read refuses like a broken one. There is no
archive (`archive()` gives none): this package never downloads. `terms()` names IESO's terms code
(`reports.TERMS_CODE`) for everything read from your files, and none for the parameter tables.

**Invented data.** A world of invented files carries the shared mark, a `SYNTHETIC` file at the root of the files folder
(`chatlmp_markets.data.SYNTHETIC_FILE`), which `synthetic_mark` reads.
"""
from __future__ import annotations

import datetime as dt
import os
import time
from collections.abc import Sequence
from functools import lru_cache
from pathlib import Path

import pandas as pd
from chatlmp.agent.errors import AgentError
from chatlmp_markets.data import TABLES, MarketData, Read, archive_mark
from chatlmp_markets.model import derive_columns

from .. import PARAMS
from ..backcast.ladder import REFUSAL
from ..notes import NEXT_STEPS, OP_STATEMENTS, STATEMENTS
from ..reports import ATTRIBUTION, FILES_ENV, TERMS_CODE
from . import constraints as C
from . import prices as P
from . import system as S
from .files import ParseError, parse_name
from .imports import files_root

FUNDAMENTAL_ENV = "CHATLMP_IESO_FUNDAMENTAL"
NODES_ENV = "CHATLMP_IESO_NODES"
RESCAN_S = 1.0  # how stale the folder listing may be, in seconds
ONT = "ONT"
_EST = dt.timezone(dt.timedelta(hours=-5))
ENERGY = {"da_lmp": "DAHourlyEnergyLMP", "rt_lmp": "RealtimeEnergyLMP"}
INTERTIE = "da_intertie_lmp"
DEFAULT_SOURCE = "da_lmp"
PRICE_REPORTS = {**ENERGY, INTERTIE: "DAHourlyIntertieLMP"}
DA_CONSTRAINTS, RT_CONSTRAINTS = "DAConstrShadowPrices", "RealtimeConstrShadowPrices"
HOURS = range(1, 25)
SECOND = dt.timedelta(seconds=1)
OFFER_LAG = STATEMENTS["offer_lag"]


def own_root() -> Path:
    """`$CHATLMP_DATA/ieso/`: everything this package keeps by default (files, back-cast results, node registry), never
    `$CHATLMP_DATA/markets/ieso/`, which `chatlmp markets fetch ieso` replaces whole. Read when called."""
    from chatlmp import config

    return Path(config.DATA) / "ieso"


def nodes_out() -> Path:
    """Where `python -m chatlmp_ieso.nodes.run` writes by default (`--out`): `$CHATLMP_DATA/ieso/nodes/`."""
    return own_root() / "nodes"


def nodes_default() -> Path:
    """Where `IesoData.nodes_dir` looks for the node registry when `$CHATLMP_IESO_NODES` is unset: the `registry/`
    folder of `nodes_out()`."""
    return nodes_out() / "registry"


def market_on(day: dt.date, data: "IesoData | None" = None):
    """The Market in force on a day (the plug-in's `MARKET_ON`), built once per day and files. A day before the renewed
    market raises `chatlmp_markets.registry.NotDefinedOn` naming its start, before the tables are read for the day, so
    the `markets.*` ops answer `unavailable`, "ask for a day from <start>", never an internal error. Its intertie zones
    and reference row come from the files `data` reads (default: the files folder)."""
    from ..market import not_defined_on

    early = not_defined_on(day, market_table())
    if early is not None:
        raise early
    return _built(day, intertie_locations(day, data), reference_location(day, data))


def _nearest(d: "IesoData", report: str, day: dt.date) -> Path | None:
    """The newest file of `report` for `day` or before it, else the oldest after it (None when there is none)."""
    days = d.report_days(report)
    if not days:
        return None
    before = [x for x in days if x <= day]
    return d._latest(report, before[-1] if before else days[0])


def reference_location(day: dt.date, data: "IesoData | None" = None) -> str | None:
    """The reference row's label in your own day-ahead energy file (`_nearest` to `day`), found by its published suffix
    (`prices.REFERENCE_MARK`), never by a station's name; None when the files folder holds no such file or row, and
    the Market then names `prices.REFERENCE_PLACEHOLDER`, an invented label."""
    d = data if data is not None else IesoData()
    path = _nearest(d, ENERGY["da_lmp"], day)
    if path is None:
        return None
    try:
        from .files import read_text

        return P.reference_label(read_text(path))
    except (ParseError, OSError):
        return None  # a broken file refuses where its prices are read


def intertie_locations(day: dt.date, data: "IesoData | None" = None) -> tuple[str, ...] | None:
    """The intertie pricing locations of your own day-ahead intertie file: the one of `day`, else the newest before
    it, else the oldest after it; None when the files folder holds none. The package ships no location list, so the
    Market's intertie zones come from your files, or the Market has none."""
    d = data if data is not None else IesoData()
    days = d.report_days(PRICE_REPORTS[INTERTIE])
    if not days:
        return None
    before = [x for x in days if x <= day]
    pick = before[-1] if before else days[0]
    path = d._latest(PRICE_REPORTS[INTERTIE], pick)
    if path is None:
        return None
    try:
        records = P.intertie_lmp(path).records
    except (ParseError, OSError):
        return None  # a broken file refuses where its prices are read; the Market is built without its zones
    return tuple(sorted({r.location for r in records}))


@lru_cache(maxsize=32)
def _built(day: dt.date, interties: tuple[str, ...] | None = None, reference: str | None = None):
    from ..market import build

    return build(day, interties=interties, reference=reference)


@lru_cache(maxsize=1)
def market_table():
    """The IESO parameter table."""
    from ..market import table

    return table()


def e2_classifier(day: dt.date):
    """Rung E2's hour classes on a day."""
    from chatlmp_markets.backcast import HourClassifier

    return HourClassifier.from_config(next(r for r in market_on(day).ladder if r.id == "E2").config["classifier"])


def _zone_of(location: str) -> str:
    """The intertie zone in a location such as the invented `XA.ALPHAPORT_XASI:LMP` (`<REGION>.<STATION>_<ZONE>`)."""
    return location.split(":", 1)[0].rpartition("_")[2]


def gate_note() -> str:
    """How files get into the folder, appended to a "no file" reason."""
    return (f" (you download IESO's public reports yourself and copy them in with `chatlmp ieso import --files PATH`; "
            f"the files folder is {files_root()})")


def _mtime(p: Path) -> int:
    try:
        return p.stat().st_mtime_ns
    except OSError:
        return -1


def _stamps(paths) -> list[tuple[str, int, int]]:
    """(name, size, mtime_ns) of each file, sorted; a file gone since the listing is left out."""
    out = []
    for p in paths:
        try:
            st = p.stat()
        except OSError:
            continue
        out.append((p.name, st.st_size, st.st_mtime_ns))
    return sorted(out)


class IesoData(MarketData):
    """The market's data (module docstring). `root` overrides the environment variable (tests)."""

    def __init__(self, root: Path | str | None = None, *, fundamental: Path | str | None = None,
                 results: Path | str | None = None):
        self.root = Path(root) if root is not None else files_root()
        folder = fundamental if fundamental is not None else os.environ.get(FUNDAMENTAL_ENV)
        self.fundamental = Path(folder) if folder else None
        self._results = Path(results) if results is not None else None
        self._scanned: tuple[float, dict] | None = None

    @property
    def _index(self) -> dict[tuple[str, dt.date | None, int | None], dict[int, Path]]:
        """{(report, day or month's first day, hour): {version (0: unversioned): path}} of every IESO file under the root, at most
        `RESCAN_S` old. The whole dictionary is replaced at once, so a thread never sees a half-built one."""
        now = time.monotonic()
        if self._scanned is None or now - self._scanned[0] >= RESCAN_S:
            self._scanned = (now, self._scan())
        return self._scanned[1]

    def _scan(self) -> dict:
        """The index (`_index`). A second copy of one name, kept as `<stem>__<sha12>.<ext>` when a later download of
        that name held different bytes (`imports`), is read as its original name (`files.parse_name`); of the copies
        of one name and version, wherever they sit under the root, the newest (the one imported last) is read."""
        out: dict = {}
        if self.root is None or not self.root.is_dir():
            return out
        found = [p for p in self.root.rglob("PUB_*") if p.is_file()]
        chosen: dict = {}
        for p in found:
            try:
                f = parse_name(p.name)  # read as its original name (`files.parse_name`)
            except ParseError:
                continue
            year = dt.date(f.year, 1, 1) if f.year else None  # so one year's file never replaces another's
            key, version = (f.report, f.day or f.month or year, f.hour), f.version or 0
            have = chosen.get((key, version))
            if have is None or _mtime(p) > _mtime(have):
                chosen[key, version] = p
        for (key, version), p in chosen.items():
            out.setdefault(key, {})[version] = p
        return out

    def _latest(self, report: str, day: dt.date, hour: int | None = None) -> Path | None:
        versions = self._index.get((report, day, hour))
        return versions[max(versions)] if versions else None

    def _parse(self, reader, path: Path):
        try:
            return reader(path)
        except ParseError as e:
            raise AgentError("unavailable", f"IESO file {path.name} did not parse: {e}",
                             "download the file again from IESO's public reports and import it with "
                             "`chatlmp ieso import --files PATH`") from e
        except OSError as e:
            raise AgentError("unavailable", f"IESO file {path.name} could not be read: {e.strerror or e}",
                             "check the folder; the file may have moved since it was listed") from e

    # ---- MarketData ------------------------------------------------------------------------------------------------
    def params_dir(self) -> Path:
        return PARAMS

    # `archive()` stays the shared default (None): no downloader ships. IESO's terms are in `params/data_terms.csv`
    # and the guide.
    def terms(self, what: str = "data", sources: Sequence[str] = ()) -> Sequence[str]:
        """The terms code of IESO's public reports you downloaded (`reports.TERMS_CODE`, the one every `ieso.*` result
        names), for everything read from them, whatever the source; none for the parameter tables, which cite IESO's
        Market Rules and Market Manuals."""
        return () if what in TABLES else (TERMS_CODE,)

    def credit(self) -> str:
        """The notice IESO's Terms of Use require on every reproduction (`reports.ATTRIBUTION`, verbatim), the one every
        `ieso.*` result carries: the shared layer puts it at the top of every `markets.*` result on IESO."""
        return ATTRIBUTION

    def synthetic_mark(self, what: str = "data") -> str | None:
        """Why the files read are invented test data, or None when they carry no mark (module docstring)."""
        return archive_mark(self.root, what)

    # ---- your own files: the import hook, generators and load --------------------------------------------------------
    def files_dir(self) -> Path:
        """The files folder this provider reads and `import_files` fills."""
        return self.root

    def import_files(self, paths) -> dict:
        """Copy reports you downloaded (files, or folders' files) into `files_dir()`: what `ieso import` runs, and what
        the shared layer's `markets import` calls (`imports.import_paths`). `{"files_folder", "counts", "files"}`."""
        from .imports import import_paths

        rows = import_paths(paths, self.root)
        self._scanned = None  # the next read lists the folder again
        counts = {s: sum(r["status"] == s for r in rows) for s in ("imported", "unchanged", "refused")}
        return {"files_folder": str(self.root), "counts": counts, "files": rows}

    def generators(self, day: dt.date):
        """IESO's Generator Output and Capability report for `day` from your files (`fleet.GenReport`), or None."""
        from .. import fleet

        path = fleet.gen_report_files(self.root).get(day) if self.root else None
        return fleet.read_gen_output_capability(path) if path else None

    def demand(self, day: dt.date, hour: int):
        """One hour's published Ontario demand and its zonal split from your files (`load.HourDemand`). Raises
        `LookupError` when the folder has no demand file or the files lack the hour."""
        from .. import load

        d, z = load.demand_files(self.root) if self.root else ([], [])
        if not (d or z):
            raise LookupError(f"no PUB_Demand or PUB_DemandZonal file in the files folder ({self.root}): download "
                              "them yourself and run `chatlmp ieso import --files PATH`")
        return load.hour_demand(load.read_demand(d) if d else None, load.read_demand_zonal(z) if z else None,
                                day=day, hour=hour)

    def nodes_dir(self) -> Path | None:
        """The node registry: `$CHATLMP_IESO_NODES`, else `$CHATLMP_DATA/ieso/nodes/registry/` (`nodes_default`), when it holds
        `nodes.csv`. It is built from market files and the rebuilt network, so it is never part of this package
        (`nodes.run`), and it sits under `<data>/ieso/`, never in the asset folder a fetch replaces."""
        folder = Path(os.environ.get(NODES_ENV) or nodes_default())
        return folder if (folder / "nodes.csv").is_file() else None

    def price_days(self, price_source: str | None = None) -> Sequence[dt.date]:
        """The days with a file of that price source (default: the day-ahead energy file)."""
        return self.report_days(PRICE_REPORTS[price_source or DEFAULT_SOURCE])

    def _energy_read(self, source: str, day: dt.date) -> tuple[list, list[str]]:
        """(the records, what is readable but incomplete). A real-time day is what its hourly files hold so far."""
        report = ENERGY[source]
        if source == "da_lmp":
            path = self._latest(report, day)
            return (list(self._parse(P.energy_lmp, path).records) if path else []), []
        out: list = []
        missing, partial = [], []
        for he in HOURS:
            path = self._latest(report, day, he)
            if path is None:
                missing.append(he)
                continue
            parsed = self._parse(P.energy_lmp, path)
            out += list(parsed.records)
            if parsed.partial:
                partial.append(he)
        issues = []
        if out and missing:
            issues.append(f"{report} {day}: no file for hour(s) ending {missing}, so those hours are not scored")
        if partial:
            issues.append(f"{report} {day}: hour(s) ending {partial} are versions still being filled, not all 12 intervals")
        return out, issues

    def _energy_records(self, source: str, day: dt.date) -> list:
        return self._energy_read(source, day)[0]

    def _intertie_records(self, day: dt.date) -> list:
        path = self._latest("DAHourlyIntertieLMP", day)
        energy = self._energy_records("da_lmp", day)
        if path is None or not energy:
            return []
        return P.attach_reference(self._parse(P.intertie_lmp, path).records, P.reference_series(energy))

    def prices(self, day: dt.date, source: str | None = None):
        """One source's rows in its own column names, `interval_end` canonical UTC, with an `area` column and the
        reference price (derived from the reference row, or joined for the intertie file)."""
        source = source or DEFAULT_SOURCE
        records, issues = (self._intertie_records(day), []) if source == INTERTIE else self._energy_read(source, day)
        if not records:
            return None
        frame = pd.DataFrame(P.rows(records))
        if source == INTERTIE:
            frame["area"] = frame["location"].map(_zone_of)
            return frame
        frame["area"] = ONT
        frame = derive_columns(market_on(day, self).components, source, "LMP", frame)
        return Read(frame, tuple(issues)) if issues else frame

    def _binding(self, records) -> pd.DataFrame:
        rows = C.binding_rows(records)
        return pd.DataFrame(rows, columns=["interval_end", "constraint", "shadow_price"])

    def constraints(self, day: dt.date, price_source: str | None = None):
        """The binding constraints of that source's process, or None when the report is not there (shadow prices lag 5
        or more days). Day-ahead by default; real-time merges every version of the day, one hour each, and a missing
        version is a finding, because its hour would read as nothing binding. The intertie source has no list: IESO's
        reports cover the internal network, and an intertie row's congestion is not scored against them."""
        if price_source == INTERTIE:
            return None
        if price_source == "rt_lmp":
            return self._constraints_rt(day)
        path = self._latest(DA_CONSTRAINTS, day)
        return None if path is None else self._binding(self._parse(C.shadow_prices, path).records)

    def _constraints_rt(self, day: dt.date):
        versions = self._index.get((RT_CONSTRAINTS, day, None))
        if not versions:
            return None
        frame = self._binding(C.merge_versions(self._parse(C.shadow_prices, p) for p in versions.values()))
        have = len(versions.keys() - {0})
        if have < len(HOURS):
            return Read(frame, (f"{RT_CONSTRAINTS} {day}: {have} of {len(HOURS)} hourly versions, so the hours without "
                                "one read as having no binding constraint",))
        return frame

    def aggregates(self, day: dt.date):
        """None recomputed: the OZP's and the hubs' weights are unpublished, so their published rows pass E0's identity
        only (the ladder says so)."""
        return []

    def hour_model(self):
        """E2's model (`backcast.e2`): a fundamental reference-price model, never a re-clear of offers, which are never
        public. It reads the inputs in `$CHATLMP_IESO_FUNDAMENTAL` (`backcast.inputs`); without them it refuses."""
        from ..backcast import e2
        from ..backcast.inputs import ENV, InputError, load

        where = {"market": "ieso", "needs": ENV}
        if self.fundamental is None or not self.fundamental.is_dir():
            raise AgentError("unavailable", f"{REFUSAL}. Rung E2 needs its inputs: ${ENV} is unset or not a folder",
                             f"file heat rates, fuel prices, ties and neighbours' prices (in Canadian dollars) in ${ENV} "
                             "(python -m chatlmp_ieso.guide, \"The back-cast ladder\")", where)
        try:
            return e2.FundamentalModel(self, load(self.fundamental), self.fundamental)
        except InputError as e:
            raise AgentError("unavailable", f"{REFUSAL}. Rung E2 cannot read its inputs: {e}",
                             f"fix the file named, in ${ENV}", where) from e

    def results_root(self) -> Path:
        """Where the harness keeps E2's modelled hours; under the data folder, so never in a shared location unless asked."""
        return self._results if self._results is not None else own_root() / "backcast"

    def scored(self, rung: str):
        """E2 scores the modelled reference price; E3 is refused here, with the reason, whatever the rung's inputs."""
        from ..backcast import e2

        if rung == "E2":
            return e2.SCORED
        raise AgentError("unavailable", REFUSAL, "E2 is the only rung beyond E1 for IESO: a fundamental reference-price model",
                         {"market": "ieso", "rung": rung})

    def offer_disclosure(self):
        return {"lag": "never", "masked": False, "note": OFFER_LAG}

    def vintage(self, what: str, day: dt.date | None = None):
        """(name, size, mtime_ns) of every file of `day`, any report and so any price source: a re-issued file changes
        the run hash even at the same size."""
        return _stamps(p for key, vs in self._index.items() if day is None or key[1] == day for p in vs.values())

    def no_data_reason(self, what: str, day: dt.date | None = None, source: str | None = None) -> str | None:
        """IESO's own words for an empty read: the renewed market's start, the days the day-ahead market did not run, the
        shadow-price lag, the intertie join, and how files get in when there are none; for the node registry, where it
        comes from."""
        if what == "nodes_dir":
            return (f"the registry is built from market files, so it is never shipped: run `python -m "
                    f"chatlmp_ieso.nodes.run`, which writes it to {nodes_default()} by default, or set ${NODES_ENV} to "
                    "a registry folder it wrote")
        if what == "hour_model":
            return self._no_hour_model(day)
        source = source or DEFAULT_SOURCE
        if source not in PRICE_REPORTS:
            return None
        if what == "prices":
            return self._no_prices(day, source)
        if what == "constraints":
            return self._no_constraints(day, source)
        return None

    def _no_hour_model(self, day: dt.date | None) -> str | None:
        """Why rung E2 has nothing for `day` (or at all): its inputs folder, or the day's own reason (`FundamentalModel.why`)."""
        try:
            model = self.hour_model()
        except AgentError as e:
            return e.message
        if day is None:
            return None if self.price_days() else self._no_prices(None, DEFAULT_SOURCE)
        early = None
        try:
            from ..market import not_defined_on

            early = not_defined_on(day, market_table())
        except Exception:  # noqa: BLE001 - the reason is a courtesy; the op refuses on its own
            pass
        if early is not None:
            return str(early)
        return model.why(day)

    def _nothing_recorded(self) -> str:
        return f"no IESO report files are in the files folder{gate_note()}"

    def _no_prices(self, day: dt.date | None, source: str) -> str:
        if not self._index:
            return self._nothing_recorded()
        report = PRICE_REPORTS[source]
        if day is None:
            return f"no {report} file is in the files folder{gate_note()}"
        table = market_table()
        start = table.history("timeline.time_base")[0].effective_from
        if day < start:
            return f"{day} is before the renewed market's start ({start})"
        failed = table.history("timeline.dam_failed_trade_dates")[0].value
        if source != "rt_lmp" and day.isoformat() in str(failed).split("|"):
            return f"the day-ahead market did not run on {day}"
        if source == INTERTIE and self._latest(report, day) is not None:
            return f"its reference price is joined from that day's {ENERGY['da_lmp']} file, which is missing"
        return (f"no {report} file for {day}: the public site keeps each report online only for a limited time, so an "
                "older day is gone unless you downloaded it while it was there")

    def _no_constraints(self, day: dt.date | None, source: str) -> str:
        if source == INTERTIE:
            return ("IESO's constraint reports cover the internal network and an intertie row's congestion is not scored "
                    "against them; `chatlmp ieso interties` decomposes those prices")
        if not self._index:
            return self._nothing_recorded()
        report = RT_CONSTRAINTS if source == "rt_lmp" else DA_CONSTRAINTS
        lag = market_table().history("data_terms.shadow_price_lag_days")[0].value
        return (f"no {report} file{f' for {day}' if day else ''}: IESO posts shadow prices at least {lag} calendar days "
                "after the trading day, so a recent day has none yet")

    def notes(self, op: str) -> Sequence[str]:
        return [STATEMENTS[k] for k in OP_STATEMENTS.get(op, ())]

    def next_steps(self, op: str) -> Sequence[str]:
        return NEXT_STEPS.get(op, ())

    # ---- beyond MarketData (the ieso.* ops) ----------------------------------------------------------------------------
    def report_days(self, report: str) -> list[dt.date]:
        """The days with a file of `report`, oldest first."""
        return sorted({d for (r, d, _h) in self._index if r == report and d is not None})

    def stamp(self, reports: Sequence[str], days: Sequence[dt.date]) -> list:
        """(name, size, mtime_ns) of every file of `reports` on `days` (the months of `days`, for monthly reports)."""
        wanted, months = set(days), {d.replace(day=1) for d in days}
        return _stamps(p for (r, d, _h), vs in self._index.items() if r in reports and (d in wanted or d in months)
                       for p in vs.values())

    def intertie_prices(self, day: dt.date) -> list:
        """The day-ahead intertie records, the reference price joined when the day's energy file is there."""
        path = self._latest("DAHourlyIntertieLMP", day)
        if path is None:
            return []
        records = self._parse(P.intertie_lmp, path).records
        try:
            energy = self._energy_records("da_lmp", day)
        except AgentError:
            energy = []  # the reference is an extra here: a broken energy file must not cost the intertie prices
        return list(P.attach_reference(records, P.reference_series(energy)) if energy else records)

    def intertie_limits(self, day: dt.date) -> list | None:
        """The day-ahead intertie scheduling limits, or None when the report is not there."""
        path = self._latest("DAIntertieSchedLimits2", day)
        return None if path is None else list(self._parse(S.intertie_limits, path).records)

    def zonal_prices(self, day: dt.date) -> list:
        """The day-ahead Ontario Zonal Price records."""
        path = self._latest("DAHourlyOntarioZonalPrice", day)
        return [] if path is None else list(self._parse(P.zonal_price, path).records)

    def global_adjustment(self, month: dt.date) -> list | None:
        """The Global Adjustment rates of a month (its first day), or None when the report is not there."""
        path = self._latest("GlobalAdjustment", month)
        return None if path is None else list(self._parse(S.global_adjustment, path).records)

    def totals(self, day: dt.date):
        path = self._latest("DATotals", day)
        return None if path is None else self._parse(S.totals, path).records

    def virtual_totals(self, day: dt.date):
        """The day-ahead virtual transactions records (per hub, and over all hubs with `zone` None), or None."""
        path = self._latest("DAVirtualTransactions", day)
        return None if path is None else self._parse(S.virtual_transactions, path).records

    def day_files(self, day: dt.date, reports: Sequence[str]) -> dict[str, Path]:
        """{report: the in-force file of `day`} for each report of `reports` that has one: the highest version
        (real-time reports filed by hour are not day files and are left out)."""
        out = {}
        for r in reports:
            p = self._latest(r, day)
            if p is not None:
                out[r] = p
        return out

    def generator_output(self, day: dt.date):
        """The generator output and capability file of a day (`Parsed`), its highest version, or None."""
        path = self._latest("GenOutputCapability", day)
        return None if path is None else self._parse(S.generator_output, path)

    @staticmethod
    def hour_ending(interval_end) -> int:
        """IESO's hour-ending label (1 to 24, EST) of an interval end. A naive end (a frame value, numpy's datetime64)
        is a canonical UTC end, as every time here is, never the machine's local time."""
        t = pd.Timestamp(interval_end)
        t = (t.tz_localize("UTC") if t.tzinfo is None else t).to_pydatetime()
        return (t - SECOND).astimezone(_EST).hour + 1
