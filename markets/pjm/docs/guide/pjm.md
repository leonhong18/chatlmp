# PJM on Chat LMP: the agent's guide

`chatlmp-pjm` adds PJM to Chat LMP as the plug-in `pjm`, which requires the plug-in `markets`. Generic market questions
go through `chatlmp markets <op> --market pjm`; the ops only PJM needs are `chatlmp pjm contingency-graph`,
`chatlmp pjm reserves` and `chatlmp pjm import` (which files the PJM files you saved). Everything below is what an agent
must have read before quoting a PJM number.

## Installing

The core (`chatlmp`) alone has no `markets` or `pjm` command: plug-in packages add their own. A working tool is three packages: the core, `chatlmp-markets` and this one, `chatlmp-pjm`, each a member of the Chat LMP repository's workspace (`markets/common` and `markets/pjm`). In a checkout of the repository:

```sh
uv sync --all-packages                     # the core with every workspace package, this one included
uv run chatlmp markets list --market pjm   # PJM's row
```

`chatlmp doctor` lists PJM's files folder as the input `pjm_archive`, with what is missing and how to fill it.

To try it without touching your own data folder, point every path at a scratch folder first:

```sh
export CHATLMP_SETTINGS= CHATLMP_DATA=$PWD/sandbox/data CHATLMP_AGENT_DATA=$PWD/sandbox/agent
export CHATLMP_PLUGINS=chatlmp_markets.plugin,chatlmp_pjm.plugin
```

## Read this first

The rules every market shares (masked offers are never attributed, the reconstructed network and CEII, what `provenance.inferred` means) are in `chatlmp markets guide` and in the help of every `markets.*` op; `chatlmp markets guide --market pjm` prints PJM's components, reference, time base and offer lag from its records. They all apply here. On top of them, PJM's own:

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

To explain a high price, read its components: a high energy component is system-wide, only `chatlmp pjm reserves` shows a reserve shortage, and `markets constraints` gives day totals, not hours. Nothing names the unit that set a price: offers are masked and never attributed.

The market-to-market penalty value is an open conflict in PJM's documents ($1,000 in the tariff, $2,000 in Manual 11); treat a real-time market-to-market penalty flag as a report, not a settled number.

## Where the files live, and how to fill them

Nothing in this package downloads anything. You download the files yourself, from PJM's public pages and under PJM's terms, and file them:

- Data Miner 2 exports (prices, binding constraints, reserve results, masked offers, load and forecasts): the Data Miner 2 website needs no login and saves a feed as `<feed>.csv`, for example `da_hrl_lmps.csv`. Renaming it `<feed>_<YYYYMMDD>.csv` with the first operating day it covers files it under that day.
- The pjm.com model files from the LMP Model Information page: `lmp-bus-model.xlsx`, `lmp-hub-definitions.xlsx`, `lmp-aggregate-definitions.xlsx`, `lmp-interface-definitions.xlsx` and `pjm-contingency-list.xml`.

Then:

```sh
chatlmp pjm import --files ~/Downloads/pjm                    # a folder: every file in it
chatlmp pjm import --files da_hrl_lmps_20260804.csv --files lmp-hub-definitions.xlsx
```

`pjm.import` copies each file it recognises into the PJM files folder, `$CHATLMP_PJM_ARCHIVE` when set, else `<CHATLMP_DATA>/pjm/files` (kept apart from the network release in `<CHATLMP_DATA>/markets/pjm`), as `<product>/<YYYY-MM-DD>/<name>`, and answers one row per file: `filed`, `kept` (the same bytes were filed already), `versioned` (new bytes under a name already filed: kept beside it as `<stem>__<sha12>.<ext>`, and the newest filing is the one read) or `skipped` with the reason (a name it does not know: nothing is copied). A file whose name gives no day (the model files, an export not renamed) is filed under today's date in EPT (America/New_York). Your own files are only read, never modified, moved or deleted.

A plain folder of exports (`<feed>.csv`, `<feed>_<YYYYMMDD>.csv`, and the model files under their own names) works too: point `$CHATLMP_PJM_ARCHIVE` at it. With no folder, every data op refuses with `unavailable` (exit 4) and says how to fill it; parameter ops (`chatlmp markets params --market pjm`) still answer. Results go to `$CHATLMP_PJM_RESULTS` (default `<CHATLMP_DATA>/pjm/backcast`).

Never register for a Data Miner key, never use the one embedded in the website, and never republish PJM's data or anything derived from it.

## Network cases

`pjm-osm` (the DC slice: PJM in full, the rest of the Eastern Interconnection as equivalents) and `pjm-ac-osm` (PJM's physical branches only; an AC power flow does not converge on it yet) come from the Chat LMP network data release, published as release 2026.12.01: `chatlmp markets fetch pjm` downloads the pinned asset, checks its SHA-256 and unpacks both cases into `<CHATLMP_DATA>/markets/pjm/`, each with the packed verification's label in its notice. A local `chatlmp markets build pjm` is the alternative, but it needs an OpenStreetMap power GeoPackage with columns this repository cannot yet make from public OpenStreetMap data.

They are approximate public reconstructions (OpenStreetMap ODbL; typical parameters by voltage class), not PJM's model. Their plants are OpenStreetMap's and their load is a placeholder share of plant capacity, so a solve shows heavy overloads that say nothing about PJM's own flows; EIA and Census data only assign substations to areas and check the ties. Each carries its notice and terms. Their committed measurement, with its label, what the label means and each check's figures, is `markets/pjm/verification.json` in the Chat LMP repository, and the repository's page `docs/markets/pjm.md` explains it; `chatlmp markets verify --market pjm` measures a case on your machine. A label always carries what it means: matched means the case is consistent with the public data it was built from, not that its topology, impedances, ratings, flows or prices match PJM's. Once a case is there, use it as any case: `chatlmp dc --case pjm-osm`.

## Parameter tables

PJM's market rules are dated, cited tables in the package (`params/*.csv`, each key explained in `params/KEYS.md`): every row cites a public tariff page, manual section or PJM notice, and none holds a value read from a PJM data file. Check them with `python -m chatlmp_markets.params validate <the package's params folder>`, and read them with `chatlmp markets params --market pjm --at <day>`.

## Generic ops, as you would call them

```sh
chatlmp markets list --market pjm                                    # what data the package gives
chatlmp markets decompose --market pjm --day 2026-08-04 --limit 20   # E0: components, one energy price, hubs recomputed
chatlmp markets constraints --market pjm --day 2026-08-04            # shadow prices, flagged where a penalty set them
chatlmp markets losses --market pjm --day 2026-08-04                 # loss factors l (= -loss/energy) per location
chatlmp markets sf --market pjm --day 2026-08-04                     # E1: shift factors at the point, identifiability
chatlmp markets backcast --market pjm --rung E0 --days 7             # E0, E1 or E2 (a job; `--detach`, then `jobs wait`)
chatlmp markets decompose --market pjm --source rt_fivemin_hrl_lmps  # real time; `--source` also on constraints, losses, sf, backcast
chatlmp markets params --market pjm --at 2026-08-04 --prefix reserve.
```

`da_hrl_lmps` is the default source; `markets list` names the three. Each source is read with its own binding constraints: `rt_marginal_value` is five-minute, so `markets sf --source rt_hrl_lmps` (hourly prices) refuses with that reason and `markets decompose` on it notes it in `issues`. Every result carries `market_notes` (what PJM adds about that op) and `issues` (what the adapter found odd in the files that gave that day's rows). `chatlmp markets nodes --market pjm` reads the registry `$CHATLMP_PJM_NODES` names, which you build on your own machine from the model files you saved (`python -m chatlmp_pjm.nodes.build --inputs <INPUTS.yaml> --out <folder>`), and refuses with the reason when there is none. Its coordinates are empty: a station's match to a public OSM site is a separate table of yours, never a PJM coordinate. A killed `markets.backcast` resumes with `jobs resume <job>`.

## PJM's own ops

```sh
chatlmp pjm contingency-graph --limit 20                     # the graph the contingency list implies
chatlmp pjm contingency-graph --station ALDERTON             # a station's neighbours and the contingencies naming it
chatlmp pjm contingency-graph --q L500 --kv 500 --on 2026-09-16   # search; only 500 kV edges; the list as of a day
chatlmp pjm reserves                                         # the last day's day-ahead reserve clearing
chatlmp pjm reserves --day 2026-08-04 --days 7 --locale PJM_RTO
chatlmp pjm reserves --day 2026-08-04 --run rt --detach      # real-time results, as a job
chatlmp jobs results <job>
chatlmp pjm import --files <folder>                          # file the PJM files you saved
```

`pjm.reserves` gives its prices in `currency` (USD for PJM, never converted) and answers per requirement set (the RTO, `PJM_RTO`, and the active sub-zone, for example `MAD`) and per product: clearing price, the requirement, cleared MW, `shortage_intervals` (published cleared MW below the published requirement) and two price-only counts, at or above the $850 step and between the steps. A product's price sums every requirement it counts toward, so a price can reach a step with no requirement short: read `shortage_intervals`, not the price counts, for shortage. It also gives the most severe contingency implied by the synchronized requirement, marked inferred because PJM does not publish it (an alert-extended requirement overstates it), and the cascade check (synchronized >= primary >= secondary), where a violation in a published file is a finding, not a bad file.

`pjm.contingency-graph` reads `pjm-contingency-list.xml` and gives edges only where one active contingency has one line, no transformer and exactly two stations, both with equipment at the line's kV; `graph.left_out` counts every other contingency by reason. It has no impedances, ratings or coordinates. Station names are PJM's EMS names from its public contingency list, not map locations. pjm.com files confer no licence: use them, and anything built from them, for your own work and do not republish them. This result goes wherever your agent sends it, an MCP client's model included, which may run off this machine.

The two readers refuse with the reason and the fill path when the files folder or the file is missing, carry `provenance.inferred`, and return `partial: true` when cancelled. `--limit` applies to `pjm.contingency-graph` only: `pjm.reserves` is a job whose stored result is the whole answer.

## Masked offers and what is inferred

`energy_market_offers` carries masked codes: no location, no awards, no unit, published four months after the delivery. Rung E2 keeps them opaque. Commitment is inferred from the published aggregates (variant `inferred`; `all_on` is the control). The plate leaves out price-sensitive and virtual demand, net interchange (not published day-ahead), offline-served reserve and all reserve prices, so those are in the error; the result does not list them.

PJM's back-cast bars are all report-only until measured on recorded days: E2's `ok` is null (not checked), never a pass, whatever its error, so read `lambda:PJM`'s scores, not `ok`; E0 and E1 fail a day on their own checks. E2 scores only the system energy price: generation and cleared reserve echo its inputs.

No PJM rung had run on a real day when this package was written: no real price, constraint or reserve file had been read. E0 checks that a file's published price parts add up and were read right; it compares no model price with a real one. Only E2 re-clears the market.

An E2 hour is not cleared, and `reasons` says so, when an input is missing: no RTO demand row (the file's regions and zones are never summed), no `da_marginal_value` for the day (its hour class would read "uncongested"), or an offer with no economic minimum. Hours are the operating day's hours (23, 24 or 25): a price hour missing from the file leaves only that hour unpriced.

## The UI

Markets view (key `6`), market PJM. The generic panels carry PJM's sections: the component map (Prices), penalty-priced constraints and the contingency list (Constraints), reserves by requirement set (Reserves) and the scoreboard by rung (Scoreboard). See `frontend-ext/README.md`. These sections have not yet been opened in a browser, and no browser smoke test covers them: treat what they show with care until one does.
