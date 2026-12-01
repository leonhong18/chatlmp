"""CAISO's exactness ladder: what each rung scores, its bars and how to read them.

**Hard and report-only.** A bar is hard only where it follows from how the files are written (*verified*): it sits in
`Rung.config["bars"]`, so `markets.backcast` fails on it. A bar marked *inferred* has not been measured; it is returned by
`report_only()` and does not gate, and the rung's text says so. Reaching a report-only bar on your own files is what would
promote it. Every bar's status and evidence are in `bar_specs()`. On synthetic fixtures the tests assert the known answer,
not these bars. No result from real files ships with the package.

| Rung | Metric | Bar | Status |
|---|---|---|---|
| E0 | `identity`: LMP − (MCE + MCC + MCL + MGHG), five published items | max ≤ $0.00002 (`data.oasis.IDENTITY_TOLERANCE`) | **verified** by the format's arithmetic, not by a measurement on real days: four components each rounded to five decimals sum to the LMP within that tolerance |
| E0 | `energy`: spread of MEC within a BAA and interval | max ≤ one rounding step | inferred: the node-to-BAA reading is inferred |
| E0 | `aggregate:*`: hubs and LAPs recomputed from members | max ≤ $0.01 | inferred: weights unpublished, priced inside the optimization |
| E1 | `congestion_heldout`, `loss_heldout` | median ≤ $0.01, p99 ≤ $0.05 | inferred: not measured, and H14 (the visibility gap) |
| E2 | `lambda:*`, uncongested hours | median ≤ $3 | inferred, not measured |

**E0 sources.** `dam_lmp` is the default; a call that names no source reads it, so the
Markets view's panels stay valid. The real-time sources are `extra_sources`, picked with `--source`. They have no measured
bar, so each has empty `bars` and nothing gates them: `report_only(r, "E0", measured=False)` is every E0 bar.

**Hour classes.** Flagged > scarcity (MEC at the soft bid cap or above, or a penalty-priced dual) > uncongested (no binding
constraint) > peak > normal. Peak is the WECC on-peak convention (hour ending 7 to 22, Monday to Saturday; no holidays):
a way to group the scores, not a CAISO rule, and it gates nothing. No window is flagged yet: none has been measured, and
adding one is a dated line in `FLAGGED` with its reason.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from typing import Literal

from chatlmp_markets import Rung

from .. import files as F
from ..data.oasis import DECIMALS, IDENTITY_TOLERANCE
from ..tables import Reader

# What the published files are rounded to (five decimals: the published file format, `data.oasis`).
ROUNDING = 10.0 ** -DECIMALS
# The identity tolerance is `data.oasis.IDENTITY_TOLERANCE` (five-decimal rounding of the parts). A guard as small as
# the shared engine's own keeps floating-point noise out of the identity.
IDENTITY_GUARD = 1e-9
E0_SOURCE = "dam_lmp"
RT_SOURCES = ("hasp_lmp", "fmm_lmp", "rtd_lmp")
# Each E0 source's product (`provider.PRICE_PRODUCTS`, `files.PRODUCTS`); its interval length is the product's granularity.
SOURCE_PRODUCTS = {"dam_lmp": "dam-lmp-grp", "fmm_lmp": "fmm-lmp-apnodes", "rtd_lmp": "rtd-lmp-apnodes",
                   "hasp_lmp": "hasp-lmp-apnodes"}
_MINUTES = {"5min": 5, "15min": 15, "hourly": 60}


def interval_minutes(source: str) -> int:
    """The interval length of an E0 source's file, from its product's granularity: 60 (day-ahead), 15 (HASP, FMM), 5
    (RTD). E0 measures a day's coverage against it."""
    gran = F.BY_KEY[SOURCE_PRODUCTS[source]].granularity
    return _MINUTES[gran]
# Windows no score may enter a bar from, as (first day, last day, why): empty until one is measured.
FLAGGED: tuple[tuple[date, date, str], ...] = ()
PEAK_HOURS = tuple(range(7, 23))  # hours ending 7 to 22
PEAK_DAYS = (0, 1, 2, 3, 4, 5)  # Monday to Saturday
CLASSES = ("uncongested", "normal", "peak", "scarcity", "flagged")
Status = Literal["verified", "inferred"]


@dataclass(frozen=True)
class BarSpec:
    """One bar of the ladder: `status` decides whether it gates (`hard`) or is reported only."""

    rung: str
    metric: str
    stat: str
    le: float
    status: Status
    evidence: str
    min_n: int = 1
    classes: tuple[str, ...] | None = None

    @property
    def hard(self) -> bool:
        return self.status == "verified"

    def config(self) -> dict:
        out = {"stat": self.stat, "le": self.le, "min_n": self.min_n, "status": self.status}
        if self.classes is not None:
            out["classes"] = list(self.classes)
        return out


def classifier(r: Reader) -> dict:
    """The hour-class config every rung carries (`backcast.HourClassifier.from_config`)."""
    return {"base": "PT", "peak_hours": list(PEAK_HOURS), "peak_days": list(PEAK_DAYS),
            "scarcity_price": r.number("bid.energy.soft_cap"), "flagged": [[a, b] for a, b, _ in FLAGGED]}


def bar_specs(r: Reader) -> tuple[BarSpec, ...]:
    """Every bar of CAISO's ladder, read from the tables by key."""
    tol = IDENTITY_TOLERANCE
    return (
        BarSpec("E0", "identity", "max", tol, "verified",
                "the four published components, each rounded to five decimals, sum to the published LMP within this "
                "tolerance: a reading check of published files, not a comparison with a computed price; nodes at $0 in "
                "every item are dropped"),
        BarSpec("E0", "energy", "max", ROUNDING, "inferred",
                "per-BAA MEC, one value per BAA-interval; the node-to-BAA reading is inferred from that same energy price, "
                "so only the located nodes test it (provider, \"Areas\")"),
        BarSpec("E0", "aggregate:*", "max", 0.01, "inferred",
                "hubs and LAPs are priced inside the optimization and their weights are not published"),
        BarSpec("E1", "congestion_heldout", "median", 0.01, "inferred",
                "PTDF regression on published shadow prices; visibility gap H14; not measured"),
        BarSpec("E1", "congestion_heldout", "p99", 0.05, "inferred",
                "PTDF regression on published shadow prices; visibility gap H14; not measured"),
        BarSpec("E1", "loss_heldout", "median", 0.01, "inferred", "constant MCL/MCE loss factors; not measured"),
        BarSpec("E1", "loss_heldout", "p99", 0.05, "inferred", "constant MCL/MCE loss factors; not measured"),
        BarSpec("E2", "lambda:*", "median", 3.0, "inferred", "\"a few dollars\" per BAA, not measured",
                min_n=20, classes=("uncongested",)),
    )


def _bars(r: Reader, rung: str) -> dict:
    return {b.metric: b.config() for b in bar_specs(r) if b.rung == rung and b.hard}


def report_only(r: Reader, rung: str, *, measured: bool = True) -> tuple[BarSpec, ...]:
    """The bars of `rung` that are stated but do not gate yet; all of them for a source no bar was measured on."""
    return tuple(b for b in bar_specs(r) if b.rung == rung and not (b.hard and measured))


_E1_CHECKS = {"congestion_heldout": "congestion", "loss_heldout": "losses"}


def report_only_checks(r: Reader, rung: str) -> tuple[str, ...]:
    """The shared E1 checks (`E1Spec.report_only`) whose bars are all inferred here: scored and reported, never a
    reason, until a bar is measured (`bar_specs`). The same residuals then mean the same in every market."""
    soft = {_E1_CHECKS[b.metric] for b in bar_specs(r) if b.rung == rung and b.metric in _E1_CHECKS and not b.hard}
    hard = {_E1_CHECKS[b.metric] for b in bar_specs(r) if b.rung == rung and b.metric in _E1_CHECKS and b.hard}
    return tuple(c for c in ("congestion", "losses") if c in soft and c not in hard)


def _status_text(r: Reader, rung: str) -> str:
    hard = sorted({b.metric for b in bar_specs(r) if b.rung == rung and b.hard})
    soft = sorted({b.metric for b in bar_specs(r) if b.rung == rung and not b.hard})
    return (f"hard: {', '.join(hard) or 'none'}; report-only until measured: "
            f"{', '.join(soft) or 'none'}")


def rungs(r: Reader) -> tuple[Rung, ...]:
    """The ladder of `Market.ladder`, E0 to E4."""
    total = r.text("component.oasis_item.lmp")
    lag = r.key("data.pub_bid.lag_days")
    ghg_switch = r.key("component.dam.MGHG.nonzero_possible")
    tol = IDENTITY_TOLERANCE
    entry = {"price": total, "rounding": ROUNDING, "tolerance": tol + IDENTITY_GUARD, "area": "area"}
    clf = classifier(r)
    return (
        Rung("E0", "max |LMP - (MCE + MCC + MCL + MGHG)| per node-interval (five published items); one MEC per "
                   "BAA-interval; hubs and LAPs recomputed from members",
             f"{_status_text(r, 'E0')} (identity within ${tol:.5f}: the parts are published to five decimals)",
             ("prices with components",),
             {"sources": ({"source": E0_SOURCE, **entry, "interval_minutes": interval_minutes(E0_SOURCE)},),
              "default_source": E0_SOURCE,
              "extra_sources": tuple({"source": s, **entry, "interval_minutes": interval_minutes(s), "bars": {}}
                                     for s in RT_SOURCES),
              "bars": _bars(r, "E0"), "classifier": clf, "tolerance_basis": "data.oasis.IDENTITY_TOLERANCE",
              "dam_ghg_switch_key": ghg_switch,
              "constraints_complete": False,  # an hour with no published row can still carry congestion (H14)
              "total_item": r.key("component.oasis_item.lmp"),
              "checks": ("identity", "one_energy_per_area", "aggregate_recompute")}),
        Rung("E1", "held-out residual of MCC and MCL (median, p99); MCL/MCE loss factors stable across hours",
             f"{_status_text(r, 'E1')}. PTDF regression on published shadow prices (keyed constraint and cause); "
             "constraints inside EDAM BAAs are not all published (H14), and backcast.e1.visibility flags those BAAs",
             ("E0", "binding constraints with shadow prices (PRC_NOMOGRAM, PRC_RTM_NOMOGRAM, PRC_RTM_FLOWGATE)"),
             {"method": "regress", "holdout_every": 4, "shadow_sign": 1, "min_mu": 1.0, "min_energy": 1.0,
              "rounding": ROUNDING, "allow_unidentified": True, "congestion_median": 0.01, "congestion_p99": 0.05,
              "loss_median": 0.01, "loss_p99": 0.05,
              # the residual bars are inferred, not measured (`bar_specs`): scored and reported, never a reason
              "report_only": report_only_checks(r, "E1"), "classifier": clf, "bars": _bars(r, "E1")}),
        Rung("E2", "|dMEC| per BAA by hour class (median, MAE, p90); the published aggregates by hour class; AS price "
                   "MAE; prices from the scheduling and pricing run pair",
             f"{_status_text(r, 'E2')}. Inferred, untested: a few $/MWh in uncongested hours",
             ("masked bids (PUB_DAM_GRP) at the disclosure lag", "day-ahead demand forecast",
              "AS requirements", "commitment inferred"),
             {"offer_lag_key": lag, "per": "area", "hour_classes": CLASSES, "two_run_pricing": True,
              "classifier": clf, "bars": _bars(r, "E2")}),
        Rung("E3", "hub and DLAP |dLMP| against a congestion-frozen control",
             "approximate nodal what-if only: offers have no location",
             ("E2", "a calibrated network slice"), {"locations": ("hub", "lap")}),
        Rung("E4", "per-interval |dMEC| in the FMM and RTD, with look-ahead",
             "optional (P2): real-time offers are disclosed on the same lag",
             ("real-time masked bids (PUB_RTM_GRP)", "RT requirements", "multi-interval look-ahead"),
             {"processes": ("fmm", "rtd"), "rtd_intervals_key": r.key("rtm.rtd.intervals_max"),
              "rtd_horizon_key": r.key("rtm.rtd.horizon_max_min")}),
    )


__all__ = ["BarSpec", "CLASSES", "E0_SOURCE", "FLAGGED", "ROUNDING", "RT_SOURCES", "SOURCE_PRODUCTS", "bar_specs",
           "classifier", "interval_minutes", "report_only", "report_only_checks", "rungs"]
