# IESO (Ontario) market guide

For an agent or a person using Chat LMP on IESO through the command line, MCP or the Markets view. Nothing here needs
the source tree: read this with `python -m chatlmp_ieso.guide`, or `chatlmp markets guide --market ieso` for each generic
op's statements. The `--help` of an `ieso.*` op repeats the parts of this page that op touches; a `markets.*` op's help
shows the first of them and points at that guide, and its result's `market_notes` lists them all.

Setup: install the tool with this package (next section), download the IESO public reports you need yourself and copy
them in with `chatlmp ieso import --files PATH`. Every op below only reads those local files; none of them contacts a host.
Without files they refuse (exit 4) and say what is missing and how to get it.

## Installing and pointing at data

The core (`chatlmp`) alone has no `markets` or `ieso` command. IESO needs three packages together: the core, the shared
market method `chatlmp-markets` and this package, `chatlmp-ieso`. All three are members of the Chat LMP repository's uv
workspace, so from a checkout of it one command installs them together:

```sh
uv sync --package chatlmp-ieso
uv run --package chatlmp-ieso chatlmp markets list    # names ieso
```

**Your own IESO files.** No IESO file ships with this package and nothing here downloads one. IESO's public reports are
plain files at https://reports-public.ieso.ca/public/ (no key, no login): open a report's folder there, save the files
you want, and import them:

```sh
chatlmp ieso import --files ~/Downloads/PUB_DAHourlyEnergyLMP_20261106.csv --files ~/Downloads/ieso-folder
```

`ieso import` accepts only report names this package knows (for example `PUB_DAHourlyEnergyLMP_<day>.csv`,
`PUB_GenOutputCapability_<day>.xml`, `PUB_Demand_<year>.csv`, `PUB_DemandZonal_<year>.csv`), checks each file against its
report's format, and copies it into the files folder; per file it says `imported`, `unchanged` (the same bytes are
already there) or `refused` with the reason. IESO rewrites a few files in place (such as the yearly demand files), so a
later download of a name already there takes the name and is the one read; the earlier file is never lost: it is kept
beside it as `<stem>__<sha12>.<ext>`, and the row says so. There is no `chatlmp markets import` command yet:
`chatlmp ieso import --files` is the one that works (the shared layer can call the same `IesoData.import_files` once
it offers one).

Where IESO reads and keeps its data, each named by its own variable:

| Variable | What it names |
|---|---|
| `CHATLMP_IESO_FILES` | the folder every IESO data op reads and `ieso import` fills (default: `$CHATLMP_DATA/ieso/files`), searched recursively by IESO's file names |
| `CHATLMP_IESO_FUNDAMENTAL` | rung E2's assumptions (the files listed under "The back-cast ladder") |
| `CHATLMP_IESO_NODES` | the node registry, built from market files, never shipped (default: `$CHATLMP_DATA/ieso/nodes/registry`) |

Everything IESO keeps by default sits under `$CHATLMP_DATA/ieso/` (files, E2's modelled hours in `backcast/`, the node
registry in `nodes/`), never under `$CHATLMP_DATA/markets/ieso/`, which `chatlmp markets fetch ieso` replaces whole.

`chatlmp doctor` lists `ieso_archive`: the files folder it reads now, and what is missing (no folder yet, or no IESO
price file in it), so a wrong path shows there before any op refuses.

## What you must be told first

These are the rules every market package states, then the ones specific to IESO. They are worded the same way in the
help of the `ieso.*` ops and in `market_notes` on the `markets.*` ops they touch; the `markets.*` help carries the shared
wording of the first group as well.

**Every market:**

- An IESO LMP is the reference price plus a loss component plus a congestion component, all added (loss = marginal loss factor x reference); an intertie LMP also adds the external congestion and NISL prices (ICP = external congestion + NISL).
- The reference is one bus for all of Ontario, Richview Transformer Station (Market Rules); the price files mark its row with a label ending in .REFERENCE:LMP.
- Hours are EST hour-ending 1 to 24 all year, with no daylight-saving gap or repeat.
- Offer-disclosure lag: none to wait for, because IESO never publishes offers or bids at any lag.
- No masked offer is ever attributed to a unit or a location; IESO publishes none to attribute.
- IESO's public reports (https://reports-public.ieso.ca/public/) need no key and no login: download them yourself and copy them in with chatlmp ieso import --files PATH; this package never downloads, and every reproduction carries IESO's copyright notice.
- The network is reconstructed from OpenStreetMap plus published limits and inferred factors; the real model is CEII and must never be requested.
- Inferred inputs (fitted shift factors, fitted zonal weights, a fundamental reference price) are never presented as published: provenance.inferred lists them on every markets op, and provenance.inputs of an ieso op lists its published and caller-assumed inputs and has nothing inferred.

**IESO:**

- Every IESO price and money figure is in Canadian dollars (CAD, written C$) and nothing is converted: never read one as US dollars or compare it with a US market's figure without converting it.
- Day-ahead demand is the IESO forecast (average in Pass 1 and Pass 3, peak in Pass 2), not bid-in load.
- Offers are never public, so replaying the day-ahead market is impossible and refused with that reason: rung E2 is a fundamental reference-price model and never a re-clear, and E3 and E4 stay impossible.
- Rung E2 models the reference price from heat rate x public fuel prices, realised nuclear, hydro and wind output and imports modelled from neighbours' prices, against day-ahead Total Energy less virtual supply (exports are inside it); every model input is labelled inferred, the price is inferred whatever went in, and its C$5 to C$15 median target is report-only until measured.
- E2's output and gas capacity are realised real-time values (GenOutputCapability, created during the delivery day) scored against the day-ahead reference price set the day before, so part of its error is the day's own deviation; an hour with a blank or missing value is not modelled and is named in reasons.
- A price file holding only the reference row is refused, but one cut at a later location boundary reads as complete: IESO publishes no location list, so compare a day's location count with another day's file or the node registry before trusting a pass.
- E0's one-reference-price check holds by construction for IESO, because the reference price is copied from the reference row; the identity against that row is what tests that LMP minus loss minus congestion is one value per hour.
- Constraint shadow prices are published at least 5 days after the trading day; until then a constraints or E1 request for that day is refused or reports the day without data.
- The IESO site keeps each report online only for a limited time (IESO's Data Directory lists the periods); anything older is gone, so download what you need while it is there.
- Loss components are a large share of an IESO price: never compare an IESO price with a lossless price, such as another market's system energy price, without removing the loss component.
- markets losses reports the shared sensitivity ell = -loss / reference, so an IESO marginal loss factor (loss / reference) is -ell.
- A fitted loss factor is one constant per location, and an IESO loss component moves with the flow pattern, so E1's held-out loss residual is report-only and large: read it in the loss block of markets sf and as loss_heldout in the scores of markets backcast.
- Prices are clipped to [-C$100, C$2,000] per MWh, and when the reference price is clipped the loss and congestion components are re-split.
- The Global Adjustment is outside the market and outside every LMP: all-in cost is OEMP plus Global Adjustment plus other charges, with the Global Adjustment labelled out of market.
- Interties are radial zones, not network, and Ontario has no market-to-market process with its neighbours.
- Attribution is required on anything reproduced from IESO data, verbatim: Copyright © 2004-2026 Independent Electricity System Operator, all rights reserved. This information is subject to the Terms of Use set out in the IESO’s website (www.ieso.ca)
- The parameter tables restate and quote IESO documents; that IESO content is not under the package's Apache-2.0 licence and is not sublicensable: IESO grants a limited, non-exclusive, non-sublicensable, non-transferrable licence to use and reproduce the Content, with its notice.
- Read this market's own guide, in plain text, with python -m chatlmp_ieso.guide; the text field of markets guide is the shared method, and this market's facts are under market and market_notes.

**What you cannot get from this data, and how to ask:**

- IESO's public data cannot tell you which unit or fuel set a price or what anyone offered (offers are never public), the real network (CEII, reconstructed here), bid-in day-ahead demand (the demand is IESO's forecast), shadow prices of the last 5 days, or prices older than the site keeps online.
- The date flags differ by op: markets decompose, constraints, losses and sf take day; markets params takes at; markets backcast, ieso interties and ieso oemp take start and days.
- The interval flag of markets decompose takes an hour's index in the day (on a day-ahead source, hour-ending minus 1) or its UTC interval end; the result names the UTC end, so check it is the hour you meant.
- markets constraints sums each constraint over the whole day and has no per-hour view, so it cannot show that a constraint bound in a named hour.
- Parameter keys group by prefix, among them caps. (price limits), data_terms. (what IESO publishes and when), penalties., interchange., reserves. and settlement.; markets params filters by prefix.

On the real-time source a day has 288 five-minute intervals, so interval k of hour-ending h has index (h - 1) x 12 + k - 1.

Two things that catch people out:

- The prices that settle are Pass 3's. Pass 1 intertie prices are published but do not settle.
- A loss component is large. The marginal loss factor is the loss component divided by the reference price; read the
  range on your own files with `markets losses --market ieso`.

## The ops

Run them as `chatlmp <op words>` from anywhere. Over MCP, `chatlmp mcp --all-tools` lists them with underscores (`ieso_interties`); the default server reaches them through its `run` tool (`command: ieso.interties`).

| Op | Answers | Example |
|---|---|---|
| `markets decompose --market ieso` | the component identity, the reference price per hour, every location's components | `chatlmp markets decompose --market ieso --limit 20` |
| `markets constraints --market ieso` | binding constraints and shadow prices, flagged where a penalty price set them | `chatlmp markets constraints --market ieso --day 2026-11-01` |
| `markets losses --market ieso` | loss factors per location | `chatlmp markets losses --market ieso --limit 50` |
| `markets sf --market ieso` | shift factors fitted from the published congestion and shadow prices | `chatlmp markets sf --market ieso` |
| `markets backcast --market ieso --rung E0` | the scoreboard of one rung, a job; E2 is the fundamental model (below) | `chatlmp markets backcast --market ieso --rung E1 --days 7` |
| `markets params --market ieso` | the dated parameters in force on a day, each with its citation | `chatlmp markets params --market ieso --prefix caps.` |
| `ieso import` | copies reports you downloaded into the files folder: imported, unchanged or refused, per file | `chatlmp ieso import --files ~/Downloads/ieso-folder` |
| `ieso interties` | intertie zones: LMP, reference, loss, congestion, external congestion, NISL, ICP, limits | `chatlmp ieso interties --hour 18` |
| `ieso oemp` | DA Ontario Zonal Price, OEMP and the all-in cost, Global Adjustment shown apart | `chatlmp ieso oemp --lfda 1.25 --other 18.4` |

`markets nodes --market ieso` reads the node registry that `python -m chatlmp_ieso.nodes.run` writes (by default to
`$CHATLMP_DATA/ieso/nodes`; `$CHATLMP_IESO_NODES` names another registry folder); the registry is built from market
files, so it is never shipped, and without one the op refuses and says so. A pricing location's station is read from its name, because IESO publishes no table
from location to station. Coordinates exist only for stations that were placed: automatically under the shared
auto-accept rule (blind holdout precision at least 99%, p at least 0.97) or by a person's recorded curation decision.
An agent's labels give no coordinate.
`markets decompose` reads the day-ahead energy file by default; `--source rt_lmp` and `--source da_intertie_lmp` read the others, and `ieso interties` breaks the
intertie prices down further.
To pool E1 over a window of days, use the module `chatlmp_ieso.backcast.run`: `run("E1", IesoData(), source="rt_lmp")`.

### `ieso interties`

For each location-hour it reports `lmp`, `reference`, `loss`, `congestion`, `ext_congestion`, `nisl`, `icp`,
`internal_lmp` (the LMP without the intertie congestion price) and `identity_residual`. `zones` summarises each zone and
gives its scheduling limits (`<zone>N` and `<zone>X`, as the file names them); a published 9999 is read as no limit, which
is inferred from the files read. A limit shared by several zones (named `<ZONE1>+<ZONE2>N` or `...X` in the file) is in
`other_limits`. The intertie zones come from your own day-ahead intertie file: the package ships no list of them.

### `ieso oemp`

`hours` carries the DA Ontario Zonal Price for each hour, its loss and congestion, and OEMP where an LFDA is known. IESO's
LFDA reports have no parser in this package, so OEMP is computed only from `--lfda`, an assumption
shown in `provenance.inputs.assumed`. `global_adjustment` lists every published rate of the month and which one the
all-in cost used; the all-in cost lists `global_adjustment` under `out_of_market`. The report publishes Class B rates, so
the all-in cost is a Class B cost.

## Refusals you should expect

| You ask | You get | Why |
|---|---|---|
| `ieso interties` or `ieso oemp`, no files | exit 4 `unavailable`, naming the report and where to download it | no IESO file ships: download the report yourself and `chatlmp ieso import` it |
| a `markets.*` op, no files | exit 4 `unavailable`, "no published prices" and the `MarketData` member | the same cause |
| `markets backcast --market ieso --rung E2`, nothing in `$CHATLMP_IESO_FUNDAMENTAL` | exit 4 `unavailable`, naming the folder | offers and bids are never public, so E2 is a model of the reference price and needs its assumptions |
| `markets backcast --market ieso --rung E3` | exit 4 `unavailable`, "rung E3 ... is not built for any market" | the shared op builds no E3 model for any market and refuses before it asks IESO; its fix points at `--rung E2`, the market's own hour model, and at `markets guide --market ieso` for what E2 is here (a model of the reference price, never a re-clear). For IESO, E3 is impossible anyway: offers and bids are never public, so there is nothing to re-clear |
| `markets constraints --market ieso` on a recent day | exit 4 `unavailable`, with IESO's reason in `details.reason` | shadow prices are posted at least 5 calendar days after the trading day |
| `markets constraints --market ieso --source da_intertie_lmp` | exit 4 `unavailable`, with the reason | IESO's constraint reports cover the internal network; `chatlmp ieso interties` decomposes intertie prices |
| a `markets.*` op on a day before 2025-05-01, or on a day-ahead source for 2025-05-01 or 2025-05-02 | exit 3 or 4, with the reason in `details.reason` | the renewed market started on 2025-05-01 and its day-ahead market did not run on those two days |
| a window with no file | exit 3 `not_found`, with the range | the site keeps each report online only for a limited time |
| part of a `--start` window has no file | those days in `days_without_data`, the rest answered | a gap is never filled from a later day |

A malformed price file refuses that day (`days_without_data`, or `unavailable` when no day of the window can be read),
and never reads as data. A malformed limits, Global Adjustment or reference file only costs a note. What is readable but
incomplete is answered and listed in `issues`: a real-time day with hours or versions still missing.

## Reading a result

Every `markets.*` op takes `--source`: `da_lmp` (the default), `rt_lmp` or `da_intertie_lmp`, and `markets list --market ieso`
names them. For example, `chatlmp markets decompose --market ieso --source rt_lmp --limit 50` reads the real-time file, and
`chatlmp markets backcast --market ieso --rung E1 --source rt_lmp` scores real time against real-time constraints.

Every result has a `provenance` block: the tool version, the run hash, what it read and the terms codes of its sources
(IESO's code for anything read from your files, none for a result over the parameter tables alone; the terms themselves
are under "What you must be told first" and in `markets params --market ieso --prefix data_terms.`).
The `ieso.*` ops add `provenance.inputs`, listing published, inferred and assumed inputs, and repeat `attribution`, the
notice IESO requires on anything reproduced. Times are UTC interval ends in the results and EST hour-ending in `hour_ending`.

## The back-cast ladder

E0 is exact decomposition of published prices. E1 reproduces congestion and loss from fitted factors on held-out hours.
E3 and E4 cannot be done. The bars are in `chatlmp_ieso.backcast.ladder`. Offers are never public and no masked offer is
attributed, so E2 is not a re-clear: it is a model of the reference price, always inferred, scored against the published
one by hour class:

    chatlmp markets backcast --market ieso --rung E2 --days 7

The supply stack is heat rate x public fuel price for the gas fleet, the realised nuclear, hydro, wind, solar and
biofuel output, and an import offer around each neighbour's price. What it must supply is the day-ahead totals' `Total
Energy` less the day-ahead virtual supply scheduled (`DAVirtualTransactions`): IESO defines Total Energy as internal
generation plus virtual supply plus imports (Day-Ahead Totals Report Help File, March 2024, p.2), so exports are already
inside it and are not modelled again. The output and the gas capacity come from `GenOutputCapability`, the realised
real-time values, while the price scored is the day-ahead one. Nothing here fetches a fuel or neighbour price or decides
which series to use. Put what IESO does not publish in the folder `$CHATLMP_IESO_FUNDAMENTAL`:

| File | Columns |
|---|---|
| `stack.csv` | `tranche,fuel,share,heat_rate,vom,source` (for example `CC1,GAS,0.5,7.0,3.0,my estimate`; `share` of the hour's published available capacity of that fuel; `heat_rate` in MMBtu/MWh, 3.412 to 50, so a Btu/kWh figure is refused, naming the unit) |
| `fuel_prices.csv` | `day,fuel,price,basis,source` (C$/MMBtu; `basis` `published` names its `source`, empty is `inferred`) |
| `ties.csv` | `zone,neighbour,hurdle,slope,import_limit,export_limit,source` (`zone` must be a zone of the day's DAIntertieSchedLimits2, or the day is not scored; `import_limit` is used only in an hour IESO publishes no limit for; `export_limit` is read and not used) |
| `neighbour_prices.csv` | `day,hour,neighbour,price,basis,source` (hour-ending EST; C$/MWh) |
| `output_prices.csv` (optional) | `kind,price,source` (`HYDRO,18.0,assumed` offers hydro at that price instead of taking it as a fixed block) |

Every price in these files is in Canadian dollars. Nothing converts them, so a fuel or neighbour price quoted in US dollars
must be converted before it goes in.

A day that is missing a price, totals, generator or limits file, or an input of this folder, is listed under
`days_without_data` and never scores. Within a day, an hour in which a listed generator has a blank or missing output
(or capacity, for gas), a fuel the stack places has no generator, or the virtual-supply total is missing (no
`DAVirtualTransactions` file makes every hour of the day such an hour) is never read as 0 MW: it is not modelled, it is
left out of the scores, and `reasons` names what it lacked. `DAVirtualTransactions` stays on the site only for a
limited time, so download it with the prices. `provenance.inferred` names every inferred input, and `provenance.basis` is always
`inferred`. E2 carries no bar until it is measured on real days, so its `ok` is `null` ("not checked"), never a pass:
read `scores` (the `median` of `lambda:ONT`, with its `mae` and `bias`), and the note on how many hours the model priced
at the cap, since those errors measure a shortage of modelled supply, not the price.

## The Markets view

IESO adds sections to the Markets panels (no view or key of its own): price components, intertie zones, the load price,
and the files folder with IESO's terms under Prices, penalty-priced constraints under Constraints, requirements by location set (Ontario, or the ORREG regions) under Reserves, and the rung table under
Scoreboard. Refusals show their reason, the same text the CLI
gives, and every card ends with IESO's notice. The sections are typechecked and rendered without a browser in the
tests; they have not been checked in a browser.
