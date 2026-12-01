# Hardening

`uv run --package chatlmp-spp pytest markets/spp/tests -m hardening` runs the suites below on real CLI and MCP processes,
on the synthetic archive (`tests/hardening/world.py`). `-m "not hardening"` leaves them out of a quick loop. No test
reaches the network.

## The suites

| Suite | What it holds | Reuses from the core |
|---|---|---|
| `tests/test_hardening_stress.py` | the market's ops, from many CLI and MCP processes at once on one store; the same back-cast from every process; whole JSON and Parquet files; the archive unchanged | `agent_procs` |
| `tests/test_hardening_crash.py` | a `markets.backcast` runner SIGKILLed at `spp.e2.hour`, `jobs.result-written` and `store.replace.job.json`, then resumed to the uninterrupted scores | `agent_procs`, the core's named hook points |
| `tests/test_hardening_fuzz.py` | the seeded flag fuzz over every `spp.*` and `markets.*` op (`spp.import` included), in process and as processes; nothing written into the files folder | `test_agent_cli_fuzz` |
| `tests/test_hardening_mcp.py` | every tool's error paths in one burst; a burst of real calls; a clean stream | `test_agent_mcp_load._error_calls` |
| `tests/test_hardening_adapter_fuzz.py` | seeded damage to six archive files (curves, DC-tie flows, DA prices, DA constraints): refused by name or reported in `notes`, never `internal` | |
| `tests/test_hardening_identity.py` | the same `markets.backcast` request across fresh processes and an MCP server is one run and one job, answered from the cache | |

The flag fuzz runs half its calls as generated and half re-anchored on a valid market and day, so the generated flags reach
each op that can answer; the test asserts every such op answered. `spp.import` is anchored on a file whose name the package
does not read, so the fuzz exercises its refusals and never writes into the files folder. `tests/test_import.py` holds the
op's imports, refusals and the no-overwrite rule on invented files.

The data-release ops (`markets.fetch`, `markets.build`, `markets.verify`) read no SPP data and write release folders, so
the fuzz leaves them to the shared layer's own suite.

`tests/conftest.py` takes the core's session sandbox, leak guard and test markers from `chatlmp.testing`.
`tests/hardening/core_suites.py` loads the core's own test helpers from this repository's `tests/` (the package sits in the
core's uv workspace, so they are at the same revision); an installed copy without the repository skips with the reason.

## Test-hook points

`spp.e2.hour` (`backcast/e2.py`) and `spp.import.file` (`commands/import_files.py`, after a file's bytes are written to its
hidden temporary file and before it is linked into place). The other `spp.*` ops write nothing, and the back-cast's result
store belongs to `chatlmp-markets`.

## What could not be reused, and why

- **`test_agent_stress.py` and `test_agent_crash.py`.** Their bodies run IEEE 118 cases, edits, snapshots, sweeps and N-1 jobs
  through fixtures in the core's `tests/conftest.py`, and a market package has no such cases. The method and all shared
  helpers are reused; the workload is this market's ops.
- **`test_agent_mcp_load.py`'s "the tool list is the reference"** checks the core's generated `docs/reference/mcp-tools.json`,
  which lists the core's tools only. The error-path generator is reused; the tool list is asserted by name here.
- **The generic ops' help.** `markets.*` help belongs to `chatlmp-markets` and carries the statements true of every market, and
  `SppData.notes` adds SPP's own (`commands/facts.py` `OP_NOTES`), in the help up to the engine's limit per market and whole in each
  result's `market_notes`. Every `spp.*` op states all of SPP's, with the shared sentences from `chatlmp_markets.commands.common.NOTE`.
  `markets guide --market spp` adds the components, references, time base, offer-disclosure lag and terms codes.

## Limits a reviewer should know

- E0 and E1 hour classes on `markets.backcast` cannot see VRL prices, as its rows carry no penalty flag. `backcast.run.scoreboard`
  marks them, and the `markets.backcast` notes say so.
- `MarketData.aggregates` takes no price source, so a real-time `markets.decompose` also recomputes the hubs. The hubs are
  reported, never bars.

## Proposed core changes

Smallest first; none is applied here.

1. **`chatlmp.agent.jobs.status`** reads `job.json`, then checks the run lock. A runner that records `done` and exits between the
   two makes a finished job read `lost`, and a waiter exits 7 (seen about once in 25 runs of the stress suite, with several
   processes waiting on one job). Re-read `job.json` when the lock is free, before reporting `lost`. Until then
   `tests/test_hardening_stress.py` accepts `lost` only when `jobs status` then reads `done` and the result loads.
2. **Ship the agent-hardening helpers.** Moving `tests/agent_procs.py` (and the fuzz and MCP-load generators) into the
   wheel (for example `chatlmp/testing/`) lets an installed plug-in import them instead of reading the repository's `tests/`.
3. **A stable alias for extension modules** (`@ext/<package name>/...` in `extensions.mjs`) would let a market's sections import
   the Markets view's state instead of reading the URL.
