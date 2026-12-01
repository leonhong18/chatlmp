"""MISO's exactness ladder: rungs, bars, hour classes and flagged windows.

**Which bars are hard.** Each rung's target is labelled `verified` (a check that follows from how MISO defines its
prices and can fail on a filed file) or `inferred` (a reasoned target, not yet run), and an unlabelled one has no
measurement behind it. A `verified` bar is hard on recorded days: it goes in `Rung.config["bars"]`, where
`markets.backcast` fails it. Everything else is report-only until measured (`report_only(rung)`): E1 and E2 are in that
group, and the hub recompute too (hub members are not public, so no bar is measured for it; the E0 rung sets the shared
`aggregates_report_only`, so a hub its members miss is a note, never a reason). On synthetic fixtures the tests assert
the known answer instead of any bar.

| Rung | Metric | Label | Kind |
|---|---|---|---|
| E0 | `identity`: LMP = MEC + MLC + MCC | true by construction (MEC is derived as the remainder) | report-only |
| E0 | `energy`: one MEC per interval | verified: MEC is one price at the reference, so every CPNode's must agree | hard |
| E0 | `aggregate:*`: hub = equal-weight mean of members | not measured (members not public) | report-only |
| E1 | `congestion_heldout`, `loss_heldout` | no label; MCC regression and MLSF by division, not measured | report-only |
| E2 | `lambda:*` in uncongested and normal hours | inferred, "within a few $/MWh" | report-only, local only |

**E2 is local only.** It compares a re-cleared energy price with the MEC in the user's own MISO files, on the user's
machine. MISO's terms rule out a published price comparison, so E2 is never a bar, never part of a verification label
(MISO is at most "matched, not price-verified"), and its results are not for publication.

**What E0 can and cannot see.** MISO publishes LMP, MCC and MLC, and MEC is their remainder, so the identity cannot
fail (it is reported, never a bar) and the one test is that MEC is one value per interval, which needs at least two
locations in an interval (`data.MisoData.prices` refuses a file with fewer). Swapped MCC and MLC columns fail the
unconstrained check where both constraint reports are filed (congestion where nothing binds). A constant offset on
every LMP, and every MCC reversed together with its shift factors, leave every published relation intact: no check on
the published prices alone can see them, and the parsers read each component by the file's own label.

**E1 is report-only** (`E1Spec.report_only`): its residual bars are the shared defaults, not a measurement, so they are
scored and reported but never a reason, and E1's verdict is "not checked" unless a check that does not need a measured
bar fails (a wrong shadow-price sign, shift factors not identified, a repeated binding row). `pool_days` fits each day
with the price day before it: one day holds 18 training hours, too few to identify a day with more than 18 binding
constraints. Two days hold 42, and assume the shift factors held across them. k = 2 is the least that pools; it
is not measured on recorded days (none may be read here), only on the synthetic world, whose congested day of 24
constraints is identified at k = 2 and not at k = 1 (`tests/test_e1_pooled.py`).

**Hour classes** are the shared five (`backcast.HOUR_CLASSES`). MISO's two extra exclusions are both `flagged`, so
they never enter a bar: a day in `FLAGGED_WINDOWS`, and an hour with an ELMP effect, where ex-post MEC differs from
ex-ante MEC by more than `ELMP_FLAG_USD` (E2 re-clears the ex-ante dispatch price; ELMP moves the settled one).

**Sources.** Rung E0's one `sources` entry is the default, `SCORING_SOURCE`, the ex-ante DA file: the published shadow
prices are read against it in E1, and E2 is reported against its MEC (local only, above). The other sources in
`ALL_SOURCES` are the rung's
`extra_sources`: a call without `--source` and the shared Markets view read the default, and `--source` reads any of
them, the same E0 identity on its own columns. Binding constraints exist only for the default
(`data.MisoData.constraints`), so E1 on another source is refused.

`ELMP_FLAG_USD` and the bar numbers are this ladder's own definitions, not market rules, so they live here and not in
the parameter tables.
"""
from __future__ import annotations

from datetime import date

from chatlmp_markets import Rung
from chatlmp_markets.backcast import HOUR_CLASSES

from ..rules.decompose import rounding
from ..tables import latest, starts, value

SCORING_SOURCE = "da_exante_lmp"  # the one source the E0 rung names; module docstring
ALL_SOURCES = ("da_exante_lmp", "da_expost_lmp", "rt_lmp_prelim", "rt_lmp_final", "rt_5min_expost_lmp")
EX_POST_SOURCES = ("da_expost_lmp", "rt_lmp_final", "rt_5min_expost_lmp")  # ELMP prices: these settle
EX_ANTE_SOURCES = tuple(s for s in ALL_SOURCES if s not in EX_POST_SOURCES and s != "rt_lmp_prelim")
PRICE_COLUMN = "LMP"

BASE = "EST"
FLAGGED_WINDOWS: tuple[tuple[date, date], ...] = ()  # known-bad windows; none is known for MISO yet
ELMP_FLAG_USD = 1.0  # an hour is flagged when |ex-post MEC - ex-ante MEC| exceeds this ($/MWh)
E2_CLASSES = ("uncongested", "normal")  # where E2's target applies
# each source's interval length (E0Spec.interval_minutes): the hourly files and the five-minute zip
INTERVAL_MINUTES = {"da_exante_lmp": 60, "da_expost_lmp": 60, "rt_lmp_prelim": 60, "rt_lmp_final": 60,
                    "rt_5min_expost_lmp": 5}
E1_REPORT_ONLY = ("congestion", "losses")  # module docstring, "E1 is report-only"
E1_POOL_DAYS = 2  # module docstring: the least k that pools; not measured on recorded days

HARD, REPORT_ONLY = "hard", "report_only"


def bars() -> dict[str, dict[str, dict]]:
    """{rung: {metric: bar}}: every bar with its label and kind (module docstring)."""
    half = rounding() / 2
    return {
        "E0": {
            "identity": {"stat": "max", "le": half + 1e-6, "min_n": 1, "kind": REPORT_ONLY, "label": "by construction",
                         "why": "MISO publishes no MEC: MEC is derived as LMP - MLC - MCC, so LMP = MEC + MLC + MCC "
                                "holds for any file and tests nothing; one MEC per interval is E0's test"},
            "energy": {"stat": "max", "le": half + 1e-6, "min_n": 1, "kind": HARD, "label": "verified",
                       "why": "a deviation from the midrange within the E0 tolerance, so a one-cent spread is half a "
                              "cent"},
            "aggregate:*": {"stat": "max", "le": 0.01, "min_n": 1, "kind": REPORT_ONLY, "label": "not measured",
                            "why": "hub membership is not public, so no hub recompute has been measured"},
        },
        "E1": {
            "congestion_heldout": {"stat": "median", "le": 0.01, "min_n": 1, "kind": REPORT_ONLY, "label": "no label",
                                   "why": "the method is stated, not a measured residual"},
            "loss_heldout": {"stat": "median", "le": 0.01, "min_n": 1, "kind": REPORT_ONLY, "label": "no label",
                             "why": "MLSF is exact by division within an interval; held out it depends on dispatch"},
        },
        "E2": {
            "lambda:*": {"stat": "median", "le": 3.0, "min_n": 1, "classes": list(E2_CLASSES), "kind": REPORT_ONLY,
                         "label": "inferred", "why": "a reasoned target: MEC within a few $/MWh, not yet run"},
        },
    }


def _hard(rung: str) -> dict:
    return {m: {k: v for k, v in b.items() if k in ("stat", "le", "min_n", "classes")}
            for m, b in bars()[rung].items() if b["kind"] == HARD}


def report_only(rung: str) -> dict:
    """The report-only bars of a rung: reported beside the scoreboard, never failed."""
    return {m: b for m, b in bars().get(rung, {}).items() if b["kind"] == REPORT_ONLY}


def classifier() -> dict:
    """The hour classifier for E0 and E1 (`backcast.HourClassifier.from_config`). E2's has more (`e2`)."""
    return {"base": BASE, "flagged": tuple((a.isoformat(), b.isoformat()) for a, b in FLAGGED_WINDOWS)}


def ladder(day: date) -> tuple[Rung, ...]:
    """The rungs in force on `day`, with MISO's bars."""
    r = rounding()
    switch = starts("voll.pricing")[-1]
    common = {"settles": value("elmp.settlement_price", day), "settling_sources": EX_POST_SOURCES,
              "parameter_switches": tuple(starts("voll.pricing")[1:])}
    return (
        Rung("E0", "derived MEC (LMP - MLC - MCC) is one value per interval across CPNodes; each trading hub is the "
                   "equal-weight mean of its members",
             "one MEC per interval within the published rounding (hard, verified); the identity is reported only (true "
             "by construction: MEC is derived); hub within $0.01 where members are known (report-only)",
             ("prices with components", "registry:hub_members"),
             {"sources": ({"source": SCORING_SOURCE, "price": PRICE_COLUMN, "rounding": r,
                           "interval_minutes": INTERVAL_MINUTES[SCORING_SOURCE]},),
              "extra_sources": tuple({"source": s, "price": PRICE_COLUMN, "rounding": r,
                                      "interval_minutes": INTERVAL_MINUTES[s]}
                                     for s in ALL_SOURCES if s != SCORING_SOURCE),
              # the hub recompute is report-only (module docstring): the shared switch, every source's
              "aggregates_report_only": True,
              "bars": _hard("E0"), "report_only": report_only("E0"), "classifier": classifier(), **common}),
        # E1Spec refuses keys it does not know, so this config holds only its fields, the bars and the classifier.
        Rung("E1", "held-out MCC and MLC residuals from fitted shift factors and loss factors (MLSF = -MLC / MEC); "
                   "the RDT's duals are regressed with the binding constraints",
             "median and p99 residual by month; constraint-registry coverage by shadow-price mass (report-only: "
             "ladder.report_only)",
             ("E0", "binding constraints with shadow prices (da_bc, rt_bc)", "RDT shadow prices (da_pbc, rt_pbc)"),
             {"method": "regress", "shadow_sign": -1, "rounding": r, "report_only": E1_REPORT_ONLY,
              "pool_days": E1_POOL_DAYS, "bars": {}, "classifier": classifier()}),
        Rung("E2", "regional (North, Central, South) MEC re-clear from masked offers with the RDT, against ex-ante "
                   "prices; commitment inferred from published aggregates",
             "median, MAE and p90 |dMEC| by hour class, split at the parameter switch (report-only until measured); "
             "ex-post prices are never scored",
             ("masked cleared offers and bids (published region only)", "published aggregates by region",
              "commitment inferred"),
             {"bars": {}, "report_only": report_only("E2"), "hour_classes": HOUR_CLASSES, "split_on": switch,
              "scored_against": SCORING_SOURCE, "elmp_flag_usd": ELMP_FLAG_USD,
              "offer_lag_months": value("data.offer_posting_delay_months", day), **common}),
        Rung("E3", "nodal re-clear with published binding constraints on the reconstructed network",
             "hub and zone |dLMP| against a congestion-frozen control",
             ("E2", "a calibrated network slice"), {"hour_classes": HOUR_CLASSES, **common}),
        Rung("E4", "real-time five-minute replay (single interval, no dispatch look-ahead)",
             "per-interval |dMEC| by hour class",
             ("RT 5-minute prices", "RT binding constraints"),
             {"interval_minutes": value("rt.dispatch_interval_minutes", day), "look_ahead": "none", **common}),
    )


__all__ = ["ALL_SOURCES", "BASE", "E1_POOL_DAYS", "E1_REPORT_ONLY", "E2_CLASSES", "ELMP_FLAG_USD", "EX_ANTE_SOURCES",
           "EX_POST_SOURCES", "FLAGGED_WINDOWS", "HARD", "INTERVAL_MINUTES", "PRICE_COLUMN", "REPORT_ONLY",
           "SCORING_SOURCE", "bars", "classifier", "ladder", "report_only"]
