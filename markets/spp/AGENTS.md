# chatlmp-spp

The Chat LMP market package for SPP (Southwest Power Pool, Integrated Marketplace): the core plug-in `spp`, built on the
shared market layer `chatlmp-markets` (`markets/common`, plug-in `markets`). It holds SPP's **dated, cited market
parameters**, the **`Market` definition** built from them, SPP's **rule modules**, its **file readers** and its
**back-cast ladder** (E0, E1, E2; E3, the network slice, is not built yet). The user's guide is `docs/markets/spp.md` at
the repository root; the agent's guide is `docs/guide/spp.md` (`chatlmp markets guide --market spp`).

## Commands

- From the repository root: `uv sync --package chatlmp-spp`, then `uv run --package chatlmp-spp pytest markets/spp/tests`.
  `-m 'not hardening'` skips the agent-hardening suites (real CLI and MCP processes; `docs/hardening.md`), which load the
  core's own test helpers from the repository's `tests/`.
- A default run skips, and counts at its end (`tests/conftest.py` `NOT_RUN`): the real-file tier (`CHATLMP_SPP_REAL`), the
  recorded-day tests (`CHATLMP_SPP_RECORDED`) and the frontend checks (`CHATLMP_SPP_UI_CHECKS=1` with the repository's
  frontend installed). State a run's counts with those preconditions. The Markets view's SPP sections have not been
  checked in a browser: say so when you describe them.
- `uv run python -m chatlmp_markets.params validate markets/spp/src/chatlmp_spp/params` checks the tables.
- `tests/conftest.py` sandboxes every path (`CHATLMP_DATA`, `CHATLMP_AGENT_DATA` under the git-ignored `sandbox/`) on
  top of the core's session sandbox and leak guard (`chatlmp.testing`), and passes the variables to every subprocess
  (`sandbox_env`). Never run a bare `chatlmp` command against real data.

## Your SPP files

- The package ships **no SPP file and no downloader**, and nothing in it contacts a host. A user downloads SPP's files
  from its public Integrated Marketplace portal under SPP's terms (non-commercial use with citation; commercial use needs
  SPP's written authorization) and copies them in with `chatlmp spp import --files PATH` (`commands/import_files.py`).
- The folder: `$CHATLMP_SPP_FILES` when set, else `<data>/spp/files` (`files.folder()`). The readers read any tree under
  it by the files' own SPP names (`data.names.identify`); the newest file wins per product and day. Everything else the
  package keeps (back-cast results, a copied node registry, curation) is under `<data>/spp/` (`files.data_home`), never
  `<data>/markets/spp/`: `chatlmp markets fetch spp` replaces that asset folder whole.
- `src/chatlmp_spp/files.py` (standard library only) is the one list of products the package reads: file-name patterns,
  leading headers, portal pages, unverified names (`UNVERIFIED`), the terms quote and the citation every result carries
  (`CREDIT`). `importing.py` holds the import rules (a name the package reads, content with that product's header, and
  a whole file its adapter reads);
  `SppData.import_files(paths)` and `files_dir()` are the hook the op calls, and a shared `markets import` would call
  (the shared layer has no such command yet).
- Never commit a data file (`.zip`, `.parquet`, `.npz`, `.xlsx`, ...): generate it at test time. A file named like an SPP
  export, or holding an export's header words, belongs only in a `tests/` folder marked `SYNTHETIC`; the parameter
  tables restate facts in their own words (`tests/test_params.py`).

## Layout

- `plugin.py`: `PLUGIN` (requires `markets`; doctor inputs `spp_params`, `spp_files` and `spp_network`, feature
  `spp.market`, the ops and the route),
  `MARKET()`, `MARKET_ON(day)`, `DATA()`.
- `commands/spp.py`: `spp.areas`, `spp.dc-ties`, `spp.curves`; `commands/import_files.py`: `spp.import`, the one write op;
  `commands/facts.py`: SPP's statements for an agent (op help, `must_know`, the generic ops' notes), held equal to
  `docs/guide/spp.md` by `tests/test_spp_docs.py`. `api.py`: `POST /api/spp/op/<name>` for `frontend-ext/`.
- `cases.py`: the four network cases of the data release (`spp-osm`, `spp-ac-osm`, `spp-west-osm`, `spp-west-ac-osm`,
  asset `spp`, feature `spp.network`), each with the shared notice and the shared verification line
  (`chatlmp_markets.verify.reader`: the label, what blocks it, and what it means); `markets verify --market spp` judges
  SPP East only: its file reports the West build's N1, N3 and N4 figures beside the East's, marked `judged: false`
  (reported, never judged), and no label applies to the West cases, whose notices say so (`WEST_NOT_MEASURED`). AC
  does not converge on the `-ac-osm` cases yet, and their titles say so. `tests/test_cases.py` on an invented asset.
- `frontend-ext/`: SPP's five sections of the Markets view (`README.md`); no view or key of its own; each card shows SPP's
  citation.
- `market.py` (`build(day)`, `on(day)`), `references.py`, `clearing.py`, `tables.py` (the reader), `rules/` (one module
  per rule family; a stub raises `rules.NotYetSupported`), `backcast/` (`ladder.py`, `data.py` = `SppData`, `e2.py`,
  `run.py`), `data/` (one reader per portal product family), `nodes/` (the node registry built from the user's own
  registry files and its match to the network; writes outside the repository).
- `params/*.csv` and `params/KEYS.md`: every parameter with its citation; `docs/sources.md`: the governing documents.
- `tests/fixtures/spp/`: invented files in SPP's exact formats, written by `tests/fixtures/make_spp_fixtures.py` (edit the
  generator, never the files), marked by a `SYNTHETIC` file; `tests/fixtures/spp_world.py` and `tests/hardening/world.py`
  build invented worlds the same way.

## How the `Market` is built

- `build(day)` reads every value from the tables on that day. **No number the tables hold is written in code.** A key with
  no row on the day raises `MissingParam`; many rules are dated at the document read (`open: onset`), so the earliest day
  that builds is 2026-11-03 (`market.FIRST_BUILT`) until those onsets are backfilled. Never backdate.
- A new value goes in the tables first (row, citation, `KEYS.md` line), then the code reads it by key.

## Parameter conventions

- Columns: `key, value, unit, effective_from, effective_to, doc, version, section, url, confidence, note`; one row per
  `(key, effective_from)`; a key lives in one file; `effective_to` is inclusive; rows of a key never overlap.
- Every row cites a public primary source (tariff, Protocols, market monitor reports, SPP's public pages). Keep only rule
  parameters and published facts: never a row read off SPP's downloaded data files (node, hub-member or registry lists,
  flowgates, prices, counts or values measured on real files). `tests/test_params.py` holds this.
- `confidence`: `high` read in the primary text; `medium` inferred or onset unchecked; `low` open. Close a row and add a
  new one; never edit a value in place.

## Rules an agent must keep

- **No ISO data in git.** No SPP file, and none of its content (rows, ids, names, timestamps, limits, node lists,
  registries, constraints, prices), in the package, its tests, its docstrings or its docs, and no figure measured on SPP
  files. Code that reads such files from the user's folder is fine. The tables carry cited facts and short quotes from
  SPP's public documents. The market page states no figure that no committed `verification.json` holds.
- **Invented fixtures only**, written by the package's generators and marked `SYNTHETIC`: round or made-up values and
  `SYN*` names, plus only public names SPP's own reports use (areas, the West DC ties, the trading hubs).
- **No automated fetch.** Never add a downloader, a scheduled fetch or a network call; `spp.import` reads local files only.
- **Never request, use or infer CEII** (network models, planning cases, shift-factor tables). The network is reconstructed
  from public data.
- **Never infer which unit, company or location sits behind a masked offer code.**
- No test reaches the network (`tests/conftest.py` blocks internet sockets).
- A new agent write path gets a `chatlmp.agent.testhooks` point (`spp.e2.hour`, `spp.import.file`).

## Maintaining this file

Keep this file for knowledge useful to almost every future agent session in this package. Do not repeat what the code
already shows; point to the authoritative file or command instead. Prefer rewriting or pruning entries over appending.
