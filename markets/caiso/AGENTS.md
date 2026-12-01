# chatlmp-caiso

The California ISO (CAISO) market package of Chat LMP: the day-ahead and real-time markets, the Western Energy Imbalance
Market (WEIM) and the Extended Day-Ahead Market (EDAM). `CLAUDE.md` is a symlink to this file. The agent guide is
`docs/guide/caiso.md`; the user-facing page is the repository's docs/markets/caiso.md.

## What it is

- A Chat LMP plug-in (`caiso`, entry point `chatlmp.plugins`) on the shared market layer `chatlmp-markets`
  (`markets/common`): CAISO's rules as dated, cited parameter tables, the `Market` built from them, readers for OASIS
  files you download yourself, the back-cast ladder E0 to E2, five ops of its own (`caiso.files`, `caiso.import`,
  `caiso.footprint`, `caiso.ghg`, `caiso.ir`; everything else is the generic `markets.*` reading `DATA`) and the Markets
  view's CAISO sections (`frontend-ext/`).
- No CAISO file ships, and no figure computed on one is published. What the package keeps from CAISO, all public:
  rule parameters restated, with citations and short quotes, from its tariff, business practice manuals and the OASIS
  Interface Specification (credited in `NOTICE`); the published file format the readers check (column names, report
  and region codes, the `CA ISO-TAC` label, the `-APND` suffix, HE25); and the public balancing-area codes. The readers
  find a BAA's ELAP as `ELAP_<BAA>-APND`, generalised from the one example the OASIS Interface Specification gives
  (`ELAP_PACE-APND`) and checked against your own pricing-node list; the tests use that example and invented codes.
- **Network cases** (`cases.py`): `caiso-osm` (DC) and `caiso-ac-osm` (physical branches only; AC does not converge
  yet) are registered from the data release asset `caiso` (`chatlmp_markets.release.case_dir`). The release is
  published (2026.12.01): both are available once `chatlmp markets fetch caiso` installs the asset or
  `chatlmp markets build caiso` builds it locally; the unavailable reason follows the pins
  (`release.cases.released`), so tests assert both wordings. Each carries the shared notice and the shared verification line
  (`chatlmp_markets.verify.reader`: the label of `<data>/markets/verification/caiso.json`, which
  `chatlmp markets verify --market caiso` writes, else of one packed in the asset, with what blocks it and what the
  label means); `tests/test_cases.py` holds them on an invented four-bus case. Their generators are OpenStreetMap plants and their
  load is a placeholder: no EIA-860 or EIA-930 data is placed on them.
- **Back-cast.** E0 is a reading check of published files, not a comparison with a computed price; only its identity bar
  is hard, and E1 and E2 are report-only (`ok: null`, "not checked"). No result from real days ships with the package:
  the tests assert known answers on invented files.

## Running the tests

From the repository root:

```sh
uv sync --package chatlmp-caiso
uv run --package chatlmp-caiso pytest markets/caiso/tests                       # the suite, hardening included
uv run --package chatlmp-caiso pytest markets/caiso/tests -m 'not hardening'    # a quicker loop
```

`tests/conftest.py` sandboxes every run (the core's `chatlmp.testing` overlay and leak guard): never run `chatlmp` against
the real data folder from a test. The `real_files` tests read your own OASIS downloads from `$CHATLMP_CAISO_REAL_FILES`
and skip, with that reason, when it is unset. The frontend checks (`tests/test_frontend_ext.py`, `tests/test_ui_marks.py`)
skip without `frontend/node_modules` or chatlmp-markets' extension (frontend-ext/README.md, "Checking it").

## Files and import

- **No automated fetch.** Nothing in the package contacts OASIS or any CAISO API. A person downloads OASIS files by hand
  (https://oasis.caiso.com) and runs `chatlmp caiso import --files PATH` (op `caiso.import`; `--files` repeats).
- **Own data under `<data>/caiso/`:** the files folder `$CHATLMP_CAISO_FILES`, else `<data>/caiso/files`
  (`<data>` = `$CHATLMP_DATA`, else the core's data folder), back-cast results `<data>/caiso/backcast`, node registries
  `<data>/caiso/nodes`. Never write under
  `<data>/markets/caiso/`: that is the release asset, replaced whole by a fetch or build of it (`tests/test_own_data.py`). The readers take any tree under it and identify each file by its own OASIS name; of two
  versions of one report and days, the newest generation stamp wins.
- **Import** accepts only names the package recognises whose content the product's own adapter reads (`importer.py`),
  reports `imported`, `unchanged` or `refused` (with the reason) per file, writes atomically, and never overwrites a
  different file of the same name unless the readers cannot read the one there. `chatlmp caiso files` lists what
  is there, with CAISO's terms and the credit line.
- **The hook:** `CaisoData.import_files(paths) -> dict` and `files_dir() -> Path` (`backcast/provider.py`, logic in
  `importer.py`); `chatlmp caiso import` calls them. There is no `chatlmp markets import` command yet; when the shared
  layer adds one, it is to call the same hook.

## Layout

| Path | What |
|---|---|
| `src/chatlmp_caiso/params/*.csv`, `params/KEYS.md` | The dated, cited parameter tables (one row per key and date) and every key's meaning |
| `src/chatlmp_caiso/plugin.py`, `market.py`, `tables.py` | The plug-in, the `Market` built from the tables, the table reader (`Reader` records every key read) |
| `src/chatlmp_caiso/files.py` | What the readers know about OASIS files: report names and patterns, the adapter of each product, the terms quote and the credit line (standard library only) |
| `src/chatlmp_caiso/data/` | One adapter per OASIS report family on `oasis.py` (names, zips, error files, CSV tables, issues) and `clock.py` (CAISO's hour numbering, HE25) |
| `src/chatlmp_caiso/rules/` | One module per CAISO rule, each naming its source sections |
| `src/chatlmp_caiso/backcast/` | The ladder (`ladder.py`), clearing on the shared engine (`clearing.py`), the data provider `CaisoData` (`provider.py`), E1 and E2 |
| `src/chatlmp_caiso/nodes/` | Builds a node registry on your machine from your own files (nothing of it is in the package) |
| `src/chatlmp_caiso/commands/` | The `caiso.*` ops and `notes.py`, the statements every op, help text and the guide must carry |
| `src/chatlmp_caiso/api.py`, `frontend-ext/` | The Markets view's route to `caiso.*` and CAISO's sections of the view |
| `docs/guide/caiso.md`, `docs/sources.md`, `docs/skill-recipe.md`, `bench/` | The agent guide (the wheel carries it), the governing documents, the skill recipe, the benchmark tasks |
| `tests/fixtures/` | Invented OASIS files written by `tests/fixtures/make_oasis.py` (real layouts, invented values); tests zip them at run time |

## Rules an agent must keep

- **No ISO data in git.** Never commit OASIS downloads, prices, node or hub lists, registries, constraint lists or any
  figure measured on real files, and never derive table rows from them. That holds for docstrings, comments, tests,
  fixture generators, help text and docs too: state what a file can show as behaviour, without its numbers, ids or
  dates. Code that reads a user's own files is fine.
- **Invented fixtures only.** Every fixture comes from the package's own generator with invented values and carries its
  mark; a real file may teach a layout, never supply content.
- **No automated fetch.** Never add code that downloads from OASIS or any CAISO API; the user imports files by hand.
- **Credit the California ISO** wherever OASIS content is shown: every `caiso.*` result carries `credit` at its top
  level and in its provenance ("Source: California ISO (OASIS)"), every `markets.*` result on CAISO carries "Source:
  California ISO" (`files.MARKET_CREDIT`; `markets params` shows tariff and manual rows, not OASIS), and every
  Markets-view card that shows OASIS figures shows the OASIS line. CAISO's terms allow no copying, reproducing or republishing of
  its material except as authorized; they authorize use that keeps its notices intact and credits the California ISO,
  and bar use of its API for benchmarking or competitive purposes.
- **Never request, open or use CEII**: the Full Network Model, planning cases, anything behind a login.
- **Never attribute a masked offer** to a unit or a location, by any route (names, prices, timing).
- **Every parameter is cited.** A value comes from the tables by key through `tables.Reader`; add a row with its
  citation and a `KEYS.md` line, never a literal. Rule parameters cite the tariff, a business practice manual or the
  OASIS Interface Specification. A row whose evidence is a CAISO file that was read does not belong in the tables: the
  file-format facts the readers need (component names, decimals, codes, labels) are named constants in the adapters
  (`data/oasis.py`, `data/lmp.py`, `data/clock.py`), checked against the user's own files when they are read.
- **Agent docs move together.** A new statement an agent must know goes in `commands/notes.py` and the guide;
  `tests/test_agent_docs.py` fails until they agree.
- Never put local absolute paths, usernames or machine names in committed files.
