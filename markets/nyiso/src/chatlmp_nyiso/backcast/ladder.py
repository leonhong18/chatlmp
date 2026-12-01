"""NYISO's back-cast ladder: the configuration of rungs E0 to E3.

The rung structure and the targets are this project's, not NYISO parameters, so they live
here rather than in `params/`. Every NYISO value a rung uses (identity tolerances, the reference row, the bid
disclosure rule, switch dates for flagged windows, the scarcity price) is read from the parameter tables. The
harness that scores the rungs is chatlmp-markets' back-cast harness (`chatlmp_markets.backcast`); it reads
`Rung.config`.

**Which bars are hard.** Each target is "verified" (the shared harness's word for a hard bar: this package's
tolerance, not a NYISO value, enforced on every filed day) or "inferred" (a reasoned target, report-only). No figure
measured on NYISO's files is kept here. `TERMS` states which is which for every rung:

| Rung | Hard on recorded days (verified) | Report-only until measured (inferred) |
|---|---|---|
| E0 | the identity on all four price sources | zones recomputed from load buses (fitted weights) |
| E1 | single-constraint read-off within this package's bar day ahead, at every bus inside New York (`READOFF_BAR`) | the real-time read-off (`readoff_spread_rt`); held-out congestion and loss residuals |
| E2 | none | λ_R median $0.10-0.50 in uncongested hours; generation, net interchange and the spinning-reserve MW held (fitted). The reserve price is not scored (`e2.py`, "Reserves") |
| E3 | none | not run here: needs the network slice (`network/`) |

A hard bar is a `Rung.config["bars"]` entry where `markets.backcast` can score it. The E0 rung lists all four price
sources with a `default_source`; a source other than the default carries its own `bars` (real time's tolerance is wider),
and `config["report_only"]` holds the targets not enforced. E1's read-off is in `TERMS` and `READOFF_BAR` only, because
the E1 rung config is read strictly as an `E1Spec`; its residual checks are report-only through
`E1Spec.report_only`, so `markets.backcast` scores and reports them and never makes them a reason.

**No bar that cannot fail.** NYISO's energy component is the reference row's price at the same stamp, broadcast to
every row (`rules.components`), so the shared "one energy price per interval" metric is zero by construction and is
not a bar. One reference price per interval is the reader's check: a second reference row at one stamp is an
`AdapterError` (a repeated location-interval), and the scorer fails the day on it. The fitted zones are not E0
aggregates (an `Aggregate.residual` wide open would be a check that cannot fail): `backcast.run` scores their recompute
report-only, outside the verdict.

**Interval lengths** (`interval_minutes`, which the shared E0 coverage check counts a day's intervals by): 60 for the
hourly day-ahead files and 5 for RTD. RTD intervals are irregular (RTD-CAM adds short ones), which only adds intervals:
a real-time file can hold more intervals than the 288 a five-minute day holds, never fewer when it is complete, so
coverage holds at 5. Stated, a file missing every other interval fails rather than passing on a
ten-minute commonest gap. `min_coverage` stays the shared default.

**Hour classes** (`classifier`, `HourClassifier`): uncongested, normal, peak, scarcity (a penalty-priced dual or the
reference price at the offer cap), flagged (the uncertainty-reserve go-live window, `FLAGGED`).
"""
from __future__ import annotations

from chatlmp_markets import Rung

from ..rules.components import IDENTITY_TOLERANCE, POSTED_CONSTRAINT_COST_SIGN, PRICE_COLUMN, SOURCES

# The targets ("verified" = a hard bar at this package's tolerance; "inferred" = reasoned, report-only).
TARGETS = {
    "E0": "verified: every day-ahead row with the sign adapter, within one posted cent; real time within 2 cents",
    "E1": "verified: single-constraint shift-factor read-off within READOFF_BAR at the buses inside New York",
    "E2": "inferred: reference-bus energy price, median error 0.10-0.50 $/MWh in uncongested hours after "
          "commitment inference",
    "E3": "inferred: at the generator buses and the zones, zone weights fitted, against a congestion-frozen control",
}
HOUR_CLASSES = ("uncongested", "normal", "peak", "scarcity", "flagged")
# The source of a call that names none: the day-ahead generator file, the verified source.
PRIMARY_SOURCE = "damlbmp_gen"
# The read-off bar (this package's tolerance) over (constraint, location) pairs read at least twice, on pairs whose
# shadow prices are large enough that rounding alone cannot exceed it, at buses inside New York: a proxy bus's
# congestion also carries external-interface constraints that the limiting-constraint files do not list, so its
# read-off can differ at proxy buses for a reason that is not the shift factor. The bar is a day-ahead one. In real time
# the same constraint's read-off can move between intervals by more than rounding explains, so it is scored and not
# held to the bar.
# The bar is built on every run, so an archive with nothing to read off fails it: `min_n` is the scored pairs it needs.
# `max_spread` is a format-derived tolerance, 0.01: NYISO posts prices and constraint costs to the cent, and a value
# read off a posted file cannot be checked tighter than that rounding step, so the bar is one rounding step (0.01, in the
# read-off's own units) and only pairs whose rounding bound stays within it are held to it.
READOFF_BAR = {"max_spread": 0.01, "min_reads": 2, "min_n": 1, "status": "verified", "process": "da"}
TERMS = {
    "E0": {"verified": ("identity",), "inferred": ("aggregate:*",), "target": TARGETS["E0"]},
    "E1": {"verified": ("readoff_spread",), "inferred": ("readoff_spread_rt", "congestion_heldout", "loss_heldout"),
           "target": TARGETS["E1"]},
    "E2": {"verified": (), "inferred": ("lambda:NYCA", "generation:*", "net_interchange:*", "reserves:*"),
           "target": TARGETS["E2"]},
    "E3": {"verified": (), "inferred": ("zone and generator-bus |LBMP|",), "target": TARGETS["E3"]},
}


def _classifier(r) -> dict:
    scarcity = float(r.v("caps.energy_offer.max_default_usd_mwh"))
    return {"base": "EPT", "scarcity_price": scarcity, "flagged": flagged_windows(r)}


def flagged_windows(r) -> list[list[str]]:
    """The known-bad windows, which never enter a bar: the days between the uncertainty-reserve notice and the tariff
    page that carries the curves (open item in `params/`)."""
    start = r.v("timeline.urr.first_market_day")
    end = r.v("timeline.urr.tariff_effective")
    return [[str(start), str(end)]]


# Added to the identity's tolerance only: a residual of exactly one posted cent is 0.01000000000001 in floating point, and
# rows of a real day can land there.
FLOAT_SLACK = 1e-9


def _e0_source(source: str, tol: float, **more) -> dict:
    return {"source": source, "price": PRICE_COLUMN, "rounding": 0.01, "tolerance": tol + FLOAT_SLACK, "area": "area", **more}


def _source_bars(tol: float) -> dict:
    """The hard E0 bar of a source other than the default: the identity, at that source's tolerance."""
    return {"identity": {"stat": "max", "le": tol, "min_n": 24, "status": "verified"}}


# Stated interval lengths (module docstring, "Interval lengths").
INTERVAL_MINUTES = {"da": 60, "rt": 5}
# The real-time limiting-constraint file does not list every interval a constraint binds in: it skips stamps and
# misses RTD-CAM intervals: a constraint can have no row at a stamp where generator buses still carry its congestion. So
# in real time an interval with no row says nothing (`E0Spec.constraints_complete`): the unconstrained check is not run
# and the hour classes are read from the posted congestion. The day-ahead list is read as complete.
CONSTRAINTS_COMPLETE = {"da": True, "rt": False}


def rungs(r) -> tuple[Rung, ...]:
    tol = dict(IDENTITY_TOLERANCE)  # this package's choice, unverified (rules.components)
    tol_da, tol_rt = tol["da"], tol["rt"]

    def of_process(s):  # what a source's process states: its interval length, whether its constraint list is complete
        p = SOURCES[s][1]
        out = {"interval_minutes": INTERVAL_MINUTES[p]} if p in INTERVAL_MINUTES else {}
        return out if CONSTRAINTS_COMPLETE[p] else {**out, "constraints_complete": False}

    sources = [_e0_source(s, tol[SOURCES[s][1]], **of_process(s)) if s == PRIMARY_SOURCE
               else _e0_source(s, tol[SOURCES[s][1]], bars=_source_bars(tol[SOURCES[s][1]]), **of_process(s))
               for s in SOURCES]
    clf = _classifier(r)
    switches = {"uncertainty_reserve_start": str(r.v("timeline.urr.first_market_day")),
                "six_step_shortage_curve": str(r.v("timeline.tsc_six_step.effective")),
                "reserve_curve_revision": str(r.v("timeline.ordc_revision.effective"))}
    e0_bars = {"identity": {"stat": "max", "le": tol_da, "min_n": 100, "status": "verified"}}
    # the held-out residuals are inferred targets (TERMS): scored and reported, never a reason
    e1_config = {"shadow_sign": POSTED_CONSTRAINT_COST_SIGN, "losses": True,
                 "allow_unidentified": True, "bars": {}, "report_only": ["congestion", "losses"], "classifier": clf}
    r.note("losses.reference_bus.posted_name")
    r.note("timeline.rt.settlement_weight")
    r.note("timeline.bid_disclosure.masked")
    r.note("timeline.bid_disclosure.posting_rule")
    return (
        Rung("E0", "|LBMP - (reference-bus LBMP + posted losses - posted congestion)| per location-interval",
             f"hard on your filed days (this package's tolerances, not NYISO values): every row within {tol_da} $/MWh day "
             f"ahead and {tol_rt} $/MWh real time "
             "(a second reference price at one stamp is refused when the file is read); inferred, report-only: zones "
             "recomputed from load-bus prices with fitted weights (the weights are unpublished)",
             needs=tuple(SOURCES),
             config={"sources": sources, "default_source": PRIMARY_SOURCE,
                     "bars": e0_bars,
                     # a proxy bus also carries external-interface congestion the limiting-constraint files do not list, so
                     # "no constraint listed" does not mean zero congestion there
                     "unconstrained_exempt": ["proxy"],
                     "report_only": {"aggregate:*": {"stat": "max", "le": 0.05, "status": "inferred"}},
                     "classifier": clf,
                     "target": TARGETS["E0"]}),
        Rung("E1", "single-constraint read-off spread; held-out residual of the congestion and loss components (median, "
                   "p99); constraint coverage by shadow-price mass",
             f"hard on your filed days (this package's tolerance, not a NYISO value): day-ahead read-off spread at most "
             f"{READOFF_BAR['max_spread']}; the rest report-only",
             needs=("E0", "dam-constraints", "rt-constraints"),
             config=e1_config),
        Rung("E2", "median, MAE and p90 of |delta reference-bus LBMP| by hour class; published aggregates (generation, "
                   "net interchange) and the spinning-reserve MW held; the reserve price is not scored (masked supply is "
                   "one aggregate curve with no reserve offers, so its re-cleared price is an opportunity cost)",
             "inferred, report-only until measured: median $0.10-0.50 in uncongested hours",
             needs=("E0", "bids-gen", "bids-uc", "zonal-bid-load", "dam-constraints", "interface-flows"),
             config={"bars": {},
                     "report_only": {"lambda:NYCA": {"stat": "median", "le": 0.5, "classes": ["uncongested"],
                                                     "status": "inferred"}},
                     "classifier": clf, "flagged_switches": switches,
                     "mode": "masked supply: price-setting pass only (Pass 5) on inferred commitments",
                     "reserves": "spinning reserve only, as a requirement the aggregate supply holds on its free headroom: "
                                 "its MW are scored (fitted), its price is not (an opportunity cost, not comparable with "
                                 "the published MCP); the 10- and 30-minute requirements need offline MW the masked "
                                 "bids do not locate",
                     "bids_masked": r.v("timeline.bid_disclosure.masked"),
                     "bid_release": r.v("timeline.bid_disclosure.posting_rule"),
                     "commitment": "inferred (Pass 2 commitments are not published); never attributed to a unit or "
                                   "location (masked-offer-identity-policy default)",
                     "losses": "no loss-MW term: demand is bid load plus virtual load minus virtual supply",
                     "target": TARGETS["E2"]}),
        Rung("E3", "generator-bus and zone |delta LBMP| against a congestion-frozen control",
             "inferred, report-only: NYISO's E3 target; waits for the network slice", needs=("E2", "network slice"),
             config={"target": TARGETS["E3"], "weakest_area": "NYC and Long Island network data (underground cable)"}),
    )
