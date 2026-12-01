# chatlmp-miso

The Chat LMP market package for MISO (Midcontinent ISO: day-ahead and real-time energy plus operating reserves, across
North/Central and South): the core plug-in `miso`, which requires `markets` (`chatlmp-markets`, `markets/common` in this
repository). The agent's guide is `docs/guide/miso.md` (`chatlmp markets guide --market miso` prints it).

## MISO's terms come first

- MISO's website terms forbid automated access ("agents, robots, scripts, or spiders") and reproducing, distributing or
  creating derivative works of its content (`params/access.csv`, keys `terms.miso.*`). So: no code here downloads
  anything or contacts a MISO host (no URL builders, no HTTP clients), and nothing is derived from MISO data files
  fetched by script (every MISO-authored document behind the parameter rows and the readers, the governing documents,
  the Readers' Guides, the stakeholder decks and the white paper, was read from a copy first obtained by an automated
  download, no longer kept; `docs/sources.md` says so and lists re-reading them from hand-saved copies as open). A person saves the files by hand and files them with
  `chatlmp miso import --files <folder>`.
- Never commit MISO files (prices, constraints, offers, node lists, in any form), never use them as fixtures, and never
  ship values read off them (hub, node or interface names, counts, layouts observed in a file). A reader's layout comes
  only from a MISO Readers' Guide named in `docs/sources.md` (section 5), and only what the guide shows; every other
  product is read through the user's column mapping (`data/mapped.py`). Tests use invented files (`tests/fixtures/`):
  in a guide's layout, or in an invented layout read through the invented example mapping. MISO prices cannot back a
  published price comparison: MISO is at most "matched, not price-verified", and E2 runs on the user's machine only.
- Never request CEII (network models, planning cases). Never infer the unit or location behind a masked offer.

## Layout and running

- `src/chatlmp_miso/plugin.py`: `PLUGIN` (doctor input `miso_params`, feature `miso.market`), `MARKET`, `MARKET_ON` (the
  market as of an operating day) and `DATA` (the archive for the generic `markets.*` ops).
- `market.py`: the `Market` and its reference catalogues (`SERIES`, `REGISTRIES`, `PRICE_SOURCES`, `resolver()`).
  `tables.py` is the only reader of the parameter tables. `rules/`: the rule modules (the table in `rules/__init__.py`).
- `cases.py`: the network cases `miso-osm` (DC slice) and `miso-ac-osm` (physical branches only; AC does not converge
  yet), approximate public reconstructions from OpenStreetMap with OpenStreetMap plants and a placeholder load (not
  MISO's model), read by the shared release-case provider (`chatlmp_markets.release.cases`, which words the notice,
  its verification line and the unavailable reason) once `chatlmp markets fetch miso` (the ODbL network
  release 2026.12.01, nothing from MISO) or a local `chatlmp markets build miso` has put them in
  `<data dir>/markets/miso/`. That folder is replaced whole by a fetch, so MISO's own files never go
  there: they live under `<data dir>/miso/` (`files.data_home()`). Tests use an invented release
  (`tests/fixtures/release_case.py`).
- `files.py` (standard library only): the archive (`files_root()`: `$CHATLMP_MISO_ARCHIVE`, else
  `<data dir>/miso/archive`, laid out `<product>/<YYYY-MM-DD>/<name>`), the product name patterns
  (`PATTERNS`), versions (`original_name`, `in_force_files`) and `import_files`. `data/inbox.py` adds the parser checks
  and the invented-file refusal; `commands/files.py` is the op `miso.import`.
- `data/`: a reader per product whose layout a Readers' Guide documents (the table in `data/__init__.py`; each module
  docstring cites its guide), and `mapped.py`, the generic reader for every other product, driven by a column mapping
  the user supplies (`<archive>/mapping.toml` or `$CHATLMP_MISO_MAPPING`; `mapping.example.toml` is an invented
  example).
  `backcast/`: the exactness ladder (`ladder.py`), the archive reader (`data.py`, `MisoData`), masked supply, E2.
- `commands/`: `miso.rdt`, `miso.elmp-effect` (jobs) and `miso.import`; `commands/notes.py` holds what every help text
  and the guide must say (`tests/test_docs.py` holds them there). `api.py` serves the read-only `miso.*` ops to
  `frontend-ext/` (MISO's sections of the Markets view; `frontend-ext/README.md`).
- Tests: from this folder, `pytest -m 'not hardening'`, then `pytest -m hardening`. `tests/conftest.py` points every
  Chat LMP path into `sandbox/` (git-ignored) and fails any test that opens a network connection. `tests/core_suites.py`
  reads the core's agent test helpers from the repository root's `tests/`. Pass the sandbox variables to any process
  you start by hand (`CHATLMP_SETTINGS=` and `CHATLMP_DATA`, `CHATLMP_AGENT_DATA` inside `sandbox/`).
- Fixtures: `tests/fixtures/miso_synth.py` writes `tests/fixtures/synthetic/` (with its `SYNTHETIC` marker; `biff.py`
  writes the `.xls` ones); `tests/test_adapters.py` fails when the committed copies drift. No archive file is
  committed: `tests/conftest.py` builds the five-minute zip at test time beside a copy of the folder, and points
  `CHATLMP_MISO_MAPPING` at the invented example mapping. Every invented file carries the
  mark `data._read.INVENTED`; the import and the archive reader refuse such a file outside an archive marked invented
  (a `SYNTHETIC` file at its root; `conftest.invented_archive`). `miso_world.py` is the back-cast's synthetic MISO.

## How the Market is built

- `market.build(as_of)` gives the structure as of a day; `MARKET_ON` serves it per operating day. Dated numbers are
  parameter keys, filled on a day by `chatlmp_markets.model.dated.resolve`. Most rule rows start at 2024-09-30: `build`
  refuses earlier days.
- The package names no location: hubs and their members come from a node registry a person supplies
  (`<archive>/nodes/`), so E0 recomputes a hub only when one is there.
- Never hard-code a value the tables hold. A missing value raises `Unresolved` or carries an `open` note; it is never
  defaulted. A new value means a new cited row and its `params/KEYS.md` entry.
- One area (`MISO`, energy price MEC, load-weighted reference) and no links; the RDT is `Market.injection_rows`. DA:
  `da_market` (SCUC, SCED, SCED-Pricing) then `da_rac`. RT: `lac` then `rt`. No adder run.

## Data

- `chatlmp_miso.data.parse(path)` picks the product from the file name and returns `Parsed(info, records, notes)`; a
  file that does not fit raises `FormatError` naming the file and the problem. Nothing is defaulted or guessed.
- File dates: a price file's name carries its operating day; the constraint, power-balance, load, fuel-mix, margin and
  interchange reports are named by publish day: read the days from `FileInfo.days`, never from the name.
- Time: EST all year (`data/_time.py`); hour-ending labels end at D 00:00 EST + h.
- Signs (`data/records.py`): LMP, MCC and MLC as posted; MEC = LMP - MLC - MCC. Shadow prices are read as posted
  negative (`mu` = -posted), a sign no governing document states; E1 re-checks it on filed files. The next-day
  interchange report's sign comes from its Readers' Guide (imports positive); a mapped interchange series takes the
  sign its mapping states.

## Parameter conventions

- Columns, in order: `key, value, unit, effective_from, effective_to, doc, version, section, url, confidence, note`. One
  row per `(key, effective_from)`; ranges for one key never overlap; a key lives in one file.
- Never edit a row in place when a rule changes: close it (`effective_to`) and add a new one. The biggest switch is
  2025-09-30 (VOLL, ORDC, circuit breakers).
- Every row cites a governing document, a monitor report or a deck: `doc`, `version`, `section`, an `https` URL (a
  Readers' Guide with no URL recorded is cited by its own title, the `url` empty). No row is read off a MISO data file,
  and none cites the page that lists MISO's data files (`tests/test_params.py`).
- `confidence`: `high` (a primary governing document), `medium` (one version, a monitor report, a deck or a chart),
  `low` (old, unverified or conflicting; needs a note). `open:` in a note names what would settle a value;
  `unconfirmed` values are refused or flagged, never defaulted. `Known true as of <date>` marks a row whose
  `effective_from` is only the cited document's version stamp.
- Adding a key: edit the CSV, add it to `params/KEYS.md`, run the tests, and update `docs/sources.md` for a new document.
