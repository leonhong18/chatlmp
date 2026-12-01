# chatlmp-ieso

## What this is

`chatlmp-ieso` is the IESO (Ontario) market package of Chat LMP. It loads into the core (`chatlmp`) as the plug-in
`ieso`, on top of the shared market method `chatlmp-markets` (the plug-in `markets`). It holds IESO's market rules as
dated, cited parameter tables, the IESO `Market` built from them, rule modules, readers for IESO's public report files,
the back-cast ladder (E0 and E1 on published prices; E2 a fundamental model of the reference price, never a re-clear),
the ops `ieso.interties`, `ieso.oemp` and `ieso.import`, and the IESO sections of the Markets view (`frontend-ext/`).

IESO in one paragraph: the day-ahead market clears against IESO's own demand forecast in three passes; real time is a
five-minute dispatch; prices are a reference price plus marginal losses plus congestion, clipped to [-C$100, C$2,000].
Offers and bids are never public, so the supply side cannot be replayed. Everything is Canadian dollars.

## Running the tests

From the repository root:

```sh
uv sync --package chatlmp-ieso
uv run --package chatlmp-ieso pytest markets/ieso/tests            # -m 'not hardening' for a quicker loop
```

`tests/conftest.py` sandboxes every path (`CHATLMP_DATA`, `CHATLMP_AGENT_DATA`, ...) under the package's git-ignored
`sandbox/` folder, blocks network connections, and passes the same variables to every subprocess (`sandbox_env`).
`tests/test_backcast_recorded.py` runs the ladder on your own files and skips, saying so, when the files folder is empty.
The frontend checks (`tests/test_panels.py`, `tests/test_ui_marks.py`) run on this
repository's `frontend/` with chatlmp-markets' extension (`markets/common/frontend-ext/README.md`, "Checking it") and
skip, saying so, without `frontend/node_modules` or node.
`uv run --package chatlmp-ieso python -m chatlmp_markets.params validate markets/ieso/src/chatlmp_ieso/params` checks the
tables.

## Files folder and import

- IESO's public reports are plain files at https://reports-public.ieso.ca/public/ (no key, no login). A person downloads
  them by hand; `chatlmp ieso import --files PATH` (`data/imports.py`) checks each one (name, header, content) and copies
  it into the files folder: `$CHATLMP_IESO_FILES`, else `$CHATLMP_DATA/ieso/files/`. Everything the package keeps by
  default (files, `backcast/`, `nodes/`) is under `$CHATLMP_DATA/ieso/`, never under `$CHATLMP_DATA/markets/ieso/`, which
  a fetch replaces whole. It reports `imported`,
  `unchanged` or `refused` per file and writes atomically. A later download of a name already there takes the name;
  the earlier file is kept beside it as `<stem>__<sha12>.<ext>`, never lost. `IesoData.import_files(paths)` and
  `IesoData.files_dir()` expose the same for a shared `markets import`, which does not exist yet.
- `IesoData.generators(day)` (`fleet.py`, the Generator Output and Capability report) and `IesoData.demand(day, hour)`
  (`load.py`, the hourly Ontario and zonal demand reports) read your own files for the network case's G1 and L1.
- `src/chatlmp_ieso/reports.py` (standard library only) is the one list of report names the identifier accepts, the
  adapter of each, CSV headers, the terms quote and `ATTRIBUTION`, IESO's copyright notice. Every op result that shows
  IESO report content carries that notice (`notes.STATEMENTS["attribution"]`, the `attribution` field of `ieso.*` ops).
- `data/market_data.py` (`IesoData`) reads every file under the folder by IESO's own names. The Market's intertie zones
  come from your own day-ahead intertie file (`market_on`), never from a shipped list.

## Layout

- `src/chatlmp_ieso/plugin.py`: `PLUGIN`, `MARKET`, `MARKET_ON(day)`, `DATA`, the doctor inputs.
- `src/chatlmp_ieso/cases.py`: the network cases `ieso-osm` and `ieso-ac-osm`, read from the data release's asset `ieso`
  (`chatlmp_markets.release.case_dir`), each with its notice; `tests/test_cases.py` checks them on an invented asset.
- `src/chatlmp_ieso/market.py`: `build(as_of, interties=...)`; `rules/`: one module per IESO rule.
- `src/chatlmp_ieso/params/`: the tables and `KEYS.md` (every key, and the gaps); `docs/sources.md`: every cited document.
- `src/chatlmp_ieso/data/`: one adapter per report family (`data/__init__.py` has the table), `files.py` (names, headers,
  the EST time base), `imports.py`, `market_data.py`.
- `src/chatlmp_ieso/backcast/`: the ladder; `nodes/`: the node registry and matching (built outside the repository).
- `src/chatlmp_ieso/commands/ieso.py`: the ops; `notes.py`: every statement an agent must be told, once;
  `docs/guide/ieso.md`: the market guide (`python -m chatlmp_ieso.guide`), which quotes them word for word.
- `fleet.py` and `load.py`: generators from IESO's Generator Output and Capability report and load from its hourly
  demand reports, read from your own files.
- `tests/`: invented fixtures only (`tests/synthetic.py` writes `tests/fixtures/synthetic/`, marked `SYNTHETIC`). The core's
  hardening suites run on the public IEEE 118-bus case from the data folder (`chatlmp cases fetch`; never shipped) and
  skip, saying so, without it.

## Rules

- **No ISO data in git.** No IESO report file, and nothing derived from one: no pricing-node, intertie-zone, constraint
  or generator list, no price, limit or count read from a real file. The only exception is the report format the readers
  parse (report and column names, the reference row's `.REFERENCE:LMP` suffix and the `ONTARIO_ZONAL_PRICE` label in
  `data/prices.py`); a real location name is never one: the reference row is found by its suffix. Code that reads such files from the
  user's folder is fine. Rule parameters cited to the IESO Market Rules or Market Manuals stay, each with its citation.
- **IESO content is not Apache-2.0.** The tables, `KEYS.md`, `docs/sources.md` and quotations restate IESO documents:
  they carry IESO's notice (each table's header, `reports.ATTRIBUTION`) and stay under IESO's non-sublicensable terms
  (`NOTICE`). Keep the notice on any new table or quotation.
- **Invented fixtures only**, generated by the package's own code and marked with a `SYNTHETIC` file at the folder's root.
- **No automated fetch.** Nothing in this package contacts IESO or any other host; there is no downloader and no
  credentialed API. Never use IESO's credentialed Reports API, CEII, IESO's network model, or anything behind a login.
- **Attribution.** Anything reproduced from IESO data carries `reports.ATTRIBUTION` verbatim.
- **Parameters.** One row per `(key, effective_from)`; never edit a value in place: close the old row and add a dated,
  cited one. Every key is listed in `params/KEYS.md`; `low` confidence rows start their note with `open:`.
- **Statements.** Change what an agent is told in `notes.py` and the guide together; `tests/test_docs_statements.py`
  holds them equal.
- **Time base.** Every IESO hour is EST hour-ending 1 to 24, all year; canonical times are UTC interval ends.
