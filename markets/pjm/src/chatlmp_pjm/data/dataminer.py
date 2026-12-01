"""PJM Data Miner 2 feeds: the file format every feed shares, the feed table, and the generic row reader the family
adapters build on.

**The format.** A Data Miner 2 CSV (a website export a person saved) is one header line of the feed's
field names, then one row per record. The field names are the API Guide's "fields" lists (PJM Data Miner API Guide,
rev 2.10.2026, §III "Feed Specific Attributes"); a user exporting from the website may leave columns out or reorder
them, so columns are found by name and only each feed's `required` columns must be there. Times are the paired
`*_utc` / `*_ept` columns of the interval's beginning (common.py, "Time base"); at least one of the pair is required.

**Versions.** The LMP feeds carry `version_nbr` and `row_is_current`: PJM re-posts corrected rows, and a file can
hold several versions of one row (prices.py keeps the current one). Verified and unverified five-minute LMPs are two
feeds (`rt_fivemin_hrl_lmps`, `rt_unverified_fivemin_lmps`); `prices.merge_verified` puts verified over unverified.

**Interval lengths** come from the feed's ending columns when it has them, else `FeedSpec.seconds`. Where the API
Guide does not state the length and the name does not say it (`seconds_verified=False`), the reader measures the
spacing of the rows and uses that when it differs and is a length PJM uses that most gaps share, with an issue saying
so; a sparse file keeps the assumed length (its gaps are missing rows), and a file with one interval per series says
the length is unverified (`_measured_length`).

**Time base.** The UTC column wins (common.py). With only the EPT column, the repeated fall-back hour is told apart by
row order, so such a file must be oldest first, and show it: it is refused otherwise (`_ept_passes`).

**What is not read here:** any key, the Data Miner API itself (nothing in this package calls it), and any feed
outside `FEEDS`.
"""
from __future__ import annotations

from collections import Counter, defaultdict
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from pathlib import Path

from chatlmp_markets import timeline as tl

from .common import AdapterError, csv_rows, find_header, norm, stamp, utc_from_columns


@dataclass(frozen=True)
class FeedSpec:
    """One Data Miner feed: its field names (`fields`, in the API Guide's order), the columns an adapter needs
    (`required`, besides a time pair), the time-column stem (`time`: `datetime_beginning` gives
    `datetime_beginning_utc` and `datetime_beginning_ept`; None for a feed dated by day columns), the interval
    length in seconds, whether that length is stated (`seconds_verified`), the columns that identify a series
    (`keys`), and the family adapter that types its rows."""

    name: str
    family: str
    fields: tuple[str, ...]
    required: tuple[str, ...]
    time: str | None = "datetime_beginning"
    seconds: int | None = 3600
    seconds_verified: bool = True
    keys: tuple[str, ...] = ()
    vintage: str | None = None  # a forecast's evaluation-time stem (evaluated_at, evaluated_at_datetime)
    title: str = ""

    @property
    def ending(self) -> str | None:
        if self.time is None:
            return None
        e = self.time.replace("beginning", "ending")
        return e if e != self.time and f"{e}_utc" in self.fields else None


_LMP = ("datetime_beginning_utc", "datetime_beginning_ept", "pnode_id", "pnode_name", "voltage", "equipment", "type",
        "zone")
_MV = ("datetime_beginning_utc", "datetime_beginning_ept", "datetime_ending_utc", "datetime_ending_ept",
       "monitored_facility", "contingency_facility", "shadow_price")
_RES = ("datetime_beginning_utc", "datetime_beginning_ept", "locale", "service", "mcp", "mcp_capped")
_BE = ("datetime_beginning_utc", "datetime_beginning_ept", "datetime_ending_utc", "datetime_ending_ept")


def _spec(*a, **k) -> FeedSpec:
    return FeedSpec(*a, **k)


FEEDS: dict[str, FeedSpec] = {s.name: s for s in (
    # ---- priority 1: the price-formation record
    _spec("da_hrl_lmps", "lmp",
          _LMP + ("system_energy_price_da", "total_lmp_da", "congestion_price_da", "marginal_loss_price_da",
                  "row_is_current", "version_nbr"),
          ("pnode_id", "total_lmp_da", "system_energy_price_da", "congestion_price_da", "marginal_loss_price_da"),
          seconds=3600, keys=("pnode_id",), title="Day-ahead hourly LMPs with components"),
    _spec("rt_hrl_lmps", "lmp",
          _LMP + ("system_energy_price_rt", "total_lmp_rt", "congestion_price_rt", "marginal_loss_price_rt",
                  "row_is_current", "version_nbr"),
          ("pnode_id", "total_lmp_rt", "system_energy_price_rt", "congestion_price_rt", "marginal_loss_price_rt"),
          seconds=3600, keys=("pnode_id",), title="Real-time hourly LMPs (verified)"),
    _spec("rt_fivemin_hrl_lmps", "lmp",
          _LMP + ("system_energy_price_rt", "total_lmp_rt", "congestion_price_rt", "marginal_loss_price_rt",
                  "row_is_current", "version_nbr"),
          ("pnode_id", "total_lmp_rt", "system_energy_price_rt", "congestion_price_rt", "marginal_loss_price_rt"),
          seconds=300, keys=("pnode_id",), title="Real-time five-minute LMPs (verified)"),
    _spec("rt_unverified_fivemin_lmps", "lmp",
          ("datetime_beginning_utc", "datetime_beginning_ept", "pnode_id", "pnode_name", "type", "total_lmp_rt",
           "congestion_price_rt", "marginal_loss_price_rt"),
          ("pnode_id", "total_lmp_rt", "congestion_price_rt", "marginal_loss_price_rt"),
          seconds=300, keys=("pnode_id",), title="Real-time five-minute LMPs (unverified; no system energy price)"),
    _spec("da_marginal_value", "shadow", _MV, ("monitored_facility", "contingency_facility", "shadow_price"),
          seconds=3600, keys=("monitored_facility", "contingency_facility"),
          title="Day-ahead binding constraints and shadow prices"),
    _spec("rt_marginal_value", "shadow", _MV, ("monitored_facility", "contingency_facility", "shadow_price"),
          seconds=300, keys=("monitored_facility", "contingency_facility"),
          title="Real-time binding constraints and shadow prices"),
    _spec("da_transconstraints", "binding",
          _BE + ("duration", "day_ahead_congestion_event", "monitored_facility", "contingency_facility"),
          ("monitored_facility", "contingency_facility"), seconds=None,
          keys=("monitored_facility", "contingency_facility"), title="Day-ahead transmission constraint events"),
    _spec("rt_transn_constraints", "binding",
          _BE + ("duration", "monitored_facility", "contingency_facility"),
          ("monitored_facility", "contingency_facility"), seconds=None,
          keys=("monitored_facility", "contingency_facility"), title="Real-time transmission constraint events"),
    _spec("rt_default_mv_override", "override",
          ("posted_day", "constraint_name", "contingency_description",
           "default_transmission_constraint_penalty_factor", "effective_day", "terminate_day"),
          ("constraint_name", "default_transmission_constraint_penalty_factor", "effective_day"), time=None,
          seconds=None, keys=("constraint_name", "contingency_description"),
          title="Real-time constraint penalty-factor overrides"),
    _spec("da_reserve_market_results", "reserve",
          _RES + ("as_req_mw", "total_mw", "as_mw", "ss_mw", "tier1_mw", "ircmwt2", "dsr_as_mw", "nsr_mw"),
          ("locale", "service", "mcp"), seconds=3600, keys=("locale", "service"),
          title="Day-ahead reserve market results"),
    _spec("reserve_market_results", "reserve",
          _RES + ("reg_ccp", "reg_pcp", "as_req_mw", "total_mw", "as_mw", "ss_mw", "tier1_mw", "ircmwt2",
                  "dsr_as_mw", "nsr_mw", "regd_mw"),
          ("locale", "service", "mcp"), seconds=300, seconds_verified=False, keys=("locale", "service"),
          title="Real-time reserve and regulation market results"),
    _spec("reg_market_results", "series",
          ("datetime_beginning_utc", "datetime_beginning_ept", "requirement", "regd_ssmw", "rega_ssmw",
           "regd_procure", "rega_procure", "total_mw", "deficiency", "rto_perfscore", "rega_mileage", "regd_mileage",
           "rega_hourly", "regd_hourly", "is_approved", "modified_datetime_utc"),
          ("requirement", "total_mw"), seconds=3600, seconds_verified=False, title="Regulation market results"),
    # ---- priority 2: the clearing inputs
    _spec("energy_market_offers", "offer",
          ("bid_datetime_beginning_utc", "bid_datetime_beginning_ept", "unit_code", "bid_slope_flag")
          + tuple(f"mw{i}" for i in range(1, 11)) + tuple(f"bid{i}" for i in range(1, 11))
          + ("no_load_cost", "cold_start_cost", "inter_start_cost", "hot_start_cost", "max_daily_starts",
             "min_runtime", "max_ecomax", "min_ecomax", "avg_ecomax", "max_ecomin", "min_ecomin", "avg_ecomin"),
          ("unit_code", "mw1", "bid1"), time="bid_datetime_beginning", seconds=3600, keys=("unit_code",),
          title="Masked generator energy offers (four months old)"),
    _spec("hrl_dmd_bids", "series", ("datetime_beginning_utc", "datetime_beginning_ept", "area", "hrly_da_demand_bid"),
          ("area", "hrly_da_demand_bid"), seconds=3600, keys=("area",), title="Hourly day-ahead demand bids by area"),
    _spec("hrl_da_demand_bids", "series", ("datetime_beginning_utc", "datetime_beginning_ept", "price_point", "mw"),
          ("price_point", "mw"), seconds=3600, keys=("price_point",),
          title="Day-ahead price-sensitive demand bid curve"),
    _spec("hrl_da_incs_decs", "series",
          ("bid_datetime_beginning_utc", "bid_datetime_beginning_ept", "price_point", "inc_mw", "dec_mw",
           "modified_datetime_utc"),
          ("price_point", "inc_mw", "dec_mw"), time="bid_datetime_beginning", seconds=3600, keys=("price_point",),
          title="Day-ahead virtual bid curves (increments and decrements)"),
    _spec("day_inc_dec_utc", "daily", ("day_ahead_market_date", "dec_mw", "inc_mw", "utc_mw"),
          ("day_ahead_market_date", "inc_mw", "dec_mw", "utc_mw"), time=None, seconds=None,
          title="Daily cleared virtuals and up-to-congestion totals"),
    _spec("hrl_load_metered", "series",
          ("datetime_beginning_utc", "datetime_beginning_ept", "nerc_region", "mkt_region", "zone", "load_area", "mw",
           "is_verified"),
          ("load_area", "mw"), seconds=3600, keys=("zone", "load_area"), title="Hourly metered load"),
    _spec("load_frcstd_7_day", "series",
          ("evaluated_at_datetime_utc", "evaluated_at_datetime_ept", "forecast_datetime_beginning_utc",
           "forecast_datetime_beginning_ept", "forecast_datetime_ending_utc", "forecast_datetime_ending_ept",
           "forecast_area", "forecast_load_mw"),
          ("forecast_area", "forecast_load_mw"), time="forecast_datetime_beginning", seconds=3600,
          keys=("forecast_area",), vintage="evaluated_at_datetime", title="Seven-day load forecast (vintages)"),
    _spec("load_frcstd_hist", "series",
          ("evaluated_at_utc", "evaluated_at_ept", "forecast_hour_beginning_utc", "forecast_hour_beginning_ept",
           "forecast_area", "forecast_load_mw"),
          ("forecast_area", "forecast_load_mw"), time="forecast_hour_beginning", seconds=3600,
          keys=("forecast_area",), vintage="evaluated_at", title="Historical load forecasts (vintages)"),
    _spec("hourly_wind_power_forecast", "series",
          ("evaluated_at_utc", "evaluated_at_ept") + _BE + ("wind_forecast_mwh",),
          ("wind_forecast_mwh",), seconds=3600, vintage="evaluated_at", title="Hourly wind forecast (vintages)"),
    _spec("hourly_solar_power_forecast", "series",
          ("evaluated_at_utc", "evaluated_at_ept") + _BE + ("solar_forecast_mwh", "solar_forecast_btm_mwh"),
          ("solar_forecast_mwh",), seconds=3600, vintage="evaluated_at", title="Hourly solar forecast (vintages)"),
    _spec("five_min_tie_flows", "series",
          ("datetime_beginning_utc", "datetime_beginning_ept", "tie_flow_name", "actual_mw", "scheduled_mw"),
          ("tie_flow_name", "actual_mw"), seconds=300, keys=("tie_flow_name",), title="Five-minute tie flows"),
    _spec("transfer_limits_and_flows", "series",
          _BE + ("transfer_limit_area", "transfers", "transfer_limit"),
          ("transfer_limit_area", "transfers", "transfer_limit"), seconds=None, keys=("transfer_limit_area",),
          title="Transfer interface limits and flows"),
    _spec("da_interface_flows_and_limits", "series",
          ("datetime_beginning_utc", "datetime_beginning_ept", "interface_limit_name", "flow_mw", "limit_mw"),
          ("interface_limit_name", "flow_mw", "limit_mw"), seconds=3600, keys=("interface_limit_name",),
          title="Day-ahead interface flows and limits"),
    _spec("m2m_rt_ffe", "series",
          ("flowgate_id", "flowgate_name", "mon_rto", "nmo_rto", "ffe_datetime_beginning_utc",
           "ffe_datetime_beginning_ept", "nmon_rto_hourly_ffe"),
          ("flowgate_id", "nmon_rto_hourly_ffe"), time="ffe_datetime_beginning", seconds=3600,
          keys=("flowgate_id", "mon_rto", "nmo_rto"), title="Market-to-market real-time firm-flow entitlements"),
    # ---- the model, as Data Miner dates it
    _spec("agg_definitions", "aggdef",
          ("effective_date_ept", "terminate_date_ept", "agg_pnode_id", "agg_pnode_name", "bus_pnode_id",
           "bus_pnode_name", "bus_pnode_factor"),
          ("effective_date_ept", "agg_pnode_id", "bus_pnode_id", "bus_pnode_factor"), time=None, seconds=None,
          keys=("agg_pnode_id", "bus_pnode_id"), title="Aggregate definitions with bus factors, dated"),
    _spec("pnode", "pnode",
          ("pnode_id", "pnode_name", "pnode_type", "pnode_subtype", "zone", "voltage_level", "effective_date",
           "termination_date"),
          ("pnode_id", "pnode_name", "pnode_type", "effective_date"), time=None, seconds=None, keys=("pnode_id",),
          title="Pricing-node directory, dated"),
)}


@dataclass(frozen=True)
class Row:
    """One data row: its line, its cells by field name, and (for timed feeds) the interval's UTC begin and end,
    and a forecast's vintage (UTC)."""

    line: int
    cells: dict[str, str]
    begin: datetime | None = None
    end: datetime | None = None
    vintage: datetime | None = None

    @property
    def seconds(self) -> int | None:
        return int((self.end - self.begin).total_seconds()) if self.begin and self.end else None

    def get(self, name: str, default: str = "") -> str:
        return self.cells.get(name, default)


def _pair(cells: dict[str, str], stem: str, where: str) -> tuple[datetime | None, datetime | None]:
    u, e = cells.get(f"{stem}_utc", "").strip(), cells.get(f"{stem}_ept", "").strip()
    return (stamp(u, where) if u else None), (stamp(e, where) if e else None)


def read_rows(src: str | bytes | Path, feed: str) -> tuple[FeedSpec, list[Row], list[str]]:
    """The rows of a Data Miner CSV of `feed`, with canonical UTC begins and ends (module docstring); plus issues.
    Refuses: a missing required column, a truncated row, an unknown feed, a bad time or a time pair that
    disagrees."""
    from .common import read_text
    if feed not in FEEDS:
        raise AdapterError(feed, f"not a feed this package reads; known: {', '.join(sorted(FEEDS))}")
    spec = FEEDS[feed]
    text, name = read_text(src)
    where = f"{feed} ({name})"
    rows = csv_rows(text)
    h = find_header(rows, spec.required, where, scan=5)
    header = [norm(c) for c in rows[h]]
    seen = set()
    for c in header:
        if c and c in seen:
            raise AdapterError(where, f"column {c!r} appears twice")
        seen.add(c)
    issues = []
    cut = bool(text) and not text.endswith(("\n", "\r"))
    unknown = [c for c in header if c and c not in spec.fields]
    if unknown:
        issues.append(f"{feed}: columns not in the API Guide's field list, ignored: {', '.join(unknown)}")
    stems = [s for s in (spec.time, spec.ending, spec.vintage) if s]
    for s in stems[:1]:
        if f"{s}_utc" not in header and f"{s}_ept" not in header:
            raise AdapterError(where, f"neither {s}_utc nor {s}_ept is in the header")
    if spec.ending and f"{spec.ending}_utc" not in header and f"{spec.ending}_ept" not in header and \
            spec.seconds is None:
        raise AdapterError(where, f"{feed} has no fixed interval length: it needs {spec.ending}_utc or _ept")
    width = len(header)
    raw: list[tuple[int, dict[str, str]]] = []
    for i, r in enumerate(rows[h + 1:], start=h + 2):
        if not any(c.strip() for c in r):
            continue
        if len(r) < width:
            raise AdapterError(f"{where} line {i}", f"{len(r)} cells, the header has {width} (truncated file?)")
        if len(r) > width and any(c.strip() for c in r[width:]):
            raise AdapterError(f"{where} line {i}", f"{len(r)} cells, the header has {width}")
        raw.append((i, {header[j]: r[j] for j in range(width) if header[j]}))
    if cut and raw and raw[-1][0] == len(rows):
        # a download cut inside its last cell keeps every cell (35.57 saved as 35.5): that row is never read as if it
        # were whole (a hand-saved file can end so). Only the file's
        # physical last line can be cut: after a trailing blank line (`,,,,` from a spreadsheet save) every row is whole
        issues.append(f"{feed}: the file does not end with a line break, so its last row (line {raw[-1][0]}) may be cut "
                      "inside its last cell: that row was left out")
        raw.pop()
    elif cut and not raw:
        issues.append(f"{feed}: the file does not end with a line break; its last row may be truncated")
    if spec.time is None:
        return spec, [Row(i, c) for i, c in raw], issues

    # Begins: from the UTC column; else from EPT with the repeated hour told apart by order, per series key.
    raw, flags = _ept_passes(raw, spec, where, feed, issues)
    begins: list[datetime] = []
    for i, (ln, c) in enumerate(raw):
        u, e = _pair(c, spec.time, f"{where} line {ln}")
        begins.append(utc_from_columns(u, e, f"{where} line {ln}", repeated=flags.get(i)))

    # Ends: the ending columns, else the feed's length (measured where the API Guide does not state it).
    seconds = spec.seconds
    if spec.ending is None and seconds is not None and not spec.seconds_verified:
        seconds = _measured_length(_gaps(raw, begins, spec), seconds, feed, issues)
    out = []
    for i, (ln, c) in enumerate(raw):
        b = begins[i]
        w = f"{where} line {ln}"
        if spec.ending and (c.get(f"{spec.ending}_utc", "").strip() or c.get(f"{spec.ending}_ept", "").strip()):
            eu, ee = _pair(c, spec.ending, w)
            rep = None
            if eu is None and ee is not None and tl.classify(ee, "EPT") == "ambiguous":
                # An EPT end in the repeated hour: the first pass that comes after the begin.
                rep = tl.to_utc(ee, "EPT", repeated=False) <= b
            end = utc_from_columns(eu, ee, w, repeated=rep)
        elif seconds is not None:
            end = b + timedelta(seconds=seconds)
        else:
            raise AdapterError(w, f"no {spec.ending} time and {feed} has no fixed length")
        if end <= b:
            raise AdapterError(w, f"the interval ends ({end.isoformat()}) at or before it begins ({b.isoformat()})")
        vint = None
        if spec.vintage:
            vu, ve = _pair(c, spec.vintage, w)
            if vu is not None or ve is not None:
                vint = utc_from_columns(vu, ve, w, repeated=False if vu is None else None)
        out.append(Row(ln, c, b, end, vint))
    return spec, out, issues


_FALSE = ("FALSE", "0", "N", "NO", "F")


def _ept_passes(raw: list, spec: FeedSpec, where: str, feed: str, issues: list[str]) -> tuple[list, dict[int, bool]]:
    """`repeated` flags for the rows with only the EPT time, by series key (module docstring, "Time base"): the first
    occurrence of a repeated fall-back wall time is the daylight pass, the second the standard one, which holds only
    when the rows are oldest first. So, per key with a repeated hour:
    - a row of that hour whose `row_is_current` is false, where the hour has more than two rows, is a superseded
      version and is set aside first (an issue says so): the passes are told apart after version selection;
    - a row whose own end settles its pass (a fixed-length feed with ending columns: one pass lies exactly the length
      before an unambiguous end) takes that pass (`_pass_by_end`);
    - a repeated wall time that a series holds twice is told apart by order, and the series' rows must show it: at
      least two different wall times, and, once the passes are assigned, UTC times that never go back in file order (in
      a five-minute file the wall clock steps back an hour at the fall-back; a newest-first file goes back in UTC). A
      file out of order is refused: export it with the UTC column, or oldest first;
    - a repeated wall time a series holds once (a sparse feed, such as a constraint binding in one pass), or a series
      holding nothing but the repeated hour (newest first and a row listed twice read alike), cannot be placed: those
      rows are left out with an issue, never guessed, and the rest of the file is read.
    Returns the rows kept and the flags by their position."""
    ept_only = [i for i, (ln, c) in enumerate(raw) if not c.get(f"{spec.time}_utc", "").strip()]
    if not ept_only:
        return raw, {}
    wall: dict[int, datetime] = {}
    key: dict[int, tuple] = {}
    for i in ept_only:
        ln, c = raw[i]
        _u, e = _pair(c, spec.time, f"{where} line {ln}")
        if e is None:
            raise AdapterError(f"{where} line {ln}", f"no {spec.time} time")
        wall[i] = e
        vint = c.get(f"{spec.vintage}_ept", "") if spec.vintage else ""
        key[i] = tuple(c.get(k, "") for k in spec.keys) + (vint,)
    repeated = {i for i in ept_only if tl.classify(wall[i], "EPT") == "ambiguous"}
    at: dict[tuple, list[int]] = defaultdict(list)
    for i in sorted(repeated):
        at[(key[i], wall[i])].append(i)
    stale = set()
    for idx in at.values():
        old = [i for i in idx if raw[i][1].get("row_is_current", "").strip().upper() in _FALSE]
        if len(idx) > 2 and old and len(idx) - len(old) <= 2:
            stale |= set(old)
    if stale:
        issues.append(f"{feed}: {len(stale)} superseded row(s) (row_is_current FALSE) at the repeated fall-back hour, "
                      "in rows with only the EPT time, set aside before the two passes were told apart")
        keep = [i for i in range(len(raw)) if i not in stale]
        raw = [raw[i] for i in keep]
        new = {old: n for n, old in enumerate(keep)}
        ept_only = [new[i] for i in ept_only if i not in stale]
        wall = {new[i]: w for i, w in wall.items() if i not in stale}
        key = {new[i]: k for i, k in key.items() if i not in stale}
        repeated = {new[i] for i in repeated if i not in stale}
    by_key: dict[tuple, list[int]] = defaultdict(list)  # one pass over the rows: per key, in file order
    for i in ept_only:
        by_key[key[i]].append(i)
    flags: dict[int, bool] = {}
    unsure: set[int] = set()
    by_end = checked = 0
    for k in sorted({key[i] for i in repeated}):
        rows = by_key[k]
        name = k[:-1] if not k[-1] else k
        left = []
        for i in (i for i in rows if i in repeated):
            f = _pass_by_end(raw[i], wall[i], spec, where)
            if f is None:
                left.append(i)
            else:
                flags[i] = f
                by_end += 1
        n = Counter(wall[i] for i in left)
        if any(c > 2 for c in n.values()):
            w = next(w for w, c in n.items() if c > 2)
            raise AdapterError(where, f"{w} appears {n[w]} times for {name!r}; a repeated hour has two passes")
        both = [i for i in left if n[wall[i]] == 2]
        unsure |= {i for i in left if n[wall[i]] == 1}  # one pass only: which one is not in the file
        if not both:
            continue
        if len({wall[i] for i in rows}) < 2:  # nothing but the repeated hour: newest first and listed twice read alike
            unsure |= set(both)
            continue
        seen: Counter = Counter()
        for i in rows:  # file order: the first of the two is the daylight pass
            if i in both:
                flags[i] = seen[wall[i]] == 1
                seen[wall[i]] += 1
        utc = [tl.to_utc(wall[i], "EPT", repeated=flags[i] if i in repeated else None) for i in rows if i not in unsure]
        if any(b < a for a, b in zip(utc, utc[1:])):
            raise AdapterError(where, f"rows with only the EPT time are not in ascending time order for {name}, so the "
                                      f"two passes of the repeated fall-back hour {wall[both[0]]} cannot be told apart by "
                                      f"row order: export the file with its {spec.time}_utc column, or oldest first")
        checked += 1
    if unsure:
        issues.append(f"{feed}: {len(unsure)} row(s) at the repeated fall-back hour, in rows with only the EPT time, could "
                      "not be placed in one pass (their series holds one pass only, or nothing but that hour to show the "
                      f"file's order): left out; export the file with its {spec.time}_utc column to read them")
        keep = [i for i in range(len(raw)) if i not in unsure]
        raw = [raw[i] for i in keep]
        new = {old: m for m, old in enumerate(keep)}
        flags = {new[i]: f for i, f in flags.items()}
    told = (f", checked ascending for {checked} series" if checked else "") + \
        (f", {by_end} row(s) placed by their own end" if by_end else "")
    issues.append(f"{feed}: {len(ept_only)} row(s) with only the EPT time"
                  + (f"; the repeated fall-back hour was told apart by row order{told}" if repeated else ""))
    return raw, flags


def _pass_by_end(row: tuple, wall: datetime, spec: FeedSpec, where: str) -> bool | None:
    """The pass of a repeated-hour begin that the row's own end settles, for a feed of fixed length with ending columns:
    the one pass whose begin lies exactly the feed's length before the end (an end in the repeated hour itself is tried
    in both its passes: 01:00 to 01:00 EPT is the daylight hour, 01:00 to 02:00 the standard one). None otherwise."""
    if not spec.ending or spec.seconds is None:
        return None
    ln, c = row
    eu, ee = _pair(c, spec.ending, f"{where} line {ln}")
    if eu is not None:
        ends = [utc_from_columns(eu, None, f"{where} line {ln}")]
    elif ee is not None:
        ends = sorted({tl.to_utc(ee, "EPT", repeated=f) for f in (False, True)})
    else:
        return None
    fit = {f for f in (False, True) for end in ends
           if (end - tl.to_utc(wall, "EPT", repeated=f)).total_seconds() == spec.seconds}
    return fit.pop() if len(fit) == 1 else None


KNOWN_SECONDS = (300, 900, 3600)  # the interval lengths PJM's feeds use (Data Miner API Guide)


def _gaps(raw, begins, spec: FeedSpec) -> list[int]:
    """The gaps, in seconds, between consecutive distinct begins of each series key."""
    by: dict[tuple, list[datetime]] = defaultdict(list)
    for (ln, c), b in zip(raw, begins):
        by[tuple(c.get(k, "") for k in spec.keys)].append(b)
    gaps = []
    for xs in by.values():
        xs = sorted(set(xs))
        gaps += [int((b - a).total_seconds()) for a, b in zip(xs, xs[1:])]
    return gaps


def _measured_length(gaps: list[int], assumed: int, feed: str, issues: list[str]) -> int:
    """The interval length of a feed whose length the API Guide does not state (module docstring, "Interval lengths"):
    the rows' own spacing when it can be measured and is one, else the assumed length, with an issue either way when
    they differ. One interval per series measures nothing. The spacing is the smallest gap, used only when it
    is a length PJM uses and every gap is a whole number of it (a gap longer than the length is rows missing): a sparse or
    filtered file's gaps are holes, not the length (rows at 00:00 and 05:00 are two hours with the rows between
    missing, not two five-hour intervals; rows at 00:00, 01:00 and 03:00 are hours with one missing)."""
    if not gaps:
        issues.append(f"{feed}: one interval per series, so the spacing cannot be measured: the assumed {assumed} s "
                      "interval length is unverified (the API Guide does not state it)")
        return assumed
    step = min(gaps)
    if step == assumed:
        return assumed
    if step in KNOWN_SECONDS and all(g % step == 0 for g in gaps):
        issues.append(f"{feed}: rows are {step} s apart, not the assumed {assumed} s; using {step} s")
        return step
    issues.append(f"{feed}: the rows' gaps ({len(gaps)}, the smallest {step} s) are not whole numbers of any interval "
                  f"length PJM uses ({', '.join(f'{s} s' for s in KNOWN_SECONDS)}); kept the assumed {assumed} s, so the "
                  "rows between are missing")
    return assumed


def series_kind(seconds: int | None) -> str | None:
    """The timeline interval kind for a regular length (for gap checks), or None."""
    return {300: "5min", 900: "15min", 3600: "hourly"}.get(seconds or 0)


def day_cell(c: dict[str, str], name: str, where: str) -> date | None:
    v = c.get(name, "").strip()
    return stamp(v, where).date() if v else None


def require(c: dict[str, str], names: Sequence[str], where: str) -> None:
    for n in names:
        if not c.get(n, "").strip():
            raise AdapterError(where, f"{n} is empty")
