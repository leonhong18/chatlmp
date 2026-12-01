"""ERCOT's day-ahead price forecast from your own public reports: the next DAM Operating Day, hour by hour, for System
λ, the trading hubs, the load zones and four hub spreads, scored on an as-of rolling backtest against naive baselines.

- `tables`: your report files into cached tables and aligned day × hour arrays (`Market`).
- `ridge`: the methods (yesterday's DAM, the same day last week, a LEAR-style ridge, and the ridge with ERCOT's
  day-ahead load forecast) and the as-of backtest.
- `board`: the scoreboard by window and regime, written under `<data>/market-ercot/forecast/` on your machine.
- `conditions`, `binding`, `layerb`: the constraint layer (which DAM constraints bind tomorrow, and how hard), its as-of
  conditions and its backtest against persistence.
- `physical`: the day-ahead physical simulation on the public `ercot-osm` case.

Run it with `python -m chatlmp_market_ercot.forecast` (`docs/dam.md` in this package).
"""
