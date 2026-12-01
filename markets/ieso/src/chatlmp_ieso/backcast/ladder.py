"""The IESO ladder config: rungs, bars, hour classes and flagged windows.

**Which bars are hard** (`HARD`) and which are report-only (`REPORT_ONLY`). No figure measured on real IESO files ships
with this package: run the rungs on your own files to see how they score.

| Rung, metric | Bar | Label | Treatment |
|---|---|---|---|
| E0 `identity`, max | C$0.02 (half a cent on each of the four published values) | the published components are rounded to the cent, so the identity holds to that rounding | hard on your files |
| E1 `congestion_heldout`, p99 | C$0.02 | only congested held-out observations count (`min_n` 100), so a quiet day alone can fail the bar: score E1 over several days | hard on your files |
| E1 `loss_heldout`, p99 | C$0.05 | not measured on this build; a constant loss factor misses a loss component that follows the flow pattern, so expect it to miss | report-only |
| E2 `lambda:ONT`, median | C$15 outside scarcity | inferred (C$5 to C$15 median, no offers to measure against) | report-only until measured |

The hard bars go into `Rung.config["bars"]`, which is what `markets.backcast` enforces; report-only targets stay here
(E1's config accepts no other keys; its `"report_only": ["losses"]` scores and reports the shared loss check and never
makes it a reason, so a loss target that is report-only cannot fail the rung). A bar's `min_n` guards a window with too
few scored rows (for E1's congestion bar, congested held-out observations only), and the statistic is the
nearest the shared scoreboard computes: it has no `within_0.02`, so "nearly all within C$0.02" is held as p99 at most
C$0.02.

**Sources.** `sources` lists the day-ahead, real-time and intertie files, with day-ahead the `default_source`: a call with
no `--source` reads it, and `markets.backcast --source` or `backcast.run` read the others. Each source carries its own hour
classes (for E1, `by_source`); the real-time administered intervals are flagged only there.

**Hour classes** are the shared classifier's. Local hours are EST hour-ending; `scarcity_price` is the market cap
(`caps.mmcp`, an hour at the cap). The peak window is the shared default (hour ending 8 to 23, Monday to Friday); no
IESO table defines one.

**Flagged windows** come from the dated rows of `timeline.csv`: the failed day-ahead days and the cutover to the
renewed market (`timeline.dam_failed_trade_dates`, `timeline.transition_complete`), and, for real time only, the
window of the administered intervals (`timeline.rt_administered_intervals`). The row's note lists the 38 intervals by day,
hour and interval, but the flagging is not built to use them, so the whole window is flagged, and flagged hours never enter a bar.
"""
from __future__ import annotations

from chatlmp_markets import Rung

from ..data.files import HOUR_SECONDS

# The reason a re-clear is refused, stated exactly once (backcast.e2 and data.market_data raise it).
REFUSAL = ("IESO never publishes offers or bids, at any lag, so no re-clear is possible at rung E2, E3 or E4: rung E2 "
           "is a fundamental reference-price model (feature F13), always inferred and never a re-clear, and E3 and E4 "
           "stay impossible")

HARD = {
    "E0": {"identity": {"stat": "max", "le": 0.02, "min_n": 1, "evidence": "chosen: the published rounding"}},
    "E1": {"congestion_heldout": {"stat": "p99", "le": 0.02, "min_n": 100, "evidence": "chosen: the published rounding"}},
}
REPORT_ONLY = {
    "E0": {},
    "E1": {"loss_heldout": {"stat": "p99", "le": 0.05, "evidence": "not measured on this build; a target of C$0.05 it is expected to miss"}},
    # "normal hours" here means outside shortage, which is more than the scoreboard's narrow `normal` class
    "E2": {"lambda:ONT": {"stat": "median", "le": 15.0, "classes": ("uncongested", "normal", "peak"), "evidence": "inferred"}},
}
RUNG_KEYS = {
    "E0": ("timeline.dam_failed_trade_dates", "timeline.transition_complete", "timeline.rt_administered_intervals",
           "timeline.demand_defect_fix", "timeline.cutover_suspension_start", "aggregates.zonal_weights.published",
           "timeline.rt.interval"),
    "E1": ("data_terms.shadow_price_lag_days",),
    "E2": ("data_terms.offers_published",),
}


def keys_named(rung: Rung) -> set[str]:
    """The parameter keys a rung's config depends on (each is read or named when the ladder is built)."""
    return set(RUNG_KEYS.get(rung.id, ()))


def _windows(r, process: str) -> tuple[tuple[str, str], ...]:
    """The flagged (first day, last day) windows of a process, as ISO days."""
    failed = r.rows("timeline.dam_failed_trade_dates")[0]
    done = r.rows("timeline.transition_complete")[0]
    out = [(failed.effective_from.isoformat(), done.effective_from.isoformat())]
    if process == "rt":
        admin = r.rows("timeline.rt_administered_intervals")[0]
        out.append((admin.effective_from.isoformat(), admin.effective_to.isoformat()))
    return tuple(out)


def classifier(r, process: str) -> dict:
    """The `HourClassifier.from_config` mapping of a process: EST hours, an hour at the cap is scarcity."""
    return {"base": "EST", "scarcity_price": float(r("caps.mmcp")), "flagged": _windows(r, process)}


def rungs(r, totals: dict[str, str]) -> tuple[Rung, ...]:
    """The ladder of the `Market` being built. `r` is `market.Reads`; `totals` is {source: its total column}."""
    for k in (*RUNG_KEYS["E0"], *RUNG_KEYS["E1"]):
        r.has(k)
    if r("data_terms.offers_published") is not False:
        raise ValueError("data_terms.offers_published is no longer false: the ladder's refusal of offer replay "
                         "must be revisited")
    bounds = (float(r("caps.settlement_floor")), float(r("caps.mmcp")))
    for k in ("aggregates.zonal_weights.published", "data_terms.shadow_price_lag_days"):
        r(k)
    # each source's interval: the day-ahead files are hour-ending (24 a day), real time's the dispatch interval
    minutes = {"da": HOUR_SECONDS // 60, "rt": int(r("timeline.rt.interval"))}

    def spec(source: str, process: str) -> dict:
        return {"source": source, "price": totals[source], "bounds": bounds, "area": "area",
                "interval_minutes": minutes[process], "classifier": classifier(r, process)}

    e0 = Rung("E0", "|LMP - (PRef + loss + congestion)| per location-interval, PRef the reference row's LMP: the test that "
                    "LMP - loss - congestion is one value per hour across all locations (the one-energy-price check "
                    "holds by construction, the reference price being copied from that row); intertie LMP adds external "
                    "congestion and NISL",
              "max C$0.02 (the published rounding), hard on your files' days", ("da_lmp", "rt_lmp", "da_intertie_lmp"),
              {"sources": (spec("da_lmp", "da"), spec("rt_lmp", "rt"), spec("da_intertie_lmp", "da")),
               "default_source": "da_lmp",
               "classifier": classifier(r, "da"), "bars": HARD["E0"],
               "aggregates": "OZP and hubs are not recomputed: their weights are unpublished "
                             "(aggregates.zonal_weights.published), so their published rows only pass the identity"})
    e1 = Rung("E1", "held-out congestion and loss residual per location: MLF = loss / PRef; shift factors fitted to "
                    "congestion over published shadow prices (posted sign negative when binding)",
              "congestion p99 C$0.02, hard on your files' days; held-out loss report-only",
              ("E0", "binding constraints with shadow prices (published 5 or more days after the day)"),
              {"shadow_sign": -1, "allow_unidentified": True, "report_only": ("losses",),
               "classifier": classifier(r, "da"), "bars": HARD["E1"],
               "by_source": {"rt_lmp": {"classifier": classifier(r, "rt")}}})
    e2 = Rung("E2", "|delta PRef| of the fundamental reference-price model (heat rate x public fuel prices, published "
                    "nuclear, hydro and wind output, intertie supply modelled from neighbours' prices), scored against the "
                    "published reference price by hour class; a model, never a re-clear, because offers are never public",
              "report-only until measured: inferred target median C$5-15/MWh outside scarcity",
              ("feature F13 (fundamental mode)", "DATotals", "generator output and capability", "intertie limits",
               "fuel prices", "neighbour prices", "assumed heat rates"),
              {"mode": "fundamental reference price (F13)", "classifier": classifier(r, "da"),
               "report_only": REPORT_ONLY["E2"]})
    return (e0, e1, e2)
