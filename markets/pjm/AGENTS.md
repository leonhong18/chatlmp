# chatlmp-pjm

Chat LMP package for PJM: PJM's market rules as dated, cited parameter tables, the PJM `Market` on the shared data model
of `chatlmp-markets`, PJM's rule modules, readers for the PJM files a person saved, its agent ops and Markets-view
sections. It loads into the core (`chatlmp`) as the plug-in `pjm`, which requires the plug-in `markets`. The repository
root's `CLAUDE.md` holds the project's rules (plug-ins, sandboxes, the op contract); this file adds PJM's.

## Layout

- `pyproject.toml`: depends on `chatlmp` and `chatlmp-markets` (workspace members) and the third-party packages the
  code imports. Entry point `chatlmp.plugins`: `pjm = "chatlmp_pjm.plugin"`.
- `src/chatlmp_pjm/plugin.py`: `PLUGIN` (requires `markets`; doctor inputs `pjm_params` and `pjm_archive`, features
  `pjm.market` and `pjm.data`, the ops in `commands/pjm.py`, the route `api.py`) and lazy `MARKET()`, `MARKET_ON(day)`,
  `DATA()`.
- `src/chatlmp_pjm/commands/pjm.py`: `pjm.contingency-graph` and `pjm.reserves` (readers, registered as `MarketOp` so a
  result leads with notes and issues) and `pjm.import` (files what a person saved; `side_effects=True`). Everything else
  is `markets.* --market pjm`. `api.py` serves the readers to the view (`POST /api/pjm/op/<name>`).
- `src/chatlmp_pjm/files.py`: the PJM files folder (`files_root()`: `$CHATLMP_PJM_ARCHIVE`, else
  `<CHATLMP_DATA>/pjm/files`, never inside the release's asset folder `<CHATLMP_DATA>/markets/pjm`), the recognition table (Data Miner feed names, the pjm.com model files), versions
  (`<stem>__<sha12>.<ext>`, `in_force_files`) and `import_files`. Standard library only; never touches the network.
- `src/chatlmp_pjm/cases.py`: the cases `pjm-osm` (DC slice) and `pjm-ac-osm` (physical branches only; AC does not
  converge yet), approximate public reconstructions (OpenStreetMap lines and plants, a placeholder load; not PJM's
  model) read from the network data release in `<CHATLMP_DATA>/markets/pjm/` by the shared release-case provider
  (`chatlmp_markets.release.cases`, which words the notice, its verification line and the unavailable reason). The
  release is published (2026.12.01), so `chatlmp markets fetch pjm` installs both; the unavailable reason follows the
  pins (`release.cases.released`), so tests assert both wordings. Tests use an invented asset
  (`tests/release_case.py`).
- `src/chatlmp_pjm/guidance.py`: the statements every help and guide must carry (`tests/test_agent_docs.py`); `OP_NOTES`
  and `OP_NEXT` are what `PjmData.notes` and `next_steps` give each `markets.*` op. Never edit a generic op from here.
- `src/chatlmp_pjm/market.py`, `tables.py`, `params/` (the tables, `KEYS.md`), `rules/` (one module per PJM rule, each
  with `READS`), `locations.py` (a pricing point's location from the name and type PJM's files give it).
- `src/chatlmp_pjm/data/`: one adapter per file family (table in `data/__init__.py`); `nodes/`: the node registry and
  the matcher run on the user's files; `backcast/`: the ladder E0 to E2 (`PjmData` in `provider.py`).
- `frontend-ext/`: PJM's sections of the Markets view (`frontend-ext/README.md`). `docs/guide/pjm.md`: the agent's guide
  (shipped in the wheel); `docs/skill-recipe.md`; `docs/sources.md`: every governing document the tables cite.
- `tests/`: synthetic only, plus one tier that reads real files you point it at. The PJM-format fixtures are
  `tests/fixtures/pjm/`, written by `tests/fixtures/make_fixtures.py` (invented values; a `SYNTHETIC` marker).

## Commands

- Tests, from this folder, sandboxed (`tests/conftest.py` points every path into `sandbox/`, git-ignored, and adds the
  core's session overlay and leak guard): `uv run pytest -q`; `-m "not hardening"` leaves out the hardening suites. A
  run's summary ends with a `not run here:` line per tier it skipped (real-file, saved-day, frontend) and the command
  that runs it.
- Rewrite the fixtures after changing the generator: `uv run python tests/fixtures/make_fixtures.py`
  (`tests/test_adapters.py` fails when the committed files differ from its output).
- Validate the tables: `uv run python -m chatlmp_markets.params validate src/chatlmp_pjm/params`.
- The real-file tier: `CHATLMP_PJM_REAL_SAMPLES=<a folder of PJM's model files you saved> uv run pytest -q
  tests/test_real_files.py`. It copies nothing into the repository and writes no count or name read from them anywhere.
- Every `chatlmp` command runs sandboxed: `CHATLMP_SETTINGS=` (empty) and `CHATLMP_DATA`, `CHATLMP_AGENT_DATA` under
  `sandbox/`, with `CHATLMP_PLUGINS=chatlmp_markets.plugin,chatlmp_pjm.plugin`. Never run a bare `chatlmp` command
  against a real data folder.

## Data: what the package holds, and what it never holds

- **Nothing fetches.** No module contacts a PJM host or holds a key. A person downloads PJM's files under PJM's terms
  and files them with `chatlmp pjm import --files <folder>`; the readers read the files folder in two layouts (filed
  `<product>/<YYYY-MM-DD>/<name>`, or a plain folder of exports).
- **No PJM data in the package.** No node, bus, station, contingency or pricing-point id, no hub, zone or interface
  member list or weight, no count or name read from PJM's model files, no price, and no row whose source is a PJM data
  file. The tables keep dated rules cited to public tariffs, manuals and PJM's public pages; the `Market` names no hub,
  zone or interface point. Those are found in the user's files by name and type (`locations.py`).
- **Fixtures are invented.** Every file under `tests/fixtures/pjm/` is `make_fixtures.py`'s output; every station,
  pnode id and name in the tests is invented. A new fixture follows the same rule.
- **Node registry:** `python -m chatlmp_pjm.nodes.build --inputs <INPUTS.yaml> --out <folder outside the repository>`
  on the user's own files; `$CHATLMP_PJM_NODES` points `markets.nodes` at the result. Curated decisions go to
  `$CHATLMP_MARKETS_CURATION/pjm`, else `<CHATLMP_DATA>/pjm/curation` (`registry.curation_dir`). Every default folder
  of the package (files, back-cast results, curation) sits under `<CHATLMP_DATA>/pjm/`, never inside the release's
  asset folder `<CHATLMP_DATA>/markets/pjm/`, which a fetch replaces whole (`tests/test_own_folders.py`). Owner suffixes of station codes
  per zone ship empty (`nodes/lexicons.py`): the user gives them (`zone_suffixes` in the inputs file).
- **Never:** request or use CEII (coordinates, shape files, planning cases, FERC Form 715); infer which unit or location
  sits behind a masked offer; use the key the Data Miner website embeds; republish PJM's data or anything derived from
  it; commit a real PJM file or extract.

## Parameter conventions

- Columns, in this order: `key, value, unit, effective_from, effective_to, doc, version, section, url, confidence,
  note`. One row per `(key, effective_from)`; ranges of one key never overlap; only the latest is open-ended.
- Every row cites its public primary source (tariff, manuals first). `confidence` is high, medium or low; a low row
  names the open item in `note` ("open: ...").
- When a rule's real start is unknown, `effective_from` is the document date and the note says so
  (`tests/test_params.py`). Keep old values; add a dated row rather than editing history. Pending rules are `pending_*`
  and never used in a back-cast. Every key is in `params/KEYS.md`, in the same change.

## What an agent driving PJM must be told

The rules every market shares are in `chatlmp markets guide` and in the help of every `markets.*` op. PJM's own, from
`src/chatlmp_pjm/guidance.py` (the single source; `tests/test_agent_docs.py` holds that each is here, in
`docs/guide/pjm.md` and in each reader op's help):

- Components: LMP = system energy price + congestion price + marginal loss price, published separately at every pnode; every published component has sign +1.
- Reference: the system energy price is the price at a load-weighted reference (state-estimated load in real time, day-ahead firm load day ahead), a moving distribution of load, not a bus and not a hub.
- Time base: published in EPT, with UTC columns where the file has them; the canonical time is the UTC interval end, and the operating day is the EPT day the interval begins in. Real time settles every five minutes, day ahead hourly. `--interval <n>` counts from 0 at the start of the operating day, so on an ordinary day the day-ahead interval n is the hour beginning n:00 EPT; on the 23- and 25-hour days read the result's `intervals` list.
- Offers are masked and published four months late (the offer-disclosure lag).
- PJM's network cases pjm-osm (DC slice) and pjm-ac-osm (physical branches only; AC does not converge yet) are approximate public reconstructions from OpenStreetMap, not PJM's model: OpenStreetMap plants and a placeholder load. They come from the network data release 2026.12.01: `chatlmp markets fetch pjm` downloads, checks and unpacks them.
- Never compare a PJM price to an ERCOT lambda without stripping the loss component: ERCOT's lambda has no losses, PJM's LMP does. Strip it as the LMP minus its loss component, signs as published, so congestion stays in; the energy component alone drops congestion too. Say which you used.
- The system energy price is the load-weighted reference price, not a hub.
- Day-ahead prices come from the pricing run, not the dispatch run; quantities come from the dispatch run. Real-time prices come from the five-minute pricing calculator (LPC).
- Day-ahead constraint penalties differ by run: by default $30,000 in the dispatch run and $2,000 in the pricing run (the pricing value since fast-start pricing began on 2021-09-01; PJM posts per-constraint overrides and has cut named constraints' dispatch value to $2,000 since 2022-11-12). A shadow price at a penalty value was set by that penalty, not by redispatch.
- Data Miner terms: nothing here fetches from PJM or uses a key; download the files yourself from PJM's public pages under PJM's terms (6 requests a minute for non-members; no republishing of the data or anything derived from it), then file them with `chatlmp pjm import --files <folder>`. Section 2 of the terms also says: "You may not (i) reverse engineer, disassemble, decompile, decode, adapt, or otherwise attempt to derive or gain access to the source of the Data or methods used to compile the Data". The back-cast (E1, E2) and the node matcher are local tools: they run on your own files on your machine, and nothing they produce ships with Chat LMP. Whether a given use falls under that clause is for you to judge under PJM's terms.
- A reserve shortage interval's prices include the reserve penalty factors: the energy component can reach $3,700 before congestion and losses. A high energy component is not by itself a shortage: check `shortage_intervals` in `chatlmp pjm reserves --day <day>`.
- PJM's trading hubs have fixed bus factors, so a hub price is never the system energy price. The hubs, their members and factors are read from the hub file you saved (locations `hub.<name>`: a hub the file names ALPHA HUB is hub.ALPHA); nothing here lists them. Zones and aggregates have weights, interface pricing points are weighted by flow analysis.

Agents read help from outside the repository: op help carries the statements inline and gives commands, and names no
file. A generic op's help shows only part of them, so order `OP_NOTES` by need. A world of invented data carries a
`SYNTHETIC` file at its root (`tests/fixtures/backcast_world.py` writes one), so every op's provenance says so.

## Hardening

`tests/test_hardening_*.py` (marker `hardening`) hold the agent contract for this market's ops under load and crashes on
the synthetic world with real CLI and MCP processes: `stress`, `crash` (runners SIGKILLed at the test-hook points
`pjm.reserves.day`, `pjm.e2.hour` and the core's store points; `pjm.import.replace` is the import's), the seeded flag
`fuzz`, `mcp`, `identity` and `adapter_fuzz`. `tests/core_suite.py` reuses the core's `agent_procs.py`,
`test_agent_cli_fuzz.py` and `test_agent_mcp_load.py` from the repository root's `tests/`. Every new agent write path
gets a test-hook point.

## Back-cast

- `backcast/ladder.py`: E0 exact decomposition, E1 shift factors and loss sensitivities at the published point, E2 the
  copper-plate system energy price. Every PJM bar is report-only until measured on saved days, so E2's `ok` is null
  (not checked); `runner.rung` scores the inferred targets.
- `PjmData` reads the files folder; results go to `$CHATLMP_PJM_RESULTS` (default `<CHATLMP_DATA>/pjm/backcast`). With
  no folder every data op refuses with the reason and the fill path (`PjmData.no_data_reason`).
- E0 recomputes hubs and interfaces from the definition files saved for the day, zones only when Data Miner
  `agg_definitions` is saved (the aggregate file posts no factors). E2 keeps masked offers opaque: no location, no
  awards, no unit.
- `PjmE2Model` and `nodes/pipeline.PjmMatcher` override private methods of `chatlmp-markets`' classes (`_row`,
  `_commitment`, `_aggregate_columns`, `_right`): recheck them whenever that package changes.

## Still open

- No real PJM price, constraint or reserve file has been read: E0 signs and rounding, E1's `shadow_sign`, the feeds'
  area and service codes and every ladder target are unmeasured.
- Hourly real-time E1 (the real-time constraints feed is five-minute); `rules/stability.generator_caps` and the clearing
  core's capped LMPs need features of `chatlmp-markets`.
- Rows dated by the document read need older citations before a real back-cast relies on them.
