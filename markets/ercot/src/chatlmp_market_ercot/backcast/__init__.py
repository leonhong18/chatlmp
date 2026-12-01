"""ERCOT's DAM back-cast from your own public reports: re-clear a historical Day-Ahead Market hour on a copper plate
from ERCOT's 60-Day DAM Disclosure (NP3-966-ER) and score it against the prices ERCOT published.

- `disclosure`: find each Operating Day's package among your report files and parse it into cached tables.
- `clear`: the hour's LP, energy and the five AS products co-optimised (System λ and the MCPCs are its duals).
- `asdemand`: the AS demand curves (from RTC+B) from your NP4-212-CD or NP4-33-CD files, or the yearly workbook.
- `headroom`: whether a resource's AS offer is inclusive of its energy offer, inferred from the disclosed awards.
- `model`: the shared back-cast harness's hour model (`chatlmp_markets.backcast.HourModel`): stamps, the result
  store, the published prices each hour is scored against and the two congestion controls.
- `ladder`: this back-cast's rungs on the shared exactness ladder, its bars and the scoreboard.

Run it with `python -m chatlmp_market_ercot.backcast` (`docs/dam.md` in this package). No network model is used: the
nodal rung needs ERCOT's binding constraints mapped onto a network's branches, which the public case cannot do
(`ladder.RUNGS`, E3).
"""
