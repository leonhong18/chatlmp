"""CAISO's back-cast: the ladder config, the provider that reads your own OASIS files with the adapters, the runs and
passes bound to the shared clearing core, and rung E2.

| Module | What |
|---|---|
| `ladder` | rungs, bars (which are hard, which report-only), hour classes, flagged windows |
| `clearing` | `Market.runs` and passes onto `clearing.Chain`, `PassGraph`: penalty tables by regime, the pricing run's slack |
| `provider` | `CaisoData`: prices, binding constraints and bids for the generic ops, from the OASIS files you downloaded |
| `e1` | the visibility gap: which BAAs' congestion the published shadow prices do not explain |
| `e2` | rung E2: masked offers, commitment inference and the two-run copper plate |
"""
