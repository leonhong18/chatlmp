# The shared market method

`chatlmp-markets` is the code every market package builds on. In this repository the market packages are PJM
(`chatlmp-pjm`), MISO (`chatlmp-miso`), SPP (`chatlmp-spp`), NYISO (`chatlmp-nyiso`), CAISO (`chatlmp-caiso`) and IESO
(`chatlmp-ieso`), and ERCOT's package (`chatlmp-market-ercot`) adds a case but no market: all are members of the
repository's uv workspace beside this one ("Installing and pointing at data", below). An agent can learn it from this page, which `chatlmp markets guide` prints
from an installed package; `chatlmp markets guide --market <id>` prints that market's own facts first, then its
package's own guide, then this page. Whoever writes a package reads `chatlmp markets guide --authoring`.

Start here, in this order:

```sh
chatlmp markets list                              # every loaded market and which data each has
chatlmp markets guide --market pjm                # its components, signs, references, time base, lag, terms, its guide
chatlmp markets decompose --market pjm            # E0 on its last day of prices
chatlmp markets constraints --market pjm --interval 7   # what bound in one interval of the day
chatlmp markets backcast --market pjm --rung E1   # E1 over the last seven days (a job)
```

A result leads with what must be read first: `synthetic`, `ok`, `partial`, `reasons`, `issues`, `notes`, `market_notes`,
and `credit` (the line a market's terms require on whatever shows its data; keep it with anything you reproduce), ahead
of its bulky arrays. So reading the first few kilobytes of a result is enough to know whether its numbers can be used.

**`ok` has three values.** `true`: a check had something to test and every check passed. `false`: one failed; `reasons`
says which. `null`: **not checked**: nothing was enforced (a rung with no bar, a day on which no constraint bound), so
the scores are report-only and never a pass. Never report a `null` as a pass. `markets backcast` also lists what it
`checked` and the metrics no check or bar enforces (`ungated`).

## What the agent must always keep in mind

- **Components and their signs.** A price is the sum of its components. Each market's posted columns and signs are data
  (`Market.components`); they are mapped once, into the canonical frame, where `lmp = energy + loss + congestion + …`,
  `loss = −ℓ·energy` and `congestion = −Σ SF·μ` with μ ≥ 0. Inside `infer/` and E0 there is only that frame. NYISO, for
  one, posts congestion as −γC: its sign (−1) is in the record, never in the code. Read them with `markets list --market <id>` or
  `markets guide --market <id>`.
- **The reference.** An area's energy price and every ℓ are against that area's reference: a single bus (NYISO), a
  set of load weights that changes by run (MISO, PJM), or one per area in a market with several. `Area.reference_da` and
  `reference_rt` name it. Never compare two markets' energy prices without saying what each is against.
- **The time base.** Every interval here is its canonical **UTC interval end**, whatever the source's local columns
  (EST all year, prevailing time, GMT, HE25, a repeated hour). `Market.time_base` names the source's base and
  `timeline/` holds the adapters. Never order or join on a local clock.
- **The offer-disclosure lag.** Offers are public only after each market's lag; a market's package states it through
  `MarketData.offer_disclosure()`, and `markets guide --market <id>` prints it or says it is not stated.
- **Currency.** Every price and money figure is in its market's own currency, and nothing is ever converted. `markets list`,
  every result that carries money and `markets guide --market <id>` give the ISO 4217 code (`Market.currency`, default
  USD; a dated market names a `currency_key`), and back-cast errors are per MWh in it. So 0.01 from a market priced in
  Canadian dollars and `$0.01` from PJM are not one unit: never add or compare two markets' figures without saying so.
- **Masked offers are never attributed to units.** A masked code is not resolved to a unit or a location, in any
  market, ever. Supply is placed from public fleet data and scored against published aggregates. The shape of
  `backcast/masked.py` holds this: masked records carry no unit or location field, and placement is code-blind.
- **Each source's terms code.** Every result names, in `provenance.terms`, the terms codes its market's package states
  for what it read ("Terms codes", below); an empty list means the package states none, never that anything is allowed.
- **The network is reconstructed.** It is rebuilt from OpenStreetMap and published market outputs (`network/`). The real
  network model is **CEII and must never be requested**, used, or described as obtainable.
- **What is inferred.** `provenance.inferred` lists everything a result inferred rather than read, and
  `provenance.basis` is `published` only when that list is empty. Details below.
- **What is invented.** When what an op read is invented test data, `provenance.synthetic` is true, a `synthetic` field
  leads the result, and `provenance.basis` is `synthetic`: never present those numbers as real. Dated parameters
  (`markets params`) and `markets guide` are not marked by an invented archive, because what they print are real cited
  documents: the guide says instead, in `market.synthetic`, whether that market's archive is invented. The Markets view
  shows the same mark as a banner above every panel.

## Installing and pointing at data

The core (`chatlmp`) alone has no `markets` command: plug-in packages add their own. A working tool is the core, this
package (`chatlmp-markets`, `markets/common`) and one package per market: `chatlmp-pjm` (`markets/pjm`), `chatlmp-miso`
(`markets/miso`), `chatlmp-spp` (`markets/spp`), `chatlmp-nyiso` (`markets/nyiso`), `chatlmp-caiso` (`markets/caiso`)
and `chatlmp-ieso` (`markets/ieso`). All of them are members of the repository's uv workspace, and each market package
depends on the core and on this one, so from the root of a checkout:

```sh
uv sync --package chatlmp-pjm                            # the core, this package and PJM
uv sync --package chatlmp-pjm --package chatlmp-miso     # the same with MISO too: name every package in one command
uv sync --all-packages                                   # every package of the workspace
uv run --package chatlmp-pjm chatlmp markets list        # every loaded market and which data each has
```

Each `uv sync` replaces what the one before it installed: a later `uv sync --package chatlmp-miso` on its own removes
PJM again. A plain root `uv sync` installs the core alone, which has no `markets` command. `CHATLMP_PLUGINS` picks which installed
plug-ins load (`chatlmp_markets.plugin,chatlmp_pjm.plugin` loads only those two; empty loads none).

ERCOT's package, `chatlmp-market-ercot` (`markets/ercot`), is a case package, not a market of this layer: it depends on
the core and on this package (`chatlmp-markets[network]`, for the shared fleet, load and verification code) and adds the
case `ercot-osm`, but defines no `markets` market, so `markets list` does not name it and `markets guide --market ercot`
refuses. Its case opens with the core's own commands (`chatlmp dc --case ercot-osm`, for one) once it is built; the
repository's `docs/markets/ercot.md` says how.

Each market reads two kinds of data, kept apart in the data directory (`$CHATLMP_DATA`, written `<data>` below):

- **Its network cases**, `<m>-osm` (for DC studies: the market in full, its neighbours' bulk system as a physical
  ring, the rest of the interconnection as DC equivalents) and `<m>-ac-osm` (the market's physical branches only; AC
  does not converge on it yet), in `<data>/markets/<m>/`. They are approximate reconstructions from OpenStreetMap and
  public EIA and Census tables, not an ISO's model.
- **The files you download yourself** ("Your own files", below), in a folder of the market's own.

**The network data release is published** as release `2026.12.01`
(https://github.com/leonhong18/chatlmp/releases/tag/2026.12.01), and this package pins each of its assets by SHA-256.
`chatlmp markets fetch <m>` downloads the market's asset, checks it against its pin and unpacks it into
`<data>/markets/<m>/`; each case's notice then quotes the verification packed with it (the label, what blocks it and
what the label means). The alternative is to build the cases on your machine:

```sh
chatlmp markets build pjm --source <GeoPackage> --inputs <inputs.yaml>
```

`--inputs` is a YAML file naming public inputs by path (EIA-860, EIA-861, EIA-930, the Census county gazetteer, and a
few optional tables and settings); a key outside that list is refused, so no ISO file feeds the build. `--source` is
an OpenStreetMap power GeoPackage of one particular shape: the layers `power_line`, `power_substation_polygon`, `power_substation_point` and `power_plant`, with OSM's tags as
columns (`osm_id`, `voltage`, `circuits`, `cables`, `frequency`, `operator`, `name`, ...) and the geometry in a column
named `geom`, plus two columns an OpenStreetMap export does not write under those names: `ref_eia` (the plant's EIA
code) on `power_plant`, and `country` (a country label) on both substation layers. That GeoPackage comes from a
pipeline outside this repository, and nothing here writes one from an OpenStreetMap extract: with this repository
alone you cannot yet build the market cases from public OpenStreetMap data. The repository's
`docs/markets/data.md` describes the inputs file and the build.

## Your own files

No automated downloader is part of `chatlmp-markets` or a dependency of it, and nothing in this repository fetches an
ISO's data. You download each market's files yourself from the ISO's public site, under that ISO's terms, and file them
with the market's own import command. It copies each file it recognises (yours are never moved or changed) into the
market's files folder as `<product>/<YYYY-MM-DD>/<name>`, and says per file whether it was filed, kept, versioned or
skipped, with the reason. The folder is the one the market's own variable names, else a folder of its own in the data
directory:

| Market | Import command | Files folder |
|---|---|---|
| PJM | `chatlmp pjm import --files <file or folder>` | `$CHATLMP_PJM_ARCHIVE`, else `<data>/pjm/files` |
| MISO | `chatlmp miso import --files <file or folder>` | `$CHATLMP_MISO_ARCHIVE`, else `<data>/miso/archive` |
| SPP | `chatlmp spp import --files <file or folder>` | `$CHATLMP_SPP_FILES`, else `<data>/spp/files` |
| NYISO | `chatlmp nyiso import --files <file or folder>` | `$CHATLMP_NYISO_ARCHIVE`, else `<data>/nyiso/files` |
| CAISO | `chatlmp caiso import --files <file or folder>` | `$CHATLMP_CAISO_FILES`, else `<data>/caiso/files` |
| IESO | `chatlmp ieso import --files <file or folder>` | `$CHATLMP_IESO_FILES`, else `<data>/ieso/files` |

None of these folders is inside `<data>/markets/<m>`, which a fetch or a build replaces whole. Each market's own guide
(`chatlmp markets guide --market <id>`) lists the files it reads and their names; MISO's terms forbid automated access,
so its files are saved by hand. Where a market's package declares its files folder to `chatlmp doctor`, doctor lists it
as an input, with the folder it reads now and what is missing, so a wrong path shows there before any op refuses.

This package carries no ISO data: no rows, node or constraint ids, or figures measured on an ISO's files. What a market
package carries is in its own guide: its dated parameter tables, for one, whose every value cites the public tariff or
manual it comes from (`chatlmp markets params --market <id>`).

## How a market plugs in

A market package is one plug-in that `requires=("markets",)`. It defines `MARKET` (a `chatlmp_markets.Market`), and may
define `DATA` (a `chatlmp_markets.data.MarketData`).

```python
# chatlmp_pjm/plugin.py
from chatlmp.plugins import Plugin
PLUGIN = Plugin(name="pjm", requires=("markets",))
def MARKET():
    from .market import PJM; return PJM
def DATA():
    from .data import PjmData; return PjmData()   # a MarketData subclass; every member is optional
```

`MarketData` is how the generic ops reach the market's data. Every member is optional: a missing one makes the op that
needs it refuse, naming it, with `details.cause` `no_member`. A member that is there and found nothing refuses with
`no_data` and the market's own `no_data_reason` in `details.reason`. The members are `params_dir`, `archive`, `terms`, `price_days`, `prices`, `constraints`,
`aggregates`, `nodes_dir`, `hour_model`, `results_root`, `store_layout`, `scored`, `mitigation_cases`,
`offer_disclosure`, `vintage`, `no_data_reason`, `notes`, `next_steps` and `synthetic_mark`. A market's own ops are named
`<market>.*` (for example `pjm.contingency-graph`).

A world built for tests or a benchmark marks itself: it writes a file named `SYNTHETIC` at the archive's root (its first
line is the reason; real files never carry one), and every op that reads it says so. A provider with no archive
overrides `synthetic_mark(what) -> str | None`.

A package says what it knows about a generic op through `notes(op)` (statements for that op's help and result) and
`next_steps(op)` (lines for its `next`); it never edits the op. `no_data_reason(what, day, source)` puts the market's own
reason, such as a build floor, in a refusal. `prices` and `constraints` may return `Read(frame, issues)`, and the result's
`issues` lists what the adapter found.

A market with several price sources lists them in the E0 rung (`extra_sources`, or `sources` with a `default_source`). An
unqualified call reads the default; `--source` reads another (`markets list` names both). `price_days`, `constraints` and
`vintage` take it as an optional `price_source`: where `constraints` does not, a non-default source's binding constraints
are refused rather than taken from another process.

The generic ops, each with `--market <id>`: `markets.list`, `markets.guide`, `markets.decompose`, `markets.constraints`,
`markets.losses`, `markets.sf`, `markets.nodes`, `markets.backcast`, `markets.params`, `markets.mitigation`. The network
cases have their own: `markets.fetch` and `markets.build` (by asset id) and `markets.verify`.

## How a package ships its guide

A market package's own guide is `docs/guide/<id>.md` in its package folder (`markets/pjm/docs/guide/pjm.md`, for one).
`chatlmp markets guide --market <id>` prints it after the brief, reading it from beside the plug-in's top-level module. A wheel carries it through **one line in the package's
`pyproject.toml`**:

```toml
[tool.hatch.build.targets.wheel.force-include]
"docs/guide/pjm.md" = "chatlmp_pjm/docs/guide/pjm.md"
```

A checkout finds the same file at the package folder's root, so `uv run` needs no line; only an installed wheel does. A package
with no guide prints its brief and says that it ships none.

## The exactness ladder

`chatlmp markets backcast --market <id> --rung E0|E1|E2` scores one rung over days against the market's bars. E3 is
not built yet: `--rung E3` is refused (`unavailable`), whatever a package scores.

| Rung | What it proves | Needs | Basis |
|---|---|---|---|
| **E0** exact decomposition | The published prices are internally consistent and our reading of them is right: components sum to the LMP, one energy price per area-interval, every aggregate recomputes from its members | prices with components; weight tables | published |
| **E1** network at the point | Shift factors and loss factors that reproduce the published congestion and loss components on held-out intervals | E0 plus binding constraints with shadow prices | inferred: shift factors, loss factors |
| **E2** copper-plate energy price | The energy-price re-clear from public offers. For masked markets the published aggregates are the commitment inference's targets, so their scores (`fitted:<metric>`) say how well the fit met them, not that the model predicts them | offers (named or masked), demand and virtual bids, requirements and curves, commitment fixed or inferred | inferred, as the market's `HourModel` declares |
| **E3** nodal re-clear (not built: refused) | Planned: hub and zone prices with published binding constraints as rows on the reconstructed network, against a "congestion frozen" control | E2 plus a calibrated slice | inferred, as above |

With `--start D --days N` the window is the N calendar days from D. A window with no day with data at all is `not_found`
(exit 3), with the range of days that have data.
A rung with no data for a day lists it under `days_without_data`, with the reason, and the window is then not `ok`: its
verdict covers fewer days than asked. A bar with too few scored errors does not pass. What each rung's verdict rests on:
- **E0** checks the identity, the energy price, the aggregates, and the day's coverage (a file cut to a few intervals,
  or intervals with few of the day's locations, fails; a gap longer than an hour reads as a thinned hourly file unless
  the market states its source's `interval_minutes`).
- **E1** holds out every fourth interval with a binding constraint (and every fourth without), and scores the congestion
  residual only where congestion is published or predicted: zero against zero tests nothing. A day on which nothing
  binds is `not checked`, with a note; one on which constraints bind too few times to hold any of them out fails (too
  little to test). A window tested on some days only says on how many, first. A market's own E1 bar with a `min_n`
  asks for evidence, so a window with no congested held-out observation fails it. The projection method is tested on
  a projection fitted without the held-out intervals. `report_only` in a market's E1 spec scores a check without ever
  making it a reason. A day whose binding constraints outnumber its training hours cannot pin their shift factors, and
  its identifiability reason says the day has too few hours: a market whose E1 spec sets `pool_days` fits each day
  with the price days before it (named in a note) and still scores only that day's held-out hours.
- **E2** has no check of its own: with no bar in the ladder it is `not checked` (E3, when it is built, the same). For a masked market the
  aggregates the commitment inference was fitted to are scored as `fitted:<metric>`: they measure the fit, not the model.
  A metric the hour model's own inputs fix whatever the commitment (generation, where demand and net interchange are
  the published row's) is scored as `balance:<metric>`: it shows the published balance gap, never the model.

A missing input is never scored as if it were zero or present. An E2 hour that lacks one (its package says so with
`E2Hour.missing`, or a demand is absent or not a number, or the commitment had no generation target) is not cleared: a
reason gives how many hours and what they lacked, and the stored row's `missing` names it. An E0 aggregate missing a
member is not compared in that interval (`markets decompose` shows `present` against `members`), and one the source does
not publish is noted as not checked. Stored E2 rows are re-cleared whenever anything they depend on changes: any module
the rung reaches, the market's parameter tables, the classifier's flagged days (`backcast/stamps.py`).

## Refusals

No op invents data, and none contacts an ISO's host: the only op here that reaches the internet is `markets fetch`, for
the network data release. Each exit code is documented (`chatlmp guide`); these are the ones you will meet here:

| Code (exit) | When | What it names |
|---|---|---|
| `not_found` (3) | an unknown market, a day it has no prices for, an interval that is not in the day, a back-cast window with no day with data. `ercot` too: ERCOT's package adds a case, not a market | the loaded markets, or the days it has |
| `unavailable` (4) | the market lacks what the op needs; or its package's provider failed | the missing `MarketData` member and an inline example of it |
| `invalid_input` (2) | several price sources and none named, an unknown back-cast variant | the choices |

`markets.mitigation` runs forward what-ifs only and takes no day: replays read the published prices, which already carry
whatever mitigation the market applied.

## Masked-offer limits

- A masked code stays a code. Never infer, guess or cross-reference the unit or location behind it.
- Supply comes from public fleet data; the only yardsticks are published aggregates (capacity available, generation, net
  interchange, cleared reserves). Commitment inference on those aggregates does not recover individual units.
- A number built on masked supply is inferred, and says so.

## Provenance and inference flags

Every result carries a `provenance` block: the tool and engine, `run` (the run hash), `market`, `read` (what it read,
with each file's vintage), `terms` (the terms codes), `inferred`, `synthetic` (with `synthetic_reason` when true) and
`basis`. `basis` is `synthetic` when what was read is marked invented, otherwise `inferred` or `published`; `synthetic` is
null when a provider's own check failed, so the result cannot say.

```json
{"market": {"id": "pjm"}, "terms": ["pjm-user-files"], "read": {"day": "2026-01-05", "prices": "…"},
 "inferred": ["shift factors, from the published congestion components and shadow prices"], "basis": "inferred"}
```

| Result | `inferred` |
|---|---|
| `markets.decompose`, `.constraints`, `.nodes`, `.params` | nothing: `basis` is `published` |
| `markets.losses` | ℓ, from the published loss and energy components |
| `markets.sf`; `markets.backcast --rung E1` | shift factors and loss factors, from published prices |
| `markets.backcast --rung E2` | what the market's `HourModel.inferred_inputs` lists; if it lists nothing, that is said too |
| `markets.mitigation` | the whole result: a forward what-if, never a published outcome |

A penalty-priced constraint is flagged per dual (`penalty_priced`): it was priced by the penalty table, not by redispatch.
`backcast/fundamental.py` labels every number `published` or `inferred`, and treats an unlabelled input as inferred.

## Reconstructed networks

`network/` calibrates a sliced OpenStreetMap case to a market's published outputs: shift factors, loss factors, limits and
tie flows. The calibration reports its residuals rather than hiding them. A result built on it is reconstructed, not the
operator's model. Never request the real model (it is CEII), never use it, and never describe how to get it.

## Terms codes

The terms an ISO's data was obtained under travel with every result as terms codes: short, stable strings in
`provenance.terms`, given by the market's package through `MarketData.terms(what, sources)`. `what` names the data an op read (`prices`, `constraints`, `nodes`, `params`, ...; `data`
is all of it) and `sources` the price sources, so a result names only the codes of what it read; `markets list` and
`markets guide --market <id>` name every code of a market.

```python
# a market whose data is the files a person downloads: one code for them
def terms(self, what="data", sources=()):
    return ["pjm-user-files"]
```

- A package that states no code leaves `provenance.terms` empty, and `markets guide --market <id>` says so: never read an
  empty list as permission.
- Each package's guide says under which ISO terms you download its files. Raw rows whose terms allow no redistribution
  never leave the machine.

## Where each module is

| Module | What it holds |
|---|---|
| `plugin.py`, `registry.py` | the `markets` plug-in; the market registry walks the core's loaded plug-ins for `MARKET` |
| `model/` | the immutable, dated data model: markets, areas, links, products, runs, passes, components |
| `params/` | the dated parameter registry: `load`, `validate`, `at`, `diff`; every value cited (`python -m chatlmp_markets.params validate <dir>`) |
| `clearing/` | the sparse LP/MIP on HiGHS: `problem.py`, `curves.py`, `reserves.py`, `constraints.py`, `runs.py`, `fast_start.py`, `passes.py`, `lookahead.py`, `mitigation.py`, `prices.py` |
| `losses/` | exogenous loss tables, computed factors and reference weights |
| `externals/` | external equivalents, proxy buses, loop-flow injections |
| `infer/` | shift-factor and loss-factor inference, projection, the constraint library |
| `backcast/` | the harness, stamps, the result store, the scoreboard, the ladder, masked mode, commitment inference, fundamental mode |
| `timeline/` | time bases, DST, interval kinds and roll-ups |
| `nodes/` | the dated node and aggregate registry, the matcher, curation glue |
| `network/` | the interconnection builds from public sources, and calibration of a sliced OSM case to market outputs |
| `release/` | the network data release: `markets fetch` and `markets build`, packing and unpacking an asset |
| `files.py` | filing the files a person saved by hand, shared by each market's `import` |
| `research/` | the per-element research-record framework |
| `commands/` | the generic `markets.*` ops; `commands/guide.py` prints this page |
| `testing.py` | the shared test kit (below) |

The frozen interfaces are listed in `docs/interfaces.md`; `AGENTS.md` holds the rules for working in the repository.

## Hardening

`uv run pytest -m hardening` runs the suites that hold this package to the core's agent contract under load: real CLI
and MCP processes on one store, the seeded flag fuzz, runners SIGKILLed at named points. They reuse the core's own
`tests/agent_procs.py` and fuzz generator from the workspace's core checkout, through `testing.core_suite`.

Every agent write path has a **test-hook point**: a place a test can pause a process so a SIGKILL lands exactly there.
`CHATLMP_TEST_HOOKS` names a JSON file, `{"dir": <folder>, "pause": {<point>: <n>}, "delay": {<point>: <seconds>}}`; never
set it outside a test.

- Engine points (`chatlmp.agent.testhooks`): `markets.replace.<file name>` (`_atomic.write_atomic`, between the temp file
  and the rename), `markets.backcast.chunk`, `markets.backcast.day-saved`, `markets.store.day-written`,
  `markets.curation.journal-appended`, `markets.curation.replace.<file name>`.

A new agent write path gets a point here, and a kill test.

### The test kit

`chatlmp_markets.testing` is for market packages' own tests; its module docstring is the usage note. Your
suite's data sandbox and leak guard are the core's: load `chatlmp.testing.pytest_plugin` from your top-level `conftest.py`
(the core's docs/testing.md, "Plug-in packages' tests"), and use `kit.sandbox_env` for a subprocess's environment.

```python
from chatlmp_markets import testing as kit
assert not [p for op in kit.ops_under("pjm.") for p in kit.check_op(op)]     # the contract, over your ops
assert not kit.uncovered_reads(get("markets.decompose"), {"market": "pjm"}, "pjm")   # hash_extra names what it read
assert not kit.fuzz_parser(parse_lmp_file, [good_csv_text], allowed=(ValueError,))   # malformed files
for name, rows, want in kit.param_mutations(kit.good_param_rows()): ...      # the parameter loader's edges
procs = kit.core_suite(repo_root, "agent_procs")                             # the core's Box, released, Mcp, audit_store
```
