# chatlmp-nyiso

## What this package is

`chatlmp-nyiso` is the NYISO market package for Chat LMP: everything specific to New York's wholesale market. It is the
core plug-in `nyiso` (`requires=("markets",)`), built on the shared market layer `chatlmp-markets` (the generic data
model, parameter reader, timeline, clearing engine and back-cast harness; its `docs/interfaces.md` has the frozen
interfaces). It is a member of the repository's uv workspace (`markets/*`). It fetches nothing: the user downloads
NYISO's public files and files them with `chatlmp nyiso import --files <folder>`.

## Layout

- `src/chatlmp_nyiso/params/*.csv`, `params/KEYS.md`: the dated, cited parameter tables and their key list (conventions
  below). `tables.params_dir()` is that folder; the wheel carries it inside the package.
- `src/chatlmp_nyiso/plugin.py`: `PLUGIN` (doctor input `nyiso_params`, features `nyiso.market`, `nyiso-osm` and
  `nyiso-ac-osm`, the two release cases, the `commands` module)
  and `MARKET`, a function so the import stays cheap.
- `market.py` builds the `Market` from the tables (its docstring tables each part and the rule module behind it);
  `tables.py` loads them and records the keys a build reads.
- `rules/`: one module per NYISO rule (components and signs, losses, nested reserves, reserve curves, regulation,
  shortage cost, fast-start pricing, mitigation, day-ahead passes, proxy buses and CTS, RTC/RTD). Each docstring names
  its tariff or manual section and what the shared engine must provide; a stub raises `EngineNeeded`.
- `data/`: one adapter per product family (table in `data/__init__.py`); `_base.py` holds file names, header finding,
  time stamps and checks.
- `cases.py`: the cases `nyiso-osm` (DC slice) and `nyiso-ac-osm` (physical branches only; AC does not converge on it
  yet), read from the market network release by the shared release-case provider (`chatlmp_markets.release.cases`,
  which words the notice, its verification line and the unavailable reason). The release is published (2026.12.01):
  `chatlmp markets fetch nyiso` installs both cases, and a local build (`chatlmp markets build nyiso`) is the
  alternative, which needs an OpenStreetMap power GeoPackage. The unavailable reason follows the pins
  (`release.cases.released`), so tests assert both wordings. Never describe a case as AC-capable until it is. Approximate public reconstructions, never in git; `tests/test_cases.py` writes an
  invented one.
- `files.py`: the user's files. `data_home()` is `<data>/nyiso`, everything the package keeps (`files/`, `backcast/`,
  `nodes/`), never inside `<data>/markets/nyiso` (the release's asset folder, replaced whole by a fetch or build).
  `files_root()` (`$CHATLMP_NYISO_ARCHIVE`, else `<data>/nyiso/files`), the version rules (`original_name`, `in_force_files`) and `import_files`, behind the op `nyiso.import`.
- `backcast/`: the exactness ladder. `ladder.py` is its configuration; `archive.py` reads the filed files; `provider.py`
  is the `MarketData` for the `markets.*` ops; `zones.py` fits zone weights (always marked inferred); `e2.py` is the
  masked-supply E2 source; `run.py` scores E0, E1 and E2 per rung.
- `commands/`: `nyiso.py` (the ops `nyiso.proxy`, `nyiso.cts`, `nyiso.import`) and `facts.py`, the one place the
  sentences every op must say live.
- `nodes/`: the node registry and the match to the rebuilt network (start at `nodes/__init__.py`). Run with
  `python -m chatlmp_nyiso.nodes --inputs inputs.json --out <folder>`; outputs stay outside the repository, and
  `--install` puts the registry where `markets.nodes` reads it. Masked bid data never reaches it.
- `frontend-ext/`: one section per Markets-view panel this market adds to (`registerPanelSection`, ids
  `nyiso:<panel>:<name>`); every section shows each result's `synthetic`, `issues` and `market_notes`
  (`tests/test_ui_marks.py`).
- `docs/guide/nyiso.md` (the agent guide, packaged), `docs/sources.md` (governing documents and hosts),
  `docs/skill-recipe.md`; `bench/` holds benchmark tasks in the core's format.
- `tests/fixtures/nyiso/`: invented files in NYISO's file layouts, written by `tests/fixtures/make_fixtures.py`
  (a `SYNTHETIC` file marks the folder and says the layouts are kept as format facts, needed only to read a user's own
  downloads; a test proves it is exactly the script's output; regenerate, never hand-edit). Values, stamps, days and
  names are invented, and PTIDs are seven-digit ids, a range NYISO's own lists do not use.
  The zipped fixtures are built at test time by `tests/conftest.py` and never committed.

## Commands

- Tests: `uv run pytest -q -m 'not hardening'` from this folder (the repository's workspace). No network and no market
  data: recorded-day rungs skip unless `CHATLMP_NYISO_ARCHIVE` names filed files, the real-file tier skips unless
  `CHATLMP_NYISO_SAMPLES` names a folder of real files (read only, never committed). `uv run pytest -m hardening` runs
  the hardening tier with the core's harness from the repository root's `tests/`. The frontend gates need the
  repository's `frontend/node_modules` and the shared layer's extension at `markets/common/frontend-ext`.
- Fixtures: `uv run python tests/fixtures/make_fixtures.py` rewrites `tests/fixtures/nyiso/`.
- Parameter check: `uv run python -m chatlmp_markets.params validate src/chatlmp_nyiso/params`.
- Every `chatlmp` command runs sandboxed: set `CHATLMP_SETTINGS=` and point `CHATLMP_DATA` and `CHATLMP_AGENT_DATA`
  at folders under `sandbox/` (git-ignored), with
  `CHATLMP_PLUGINS=chatlmp_markets.plugin,chatlmp_nyiso.plugin`. `tests/conftest.py` sets the same variables for the
  tests, on top of the core's session overlay and leak guard (`chatlmp.testing`).

## Parameter conventions

- One CSV per topic; columns `key, value, unit, effective_from, effective_to, doc, version, section, url, confidence,
  note`. One row per `(key, effective_from)`, ISO dates, no overlapping rows for a key (tested).
- A value that changed on a known date has two rows, the old one closed with `effective_to`; look values up by date.
- Every row cites its primary source (document, version with effective date and docket, section, URL). `confidence` is
  `high`, `medium` or `low`; a row that is not high carries a note, and open items start it with `open:`.
- Keys are `<topic>.<subject>.<name>`, with the unit in the name for numbers; a new key goes into `params/KEYS.md`
  (tested). A missing value is added as a cited row or listed under "Gaps" in KEYS.md, never hard-coded.
- Tables hold rules restated from NYISO's public tariff and manuals, with citations, and NYISO's own names for its
  zones, external zones, proxy buses and reference row (cited to the tariff table or manual figure that names them in
  that spelling, the load zones to Manual 11's Figure 9; otherwise the row says "No governing document read names it in this spelling", has no url, and its note says it is
  the name as it appears in NYISO's posted price files, kept to recognise a user's own file; `params/KEYS.md`): these
  names are NYISO's own and are used only to read the user's own files. No PTIDs, coordinates, prices, counts or other
  contents of NYISO's files, and no figure measured on them anywhere in the package (code, docs or tests); an example
  in a test or docstring uses invented names, stamps and seven-digit PTIDs, never one taken from a NYISO file, and no
  row is dated on the day of a NYISO file it was checked against. Reader conventions (posted signs, identity tolerances, the
  files' clock) are this package's unverified choices in code (`rules/components.py`, `market.DISPLAY_TZ`), checked by
  E0 and E1 on the user's files; never a table row.

## What an agent driving NYISO must be told

What every market shares is the shared layer's (`chatlmp markets guide --market nyiso`, each `markets.*` op's help).
NYISO's own statements live once, in `commands/facts.py`: each `nyiso.proxy`/`nyiso.cts` help prints them and the ops
return them as `conventions`; `docs/guide/nyiso.md` states them for people; `tests/test_agent_docs.py` holds them to
both. A `markets.*` op says what it needs of NYISO's through `NyisoData.notes` and `next_steps` (`facts.OP_FACTS`,
`OP_NEXT`), the most needed statement first.

The network gap, stated plainly and in words: the committed `verification.json` measures NYISO on a copy of the
Eastern network at one hour and labels it not matched (N1, N2, S1, S2 and S3 fail); most 138 kV circuits in New
York City and Long Island are underground cables OpenStreetMap maps poorly, so 138 kV there falls well short of the
NYISO Gold Book 2026 (Table VI-2); phase shifters are not modelled; AC does not converge yet. Never describe the network
as matched or verified, never quote a figure no committed `verification.json` holds, and never print a label without
what it means (the shared reader, `chatlmp_markets.verify.reader.verification_line`, prints the document's
`label_meaning` beside it; `cases.verification_line` is that reader's line).

## Back-cast

`backcast/ladder.py` states what is hard and what is report-only (`TERMS`): verified targets are hard bars on filed
days, inferred ones are never enforced until measured. The verdict is three-valued (`ok` true, false or null: not
checked, never a pass). `markets.backcast --market nyiso --rung E0|E1|E2` scores one price source;
`python -m chatlmp_nyiso.backcast.run E0|E1|E2 [--root DIR]` scores all four with the zones and the read-off bar. Results
store: `$CHATLMP_DATA/nyiso/backcast`. Nothing attributes a masked offer to a unit or location.

## Data layer

- `data.parse(product_key, path_or_bytes)` returns a `Table` (typed records, `issues`, file-name parts). Product keys
  are the folders `files.import_files` files into; `<key>.month` reads with its daily adapter. Records keep posted
  values and signs; every record carries `interval_end` (canonical UTC) and `seconds`.
- Time base: EPT wall clock; the masked bid files are UTC. RT intervals are irregular (RTD-CAM), so weight by seconds.
- Versions: the import keeps a re-post under one name as `<stem>__<sha12>.<ext>`; `backcast.archive` reads one file per
  `files.original_name`, the newest, and reports the rest as a `superseded` Issue. A real-time daily file saved before
  its operating day ended is skipped by the import.

## NYISO data terms

- No login, key or registration is needed for any product this package reads.
- NYISO's Legal Notice gives no licence in the site's form or content and does not mention the data files. Treat
  redistribution as unsettled: users download the files themselves. No NYISO file ships in this repository, and
  nothing read from one does beyond the zone, external-zone, proxy-bus and reference-row names in the tables and the
  file names and column layouts the readers parse.

## Never do

- Never request or fetch CEII: Gold Book Table VI-1, TCC model data, power-flow cases, anything behind Market Access.
- Never infer which unit or location sits behind a masked generator, sink or bidder ID.
- Never commit raw market files, and never add code that contacts an ISO host.
- Never edit a parameter row in place to change history; close the old row and add a new one.
- Every test fixture is invented; never copy a value from a NYISO file into one.
