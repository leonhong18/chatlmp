# CAISO in Chat LMP: the market guide for agents

*The package `chatlmp-caiso`: the California ISO day-ahead and real-time markets, the Western Energy Imbalance Market
(WEIM) and the Extended Day-Ahead Market (EDAM). Every statement below is also in the help of every `caiso.*` op
(`chatlmp caiso footprint --help`) and in `provenance.must_know` of every `caiso.*` result. A generic `markets.*` op's
`--help` carries the shared statements plus CAISO's own that it needs; over MCP a `markets_*` tool shows only the shared ones, so call `caiso_footprint` first.*

## What you can run

```
chatlmp caiso files                                                    # which OASIS files are in your folder, CAISO's terms and credit line
chatlmp caiso import --files ~/Downloads/oasis/                        # copy OASIS files you downloaded into that folder
chatlmp caiso footprint --on 2026-11-01                                # who is in the WEIM and the EDAM on a day
chatlmp caiso ghg --start 2026-10-01 --days 1                          # the GHG component per BAA (a job)
chatlmp caiso ir --start 2026-11-01 --days 1                           # imbalance reserve and reliability capacity (a job)
chatlmp markets decompose --market caiso --day 2026-10-01              # E0: the price identity, per location
chatlmp markets constraints --market caiso --day 2026-10-01            # binding constraints, penalty-priced flags
chatlmp markets backcast --market caiso --rung E0 --days 7             # the scoreboard (a job; rungs E0, E1, E2)
chatlmp markets backcast --market caiso --rung E0 --source rtd_lmp     # a real-time source (hasp_lmp, fmm_lmp, rtd_lmp): reported, gated by no bar
chatlmp markets params --market caiso --at 2026-11-01 --prefix ir.     # every dated parameter, with its citation
chatlmp markets nodes --market caiso                                   # nodes and aggregates on a day, once a registry is built
```

Over MCP the same ops are the tools `caiso_files`, `caiso_import`, `caiso_footprint`, `caiso_ghg`, `caiso_ir`,
`markets_decompose` and so on (`chatlmp mcp --all-tools`, or the `run` tool with the default list). No op here contacts
OASIS or any other host. `caiso files` carries CAISO's terms and the credit line.

## What an agent must be told

`src/chatlmp_caiso/commands/notes.py` is the source of these statements; `tests/test_agent_docs.py` holds this list, the
ops' help and each result's `provenance.must_know` to it.

- A CAISO LMP has four components, all with sign +1: LMP = MCE (energy) + MCC (congestion) + MCL (loss) + MGHG (greenhouse gas). Never compare it with a lossless price without adding the loss component back.
- A system lambda (one system-wide energy price with no loss component, as some markets publish) has no CAISO counterpart: CAISO has no such single number. The nearest thing is the MCE of a named BAA, quoted with that BAA: it sits on the BAA's distributed-load reference and leaves out congestion, loss and GHG, so it is not like-for-like with a system lambda, and a CAISO LMP also carries MCL and MGHG.
- Energy and loss are measured against the Market Area's distributed-load reference (a weight set on losses.reference.energy), not a single bus. `markets losses` reports the loss factor l = -MCL/MCE against it.
- The energy component is per balancing authority area (MEC per BAA), not system-wide: quote an energy price only with its BAA.
- OASIS times are GMT; day-ahead files also carry the Pacific operating date and hour, and the repeated fall-back hour is hour-ending 25 (HE25). Results give interval ends in UTC: hour-ending N Pacific ends N + 7 hours after 00:00 UTC of the operating date in daylight time, N + 8 hours in standard time.
- Offers are disclosed on a lag: public bids appear 90 days after the operating day (T+90), masked, with no location and no awards.
- Masked offers are never attributed to a unit or a location; do not try.
- No op names the marginal or price-setting unit, a unit's owner or its offer, and none links a node or a masked bid resource to a plant: say the data does not show it, and do not infer one from prices, names or timing.
- OASIS data is used under the CAISO Terms of Use (website and API terms, read 2026-11-07). Credit the California ISO in any output that shows OASIS content ("Source: California ISO (OASIS)"). CAISO's terms allow no copying, reproducing or republishing of its material except as authorized; they authorize use that keeps CAISO's notices intact and credits the California ISO. Never redistribute the files or their rows. No benchmarking, monitoring or competitive use of the API.
- The network cases caiso-osm (DC) and caiso-ac-osm (physical branches only; AC does not converge yet) are approximate public reconstructions from OpenStreetMap, with OpenStreetMap's plants and a placeholder load (no EIA-860 generator or EIA-930 load is placed on them), and not CAISO's model. They come from the data release 2026.12.01 (`chatlmp markets fetch caiso`), or a local `chatlmp markets build caiso`, not from this package. The real CAISO Full Network Model is CEII and must never be requested.
- Inferred inputs: a node's BAA (from the Market's locations, else the BAA whose published energy price the node's matches that day, else the BAA id its name starts with, else CISO); shift and loss factors (fitted from published prices, E1); E2's commitment and supply (masked offers, spread by public fleet shares). Results show it: `provenance.inferred` on caiso.* ops, `method` in `markets sf`, `variant` in `markets backcast`, and each rung's `bar` text in `markets list` says whether it gates or is report-only; `markets decompose` and `markets losses` print a node's `area` without saying it was inferred, so read this first.
- WEIM is real time only. EDAM balancing authority areas are CISO, PACE, PACW and, from 2026-10-01, PGE. WEIM-only nodes show $0 in day-ahead files, and `markets decompose` drops them, so its --location filter returns no row for one: such a node has no day-ahead price to quote.
- The day-ahead GHG component was identically zero before the EDAM go-live on 2026-05-01 and can be nonzero after it; Washington's GHG area starts 2027-01-01.
- Imbalance reserves (IRU, IRD) and reliability capacity (RCU, RCD) exist only from 2026-05-01 and are outside the AS cascade (regulation, spinning, non-spinning cascade; IR does not).
- Prices are set by the pricing run's penalty parameters (scaled to the $1,000 soft cap, or $2,000 under the hard-cap regime), not by the scheduling-run penalties.
- OASIS serves a rolling window of past days, not the full history: a day older than that window can no longer be downloaded, so keep the files you download.
- No op here fetches anything, from OASIS or any CAISO API: download OASIS files yourself and add them with `chatlmp caiso import --files PATH`, which copies them into $CHATLMP_CAISO_FILES (else <data>/caiso/files).

## How to read the results

- **Credit the source.** Every `caiso.*` result carries `credit` ("Source: California ISO (OASIS)") at its top level,
  where table output shows it, and again as `provenance.credit` beside `provenance.terms`. Every `markets.*` result on
  CAISO carries `credit` ("Source: California ISO") at its top level too, without "(OASIS)", because `markets params`
  shows only the parameter tables, which restate the tariff and business practice manuals; one that read your OASIS
  files also carries CAISO's terms code in `provenance.terms`. Anything you show from OASIS content (a price, a table,
  a chart) carries "Source: California ISO (OASIS)".
- **Invented data says so.** When the files folder has a `SYNTHETIC` file at its root, every op that read the files has `provenance.synthetic` true and `provenance.basis` `synthetic`, and a `synthetic` field leads its result with the reason from the file's first line: never present or quote those numbers as real. Ops over the parameters stay unmarked, because those are cited documents. So does `caiso footprint` on the BAA rows: it is marked only when it read a pricing-node list from the folder, and says so in `notes`.
- **Finding an hour.** `markets decompose --interval` counts from 0 through the day's `intervals`, or takes a UTC end. Hour-ending 17 Pacific in October is `--interval 16`, the interval ending 00:00 UTC the next day.
- **Refusals tell you what is missing.** `unavailable` (exit 4): no files of that product in your folder; it names the folder and `chatlmp caiso import`. `not_found` (3): no day with files in the window, or a BAA that cannot answer (a WEIM-only BAA has no day-ahead price and no IR); the message says which. `invalid_input` (2): a day before a product or the tables exist (IR and RC before 2026-05-01, the footprint before the WEIM go-live). A window is calendar days: a day inside it with no file, or an unreadable one, is listed in `days_without_data` with the reason; an op never answers for a different day.
- **`caiso ghg` and `caiso ir` are jobs:** `--detach` and `chatlmp jobs results <id>`. Cancelled between days they answer `partial` with the days finished. `caiso footprint` answers at once.
- **`markets.nodes` refuses on CAISO** until a node registry is built on your machine. Hub and LAP weights are not published, so E0's aggregate recompute only runs when weights are given.
- **Bars.** Only E0's identity bar is hard; the rest (per-BAA energy, aggregates, E1, E2) are report-only until measured on real days. So E1 and E2 answer `ok: null` ("not checked", never a pass) unless one of their own checks fails, and their scores are shown, never a verdict.
- **No figure here is a measurement.** E0 is a reading check of published files, not a comparison with a computed price. The package's own tests run on invented files only, and no result from real OASIS days is published with it: run the rungs on your own files to see what they give. Never quote a CAISO figure here as a model reproducing real prices.
- **E2 never clears a missing input as zero.** An hour whose demand forecast, `ENE_SLRS` exports, `AS_REQ` requirement (in `AS_CAISO_EXP` or `AS_CAISO`) or self-schedule MW is missing is not cleared and not scored; the result's reasons name what each hour lacked, and `ok` is false.

## Pricing nodes

`chatlmp markets nodes --market caiso` lists CAISO's nodes and aggregates on a day, from a registry that
`python -m chatlmp_caiso.nodes.run` writes on your machine from your own files. Point `$CHATLMP_CAISO_NODES` at its
`registry/` folder; until then the op says the registry is not built. No registry row, node list or hub membership is in
the package.

- **A target is a station**, the token of its node ids (`ALDER` in the invented `ALDER_1_N001`). `chatlmp_caiso.nodes.names` reads the forms.
- **Masked offer codes and non-public models never feed it.**
- **Auto-accept is the shared rule, unchanged.** When the gate does not open, nothing is placed, and every station goes to the queue with its candidates and what stands against them. A person decides there (`$CHATLMP_MARKETS_CURATION/caiso`).

## Installing

The core (`chatlmp`) alone has no `markets` or `caiso` command. This package needs the core and `chatlmp-markets`; all
three are members of the repository's uv workspace (`markets/*`). From a checkout of the repository:

```
uv sync --package chatlmp-caiso                       # the core, chatlmp-markets and this package
uv run --package chatlmp-caiso chatlmp markets list   # names caiso
```

## Getting data

Nothing fetches OASIS. Download the reports you need yourself from CAISO's OASIS site (https://oasis.caiso.com), in CSV
format, and keep each zip as OASIS names it. Then:

```
chatlmp caiso import --files ~/Downloads/20261103_20261103_DAM_LMP_GRP_N_N_v1_csv.zip    # one file
chatlmp caiso import --files ~/Downloads/oasis/                                          # every file in a folder
chatlmp caiso files                                                                      # what is there now
```

Each file holds one operating day (a download covering several days is refused: download each day on its own). The
day-ahead prices are read from the all-node group download (`DAM_LMP_GRP`); a single-node `PRC_LMP` download is not read
yet.

`import` copies each file into your files folder: `$CHATLMP_CAISO_FILES`, else `caiso/files` under `$CHATLMP_DATA` (or
under the core's data folder when that is unset). Everything the package keeps (files, back-cast results, node
registries) is under `<data>/caiso/`, never in `<data>/markets/caiso/`, the release's folder,
which a fetch of the release or a local build replaces whole. It accepts only OASIS file names the package
recognises, and only files the product's own reader reads as the ops will (a file none of whose rows reads is refused),
and reports each file as `imported`, `unchanged` (the same bytes are already there) or `refused` with the reason. It
never overwrites a different file of the same name that reads (remove the old one first), but a copy that reads replaces
one the readers cannot read, and says so. It writes each file atomically
and never contacts the network. The ops read any tree under the folder by the files' own OASIS names; of two versions of
one report for the same days, the newest generation stamp in the name wins.

CAISO's terms apply to the files you download: credit the California ISO wherever their content is shown, and do not
copy, reproduce or republish them except as CAISO's terms allow. The files stay on your machine; never commit them.

## Testing

`uv run --package chatlmp-caiso pytest markets/caiso/tests` runs the package's suite (see `AGENTS.md`), including the `hardening` suites over these ops: the core's own flag fuzz and process helpers with CAISO's ops registered, stress, crash and resume at named points (`caiso.prices`, `caiso.e2.hours`, `caiso.ghg.day`, `caiso.ir.day`, `jobs.result-written`), MCP under load, adapter fuzz, and a cross-process same-request test for `markets.backcast`. `-m "not hardening"` leaves them out of a quick loop. Every fixture is invented (`tests/fixtures/make_oasis.py` writes them). The `real_files` tests read your own OASIS downloads from `$CHATLMP_CAISO_REAL_FILES` and skip, with that reason, when it is unset.
