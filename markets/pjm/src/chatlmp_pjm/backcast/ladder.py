"""PJM's ladder config: the rungs, their bars and hour classes, and which bars bind.

**Which bars bind.** Each target is labelled *verified* (measured on real files) or *inferred* (reasoned, not yet
run). A verified bar is hard on saved days. An inferred one is report-only until measured. Every PJM target is
inferred today: no real price file has been read, so `Rung.config["bars"]`, which the shared
scoreboard enforces, stays empty. `TARGETS` holds every bar with its status; when a target is measured, flip its
`status` and the bar turns hard by itself. On synthetic fixtures the tests assert the known answer instead.

**What fails a day anyway.** The bars are the scoreboard's; E0 and E1 also have checks of their own in the shared
method, which give reasons whatever the bars say: E0's identity, single energy price, aggregates and coverage, and E1's
held-out residual against `E1Spec`'s bars, which PJM sets from the E1 targets (`e1_residual_bars`). "Report-only" means
one thing in every market, `E1Spec.report_only` (scored and noted, never a reason), and PJM does not set it, so its E1
fails a day whose residuals exceed the targets. E2 has no check of its own: with no hard bar it is "not checked"
(`ok` None), never a pass.

| Rung | Target | Status |
|---|---|---|
| E0 | identity and hub recompute to the cent, one system energy price per interval | inferred (PJM publishes each component and the hub factors) |
| E1 | held-out congestion and loss residual, median $0.01, p99 $0.05 | inferred |
| E2 | median abs(delta system energy price) of $1-3 in unconstrained hours | inferred, low-medium confidence (no PJM day re-cleared yet) |

**Hour classes** (`classifier`): PJM's on-peak hours are the shared default (hour ending 8 to 23, Monday to Friday);
an hour is `scarcity` when its system energy price reaches the first reserve penalty step, $850
(`reserve_curve.step1_penalty_factor`: a step-1 shortage puts at least that in the price), or a published shadow
price equals the DA pricing penalty.

**Flagged windows** (`FLAGGED`): days left out of every bar. None is listed: nothing has been measured on real data.
A window goes here, with its reason, when a recorded day shows one.

The rungs' sources and columns: E0's `sources` holds the day-ahead source, which is `default_source`, so a call that names
none stays valid and reads day ahead; `extra_sources` holds the real-time ones (`RT_SOURCES`), reached by `--source`.
`PjmData.constraints` reads each source's own binding constraints.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from chatlmp_markets import Rung
from chatlmp_markets.backcast import Bar, HourClassifier, score

from ..data.dataminer import FEEDS

# (first day, last day, reason)
FLAGGED: tuple[tuple[str, str, str], ...] = ()

DA_SOURCE = "da_hrl_lmps"
RT_SOURCES = ("rt_hrl_lmps", "rt_fivemin_hrl_lmps")
ROUNDING = 0.01
AGGREGATE_TOLERANCE = 0.01


@dataclass(frozen=True)
class Target:
    """One bar: `stat` of |error| over `classes` (None: every class but flagged) at most `le`. `status` is design
    §8's label."""

    rung: str
    metric: str
    stat: str
    le: float
    status: Literal["verified", "inferred"]
    why: str
    classes: tuple[str, ...] | None = None
    min_n: int = 1

    def bar(self) -> Bar:
        return Bar(self.rung, self.metric, self.stat, self.le, self.min_n, self.classes)


TARGETS: tuple[Target, ...] = (
    Target("E0", "identity", "max", 0.01, "inferred", "components sum to the LMP within the published rounding"),
    Target("E0", "energy", "max", 0.01, "inferred", "one system energy price per interval"),
    Target("E0", "aggregate:hub.*", "max", 0.01, "inferred", "hubs recomputed from the published factors"),
    Target("E0", "aggregate:interface.*", "max", 0.01, "inferred", "interfaces recomputed from the published weights"),
    Target("E1", "congestion_heldout", "median", 0.01, "inferred", "shift factors from congestion / shadow price"),
    Target("E1", "congestion_heldout", "p99", 0.05, "inferred", "shift factors from congestion / shadow price"),
    Target("E1", "loss_heldout", "median", 0.01, "inferred", "loss sensitivities from the loss component"),
    Target("E1", "loss_heldout", "p99", 0.05, "inferred", "loss sensitivities from the loss component"),
    Target("E2", "lambda:PJM", "median", 3.0, "inferred", "$1-3 median in unconstrained hours (low-medium confidence)",
           ("uncongested",)),
)


def hard_bars(rung: str) -> dict:
    """The verified bars of a rung, in the shape `Rung.config["bars"]` holds."""
    out = {}
    for t in TARGETS:
        if t.rung == rung and t.status == "verified":
            out[t.metric] = {"stat": t.stat, "le": t.le, "min_n": t.min_n,
                             **({"classes": list(t.classes)} if t.classes else {})}
    return out


E1_RESIDUAL = {("congestion_heldout", "median"): "congestion_median", ("congestion_heldout", "p99"): "congestion_p99",
               ("loss_heldout", "median"): "loss_median", ("loss_heldout", "p99"): "loss_p99"}


def e1_residual_bars() -> dict:
    """The residual bars E1's own check enforces (`E1Spec.congestion_median`, ...), from `TARGETS`, so the numbers the
    rung fails a day on are the targets' (one meaning of "report-only", `E1Spec.report_only`, which PJM does not set)."""
    return {E1_RESIDUAL[(t.metric, t.stat)]: t.le for t in TARGETS if t.rung == "E1" and (t.metric, t.stat) in E1_RESIDUAL}


def report_bars(rung: str | None = None) -> list[Bar]:
    """The inferred bars: scored and reported, never failing a run."""
    return [t.bar() for t in TARGETS if t.status == "inferred" and (rung is None or t.rung == rung)]


def report(frame, market: str = "pjm", rung: str | None = None):
    """A `Scoreboard` of a scored frame (`rows_for_scoreboard`, `from_rows`) against the inferred targets."""
    return score(frame, market, report_bars(rung))


def classifier_config(scarcity_price: float) -> dict:
    return {"base": "EPT", "scarcity_price": float(scarcity_price),
            "flagged": [[a, b] for a, b, _ in FLAGGED]}


def classifier(scarcity_price: float | None = None) -> HourClassifier:
    """The hour classifier; `scarcity_price` defaults to the newest `reserve_curve.step1_penalty_factor`."""
    if scarcity_price is None:
        from ..tables import table

        scarcity_price = table().history("reserve_curve.step1_penalty_factor")[-1].value
    return HourClassifier.from_config(classifier_config(float(scarcity_price)))


def rungs(r, day, price_files: tuple[str, ...], switch_keys: tuple[str, ...]) -> tuple[Rung, ...]:
    """The ladder as `Market.ladder` holds it (`r` a `tables.Reads`). Only E0 carries the switch dates: E1's config
    is checked by `E1Spec`, which takes no other keys."""
    for k in switch_keys:
        r.ref(k)
    aggregates = (r.ref("model_file.hub_definitions"), r.ref("model_file.aggregate_definitions"),
                  r.ref("model_file.interface_definitions"))
    clf = classifier_config(r.structure("reserve_curve.step1_penalty_factor", day))

    def e0_spec(source: str) -> dict:
        # the interval length is the feed's (Data Miner feed list, `data/dataminer.py` FEEDS): 60 day ahead and for
        # the hourly real-time prices, 5 for the five-minute ones, so a day cut to a fraction of its intervals fails
        return {"source": source, "price": f"total_lmp_{'da' if source == DA_SOURCE else 'rt'}", "rounding": ROUNDING,
                "aggregate_tolerance": AGGREGATE_TOLERANCE, "interval_minutes": FEEDS[source].seconds // 60}

    return (
        Rung("E0", "|LMP - (system energy + congestion + loss)| per pnode-interval; hub, zone and interface LMPs "
                   "recomputed from bus LMPs and their weights",
             "the rung's own checks fail a day (the identity within the published rounding, one system energy price, "
             "aggregates within $0.01, the day's coverage); the ladder's targets are report-only (inferred) scores",
             tuple(price_files) + aggregates,
             {"sources": [e0_spec(DA_SOURCE)], "default_source": DA_SOURCE,
              "extra_sources": [e0_spec(s) for s in RT_SOURCES], "classifier": clf, "bars": hard_bars("E0"),
              "switch_dates": tuple(switch_keys)}),
        Rung("E1", "held-out residual of the congestion and loss components (median, p99)",
             "the rung's own check fails a day whose held-out congestion or loss residual exceeds the targets' median "
             "$0.01 and p99 $0.05 (inferred, not yet measured: E1Spec.report_only is not set, so they are enforced); "
             "the ladder's targets are also report-only (inferred) scores",
             ("da_hrl_lmps", "da_marginal_value", "rt_marginal_value", r.ref("model_file.contingency_list")),
             {"shadow_sign": 1, "classifier": clf, "bars": hard_bars("E1"), **e1_residual_bars()}),
        Rung("E2", "median, MAE and p90 of |delta system energy price| by hour class; the published aggregates",
             "not checked (no check of its own and no hard bar): the target, median $1-3 in unconstrained hours, is "
             "report-only (inferred, low-medium confidence)",
             ("energy_market_offers", "hrl_dmd_bids", "da_reserve_market_results", "da_hrl_lmps", "da_marginal_value"),
             {"offers": "masked", "offer_lag": r.ref("access.masked_offer_lag"),
              "offer_attribution": r.ref("access.masked_offer_attribution"), "commitment": "inferred",
              "hour_classes": ("uncongested", "normal", "peak", "scarcity", "flagged"), "classifier": clf,
              "bars": hard_bars("E2"), "switch_dates": tuple(switch_keys)}),
        Rung("E3", "hub and zone |delta LMP| against the congestion-frozen control",
             "limited: masked offers cannot be placed on nodes",
             ("energy_market_offers", "da_marginal_value"), {"switch_dates": tuple(switch_keys)}),
    )


__all__ = ["AGGREGATE_TOLERANCE", "DA_SOURCE", "FLAGGED", "ROUNDING", "RT_SOURCES", "TARGETS", "Target", "classifier",
           "classifier_config", "hard_bars", "report", "report_bars", "rungs"]
