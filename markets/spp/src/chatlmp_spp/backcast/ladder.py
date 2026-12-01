"""SPP's back-cast ladder: what each rung scores, its bars and whether each bar is hard, its hour classes and flagged
windows, and the harness's configuration.

The bars are this package's acceptance criteria, not SPP market parameters, so they live here and not in `params/`.
SPP's rules (the formula, the intervals) come from the tables; the published file format (the price columns, their
rounding, the time column) from `files.py`; the hubs from the user's own `Hub_Definitions.csv`, never from the package.
No bar here is a figure measured on SPP's files: the package ships none (no SPP price, and nothing derived from one).

**Rule bars and inferred targets.** A `rule` bar follows from a published rule alone and goes in `Rung.config["bars"]`, so
the scoreboard and `markets.backcast` fail on it: E0's identity (LMP = MEC + MLC + MCC within the published rounding) and
its energy check (one MEC per area and interval, within the published rounding). An `inferred` target is report-only
until it is measured on the user's own files: it stays out of `config["bars"]` and is listed in `BAR_STATUS` (and, for
E2, in `config["report_only"]`). `bar_status()` lists every one.
- E0's hubs are recomputed from the user's own `Hub_Definitions.csv` weights, scored and listed, but report-only
  (`aggregates_report_only`, the shared switch for a market whose hub recompute has no measured bar): a miss is a note,
  never a reason. No hub residual is documented (`HUB_RESIDUAL` is empty).
- E1's residuals would also meet the shared check's own default bars, which a report-only target must not fail, so the
  E1 rung names both of its checks in `report_only` (`E1_REPORT_ONLY`): scored and reported in a note, never a reason,
  and E1's verdict is "not checked" (`ok` None), never a pass, until a bar is measured.
- E2's target is a proposed one, not measured. E3 is not built yet.

**Four sources, one default.** The E0 rung's `sources` is `DEFAULT_SOURCE`, the DA settlement-location file with the day's
bus rows joined, and `extra_sources` the other three, so a generic op with no `--source` reads the default. `SppData` reads
each source with its own process's constraints. Each source states its own `bars`.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from chatlmp_markets import Component, Rung

from .. import files as F
from ..tables import Reader

DEFAULT_SOURCE = "da_lmp_by_location"
PRICE_SOURCES = ("da_lmp_by_location", "da_lmp_by_bus", "rtbm_lmp_by_location", "rtbm_lmp_by_bus")

# Hour classes (the shared scoreboard's). Precedence is the scoreboard's (flagged > scarcity > uncongested > peak > normal).
HOUR_CLASSES = ("uncongested", "normal", "peak", "scarcity", "flagged")
# Scarcity needs no dollar threshold: an hour with any VRL-priced constraint is penalty-priced, and so "scarcity".
SCARCITY_PRICE = None
# Known-bad windows, never in a bar. None is known for SPP yet; add (first day, last day) with the evidence beside it.
FLAGGED_WINDOWS: tuple[tuple[str, str], ...] = ()
PEAK_HOURS = tuple(range(8, 24))  # hour ending 08 to 23 CPT, Monday to Friday: the scoreboard's default
PEAK_DAYS = (0, 1, 2, 3, 4)

E1_REPORT_ONLY = ("congestion", "losses")  # `E1Spec.report_only`: both E1 checks are inferred targets, not yet measured
E2_TARGET_MEDIAN = (1.0, 3.0)    # $/MWh, after commitment inference, normal hours: a proposed target, not measured

# Documented per-hub residuals (`backcast.Aggregate.residual`): none. A residual would be a measurement on real files,
# which the package does not ship; the hub recompute is report-only instead (`AGGREGATES_REPORT_ONLY`).
HUB_RESIDUAL: dict[str, float] = {}
HUB_RESIDUAL_REASON = "documented hub residual (none is shipped: the hub recompute is report-only)"
AGGREGATES_REPORT_ONLY = True
# SPP posts a binding constraint's shadow price as a negative number on flowgate (FG) rows, so the canonical (positive)
# shadow price is the posted one negated. A market-area or phase-shifter row (MA, MCE) can post either sign.
# `SppData.constraints` marks those rows `either_sign` (the shared `EITHER_SIGN` column): they stay in the fit and skip only
# the sign test, which still holds every FG row. They are never marked `sign_bearing` false: the shared check would then
# leave them out of the fit and bias the flowgate shift factors.
SHADOW_SIGN = -1
EITHER_SIGN_TYPES = ("MA", "MCE")  # constraint types whose posted shadow price may carry either sign
# SPP's MEC column can carry neighbouring published values within one area-interval (each location's price is rounded on
# its own), so "one MEC per area-interval" holds to one published step each way. `E0Spec.rounding` is what the energy
# check reads; the identity keeps the published rule through `tolerance`.
MEC_SPREAD_STEPS = 2


@dataclass(frozen=True)
class BarStatus:
    """One bar of the ladder: hard ones are in `Rung.config["bars"]`, report-only ones are not."""

    rung: str
    metric: str
    stat: str
    le: float | None
    status: Literal["rule", "inferred"]
    hard: bool
    source: str


BAR_STATUS: tuple[BarStatus, ...] = (
    BarStatus("E0", "identity", "max", None, "rule", True, "the published rounding rule (four decimals) on LMP = MEC + MLC "
              "+ MCC, not a measurement"),
    BarStatus("E0", "energy", "max", None, "rule", True, "one MEC per area and interval (Protocols 4.5.3.1), to one "
              "published step each way"),
    BarStatus("E0", "aggregate:*", "max", None, "inferred", False, "hubs recomputed from the user's Hub_Definitions.csv "
              "weights: scored and listed, report-only until a bar is measured"),
    BarStatus("E1", "congestion_heldout", "median", None, "inferred", False, "MCC regression: target not measured"),
    BarStatus("E1", "loss_heldout", "median", None, "inferred", False, "MLSF: target not measured"),
    BarStatus("E2", "lambda:*", "median", 3.0, "inferred", False, "a proposed $1-3 median in normal hours after "
              "commitment inference, not measured (low to medium confidence)"),
)


def bar_status(rung: str | None = None) -> tuple[BarStatus, ...]:
    """Every bar of the ladder with whether it follows from a published rule (hard) or is an inferred target
    (report-only until measured)."""
    return tuple(b for b in BAR_STATUS if rung is None or b.rung == rung)


def classifier_config() -> dict:
    """`HourClassifier.from_config` input: hour classes read in CPT, a scarcity hour is one with a penalty-priced dual."""
    return {"base": "CPT", "peak_hours": list(PEAK_HOURS), "peak_days": list(PEAK_DAYS),
            "scarcity_price": SCARCITY_PRICE, "flagged": [list(w) for w in FLAGGED_WINDOWS]}


def interval_minutes(source: str) -> int:
    """A price source's interval length: 60 for the day-ahead files, 5 for RTBM (`data.lmp.PRODUCTS`). E0 checks a day's
    coverage against it, so a file cut to a few intervals fails rather than passing on what is left."""
    from ..data.lmp import PRODUCTS

    return next(seconds // 60 for src, seconds, _ in PRODUCTS.values() if src == source)


def source_spec(r: Reader, source: str) -> dict:
    """One E0 source's reading: the published total, its rounding, its interval length, and the `area` column the adapter
    adds (locations outside `Market.locations` belong to a BAA named in the file)."""
    return {"source": source, "price": F.PRICE_COLUMNS[0],
            "rounding": rounding(r) * MEC_SPREAD_STEPS, "tolerance": identity_bar(r), "area": "area",
            "interval_minutes": interval_minutes(source)}


def rounding(r: Reader) -> float:
    return 10.0 ** -F.PRICE_DECIMALS  # the published file format (files.py), the same on every day


def identity_bar(r: Reader) -> float:
    """Half a published step for the total and each of the three components, plus float slack: PriceSchema's rule."""
    return 4 * rounding(r) / 2 + 1e-9


def energy_bar(r: Reader) -> float:
    """One published step: the energy column's largest deviation from its area-interval midrange (`MEC_SPREAD_STEPS`)."""
    return rounding(r) * MEC_SPREAD_STEPS / 2 + 1e-9


def e0_bars(r: Reader) -> dict[str, dict]:
    """The hard E0 bars, both from the published rounding: identity and energy. The hubs have none (report-only)."""
    return {"identity": {"stat": "max", "le": identity_bar(r)}, "energy": {"stat": "max", "le": energy_bar(r)}}


def e2_report_only(areas: tuple[str, ...]) -> dict[str, dict]:
    """The inferred E2 targets: reported, never a hard bar (a proposed target, low to medium confidence, not measured)."""
    return {f"lambda:{a}": {"stat": "median", "le": E2_TARGET_MEDIAN[1], "classes": ["normal"], "status": "inferred"}
            for a in areas}


def ladder(r: Reader, components: tuple[Component, ...], hubs: tuple[str, ...]) -> tuple[Rung, ...]:
    """The rungs, configured from the day's tables, the market's components and hubs."""
    round_to = rounding(r)
    areas = r.items("area.ids")
    clf = classifier_config()
    return (
        Rung("E0", "|LMP - (MEC + MLC + MCC)| per location-interval; distinct MEC values per area-interval; hub LMP "
                   "recomputed from member pnodes with the registry weights",
             f"hard, from the published rules: every row within the published rounding ({round_to:g}); one MEC per area "
             "and interval, to one published step. The hubs are recomputed and listed, report-only: no hub bar is "
             "measured yet",
             needs=(*PRICE_SOURCES, "hub_definitions"),
             config={"sources": [source_spec(r, DEFAULT_SOURCE)],
                     "extra_sources": [{**source_spec(r, s), "bars": e0_bars(r)} for s in PRICE_SOURCES if s != DEFAULT_SOURCE],
                     "bars": e0_bars(r), "classifier": clf, "hubs": hubs,
                     "aggregates_report_only": AGGREGATES_REPORT_ONLY,
                     "formula": r.text("loss.lmp_formula"), "components": tuple(c.id for c in components),
                     "time_column": F.TIME_COLUMN}),
        Rung("E1", "held-out residual of MCC from shift factors regressed on published shadow prices (no energy term to "
                   "remove), and of MLC from loss factors (MLSF = -MLC/MEC); constraint coverage by shadow-price mass",
             "inferred, report-only until measured: median and p99 residual per component, with identifiability flags",
             needs=("da_lmp_by_bus", "rtbm_lmp_by_bus", "binding_constraints"),
             config={"method": "regress", "rounding": round_to, "allow_unidentified": True, "classifier": clf,
                     "shadow_sign": SHADOW_SIGN, "report_only": list(E1_REPORT_ONLY)}),
        Rung("E2", "|ΔMEC| per area by hour class, from a two-area copper plate on masked offers with commitment inferred "
                   "against the published aggregates per BAA (capacity available, generation, NSI, cleared reserve MW)",
             f"inferred, report-only until measured: a proposed median |ΔMEC| of ${E2_TARGET_MEDIAN[0]:g}-"
             f"{E2_TARGET_MEDIAN[1]:g} in normal hours",
             needs=("historical_offers", "market_clearing", "dc_tie_flow", "fleet"),
             config={"hour_classes": HOUR_CLASSES, "per_area": True, "commitment": "inferred",
                     "offer_lag_days": r.number("data.offer_disclosure_lag_days"),
                     "masked": r.flag("data.offer_disclosure_masked"), "report_only": e2_report_only(areas),
                     "classifier": clf}),
        Rung("E3", "hub |ΔLMP| from a nodal re-clear with published binding constraints as rows on the reconstructed "
                   "network, against the congestion-frozen control",
             "better than the congestion-frozen control at every hub", needs=("E2", "network_slice"),
             config={"hubs": hubs, "control": "congestion_frozen"}),
    )


__all__ = ["AGGREGATES_REPORT_ONLY", "BAR_STATUS", "BarStatus", "DEFAULT_SOURCE", "E1_REPORT_ONLY", "EITHER_SIGN_TYPES",
           "MEC_SPREAD_STEPS",
           "SHADOW_SIGN", "E2_TARGET_MEDIAN", "FLAGGED_WINDOWS", "HOUR_CLASSES", "HUB_RESIDUAL", "HUB_RESIDUAL_REASON",
           "PRICE_SOURCES", "bar_status", "classifier_config", "e0_bars", "e2_report_only", "energy_bar", "identity_bar",
           "interval_minutes", "ladder", "rounding", "source_spec"]
