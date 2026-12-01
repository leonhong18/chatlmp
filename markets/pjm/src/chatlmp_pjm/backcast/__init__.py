"""PJM's back-cast: the ladder E0, E1 and E2 on the shared harness of `chatlmp_markets.backcast`, from PJM-format files
to a scoreboard.

| Module | What it holds |
|---|---|
| `ladder` | the rungs, the bars and their status (verified bars are hard, inferred ones report-only), hour classes, flagged windows |
| `provider` | `PjmData`, the plug-in's `DATA`: prices, constraints, aggregates and the E2 hour model, read from the folder `$CHATLMP_PJM_ARCHIVE` names |
| `runs` | the market's runs and passes on the clearing core: `pass_graph` |
| `e2` | rung E2: `PjmE2Source`, `PjmE2Model` (masked supply, inferred commitment, copper plate, composite offers) |
| `runner` | `rung(...)`: a rung in this process, also scored against the inferred targets |

Entry points: `chatlmp markets backcast --market pjm --rung E0|E1|E2` (the shared op: day ahead by default, `--source` for
real time) and `runner.rung(...)`.

Every number comes from `params/`. Real files are never committed: the tests run on invented fixtures in PJM's file
formats, and each rung also has a test that skips with the reason when `$CHATLMP_PJM_ARCHIVE` is unset.
"""
from __future__ import annotations
