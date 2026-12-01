"""IESO's back-cast: the ladder config, the harness entry and rung E2 (the fundamental reference-price model).

| Module | What |
|---|---|
| `ladder` | rungs, bars (hard or report-only), hour classes, flagged windows; read when the `Market` is built |
| `run` | the harness entry `markets.backcast` wraps: E0 and E1 from IESO-format files to a scoreboard, for every source, and E2 |
| `e2` | rung E2's `HourModel`: the fundamental reference price (F13), never a re-clear, and the published-aggregates table |
| `inputs` | what E2 needs and IESO does not publish, read from `$CHATLMP_IESO_FUNDAMENTAL` |

This package imports nothing heavy at the top, so `market.py` can read `ladder` cheaply.
"""
