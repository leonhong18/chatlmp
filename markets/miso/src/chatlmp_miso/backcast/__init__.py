"""MISO's back-cast: the exactness ladder on the shared method.

| Module | What it holds |
|---|---|
| `ladder` | the rungs, bars (hard and report-only), hour classes and flagged windows, the only ladder config |
| `data` | `MisoData`, the archive of hand-filed files as the `markets.*` ops read it (the plug-in's `DATA`) |
| `masked` | the masked-supply package a day's E2 reads (offers with their published region, published aggregates) |
| `e2` | `MisoE2Source`: E2's regional North/Central/South copper plate with the RDT; `MisoHourClassifier` |
| `run` | `run_rung`, MISO's report form beside `markets.backcast` (it does not wrap it), over every price source, judged by the op's rule |

Nothing here reaches a network. Masked offers are never attributed to a unit or location.
"""
