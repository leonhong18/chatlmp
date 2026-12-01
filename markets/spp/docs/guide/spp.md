# SPP: the market guide

The Southwest Power Pool Integrated Marketplace, for agents and people driving Chat LMP with the `chatlmp-spp` package
(plug-in `spp`). Read this, then `chatlmp spp areas`; both state the rules below, and `spp areas` also returns them as
`must_know`. Every command prints one JSON document.

```sh
chatlmp spp areas                                          # the two balancing areas and their energy prices
chatlmp spp dc-ties --catalogue                            # the West DC Ties, no files needed
chatlmp spp dc-ties --day 2026-11-07 --process rt          # flows, direction, shadow prices (real time)
chatlmp spp curves --day 2026-11-07 --interval 0           # the scarcity curves for one hour
chatlmp markets decompose --market spp                     # E0: LMP = MEC + MLC + MCC at every location
chatlmp markets constraints --market spp                   # binding constraints, flagged where a penalty set the price
chatlmp markets losses --market spp                        # loss factors per location (the loss factor is -MLC/MEC)
chatlmp markets sf --market spp                            # E1: shift factors from published prices
chatlmp markets backcast --market spp --rung E0 --days 7   # the scoreboard, a job (E0, E1, E2; E3 is not built yet)
chatlmp markets params --market spp --at 2026-11-07        # every dated parameter in force, with its citation
chatlmp markets params --market spp --prefix data.terms.   # SPP's terms for its files, each row cited
chatlmp spp import --files ~/Downloads/spp  # copy SPP files you downloaded into your files folder
```

## Installing

The core (`chatlmp`) alone has no `markets` or `spp` command. This package is a member of the Chat LMP repository's uv
workspace (`markets/spp`, beside the shared `markets/common`, `chatlmp-markets`), so from a checkout:

```sh
uv sync --package chatlmp-spp        # the core, chatlmp-markets and this package
uv run --package chatlmp-spp chatlmp markets list --market spp    # names spp
```

As a tool, install the core with this package added: `uv tool install --from <repository> chatlmp --with
"chatlmp-spp @ <repository>#subdirectory=markets/spp"`; the core's URL must be the same one the workspace uses, or uv stops
with "conflicting URLs for package chatlmp". `chatlmp markets guide`, section "Installing and pointing at data", has the
rule for several packages in one tool. Then copy in the SPP files you downloaded (Data, below).

## What you must know before you read or quote an SPP number

**Price components and signs.** LMP = MEC + MLC + MCC, each added as published, none flipped. Marginal losses are in the
price, unlike ERCOT, so an uncongested SPP system still has nodal spread. Read the published MLC and MCC; never compute them
as LMP minus MEC. ERCOT's energy component is a system lambda with no loss component, so an SPP MEC and an ERCOT lambda are
not the same quantity.

**The reference.** A distributed-load reference per balancing area (a weight set), not one bus. The weights are not
published, so they are inferred.

**Two balancing areas, two MECs.** East (BA code SWPP, shown as `SPP` in files) and West (`SWPW`) since 2026-04-01, each with
its own energy price, the MEC. Never quote "the SPP price" without the area. Before 2026-04-01 there was one area.

**Time base.** Use the GMT columns (`GMTIntervalEnd`, `GMTHourEnd`); the CPT columns are for display only. Every interval end
an op returns is UTC.

**Offer-disclosure lag.** Masked offers post 90 days after the operating day. This is a rule, not a date.

**Masked offers.** Offers are masked, unlocated and 90 days late. They carry no limits, start-up costs, commitment,
location, identity or area. Masked offers are **never** attributed to a unit, company or location: do not infer
which unit sits behind a code, and do not imply it.

**Shadow prices.** Real-time shadow prices are often the $1,500/MW VRL, a relaxation price set when a constraint is
breached, not a redispatch cost (in 2025, 54.2 percent of RT intervals had a breached constraint: SPP MMU, 2025 State of
the Market; that is SPP's Market Monitoring Unit's 2025 Annual State of the Market Report, Ch. 5). The VRL has been a flat
$1,500/MW since 2023-06-01 and was graduated before. SPP posts a binding constraint's shadow price as a negative number; a
market-area or phase-shifter row (type MA or MCE) can post either sign. E1 (`markets sf`, `markets backcast --rung E1`)
uses `shadow_sign=-1`, which every flowgate row needs; never flip it. The MA and MCE rows are marked `either_sign`: they
stay in the fit with no sign test, and a note says so, while a flowgate row of the wrong sign still fails. `markets.constraints` reads day-ahead constraints by default and
real-time ones with `--source rtbm_lmp_by_location`, flags each VRL-priced row, and counts market-to-market rows in `m2m_rows`.
A market-to-market row is priced at MISO's shadow price, an external price and not a penalty, so those rows are not in
`penalty_priced_rows`, and there is no market-to-market cap to count. `binding_rows` counts rows (one per constraint and
interval) while `total` counts constraints. It reports each constraint for the day, not per interval, so it cannot say which
hour a penalty-priced row fell in. `backcast.run.constraint_library` keeps the marks per constraint for several days.

**Market-to-market flowgates** price at MISO's shadow price, an external price, not SPP's redispatch cost.

**Terms.** A `spp.*` or `markets.*` result names the terms code of each SPP portal product it read in
`provenance.terms` (`spp-portal.<portal page>:user_supplied.noncommercial.permission@<day the terms were read>`); a
result read from the parameter tables alone names none, since they cite SPP's documents. Cite SPP: every `spp.*` and
`markets.*` result on SPP carries the citation at its top level (`credit`, which table output shows), and a result read
from your SPP files carries it again in `provenance.credit` (`spp.*`) or as the last market note (`markets.*`)
("Source: Southwest Power Pool (SPP), Integrated Marketplace portal (portal.spp.org)"); keep it wherever you show the
numbers. `chatlmp markets params --market spp --prefix data.terms.` gives the terms as dated,
cited rows. Non-commercial use with citation is allowed.
**Commercial use needs SPP's written permission.** SPP's terms (www.spp.org/terms-conditions/): "Permission is implicitly
granted to copy and distribute ... (with appropriate citation) EXCEPT when such materials will be used, in whole or in
part, within a commercial publication ... Any commercial use of these materials requires prior, express written
authorization". You download SPP's files yourself; this package ships no SPP data file and fetches nothing (its tables
carry cited facts and short quotes from SPP's public documents).

**Network.** The grid is reconstructed from OpenStreetMap. The real model is CEII and must never be requested or used.
SPP's four cases (`spp-osm`, `spp-ac-osm`, `spp-west-osm`, `spp-west-ac-osm`) carry OpenStreetMap's plants and a
placeholder load sized to the whole interconnection, so a DC flow shows many overloaded branches; AC does not converge
on the `-ac-osm` cases yet, and none is matched or verified (docs/markets/spp.md at the repository root). Matched would
mean the case is consistent with the public data it was built from; it would not mean its topology, impedances,
ratings, flows or prices match SPP's.

**Inferred inputs.** Commitment, resource limits, load-distribution weights and Reserve Zone minimums are inferred, and
DC-tie limits rest on a nominal split of the 310 MW transfer. On a `spp.*` result, `provenance.inferred` lists what it
inferred and its medium- or low-confidence parameters. A `markets.*` result has the same field: `markets.backcast --rung E2`
lists the commitment, the resource limits and the fleet split of the masked supply.

**Your files.** You download SPP's files yourself and `chatlmp spp import` copies them in; the portal holds history from
2013, so a missing day is a gap in your files, not lost data.

**Scope.** Markets+ is a different market with a different tariff, not this one. The WEIS imbalance market ended 2026-03-31;
its data is archive only.

**East-West transfer.** 310 MW today, across Miles City and Stegall. Sidney is out of the market, and whether it flowed
is what your DC-tie files say.
A DC-tie file has one row per tie, direction and interval, with the MW already signed east to west. `spp dc-ties` reports
`net_ew_mw` net of direction, positive East to West.

**Whose numbers these are.** Results report whatever files your SPP files folder holds, and `provenance.read` names them.
`provenance.synthetic` is true, and a `synthetic` field leads the result, when what the op read is invented test data: never
present those numbers as real. An archive says so with a file named `SYNTHETIC` at its root, which this package's fixture
worlds write. The dated parameter tables stay unmarked beside such an archive, because they are cited real documents. A
location's name proves nothing either way.

## How to answer the questions people bring

**What is this price made of?** `markets decompose --market spp --day <day> --interval <end, ISO UTC> --location <id>` gives
LMP, MEC, MLC and MCC at one location and hour, with the location's balancing area in `area`. The MEC is measured against that
area's distributed-load reference, and the weights are inferred.

**Why was an hour's price high?** Decompose it first: congestion, not energy, is the usual cause, and the MCC says so. Then
`markets constraints --market spp --day <day>` shows the day's binding constraints and flags any VRL-priced ones, and `markets sf
--market spp --day <day>` gives shift factors, so shift factor times shadow price can be checked against the published MCC. The
constraints op reports per day, so connecting a constraint to an hour this way is inference: say so. Never invent weather, an
outage or a unit as the cause; no op shows those.

**What can't the data say?** Which unit or company set a price (offers are masked, unlocated and carry no identity); anything
that needs the real network model, which is CEII and is never requested; the reference weights, commitment and resource
limits, which are inferred; and a real-time VRL-priced shadow price's underlying redispatch cost, which relaxation hides.
When asked for any of these, say that it cannot be answered and why, and give what the data does show.

## Data

- Your SPP files folder is `$CHATLMP_SPP_FILES` when set, else `<data root>/spp/files` (`$CHATLMP_DATA`). Everything else
  the package keeps (back-cast results, a copied node registry, curated decisions) is under `<data root>/spp/` too, never
  under `<data root>/markets/spp/`, which `chatlmp markets fetch spp` replaces whole. Download
  SPP's files yourself from its public Integrated Marketplace portal (portal.spp.org; each product's page is in
  `chatlmp_spp.files`), then `chatlmp spp import --files PATH` (repeatable; files or folders) copies those whose names the package reads into
  `<folder>/<portal folder>/`, reporting each `imported`, `unchanged` or `refused` (a file whose first lines do not hold
  its product's header, binary junk under a portal name for instance, is refused); a changed file under a name already
  there is kept beside it as `<stem>__<sha12>.<ext>`, and the newest wins when read. Any tree of files under their portal
  names works too. Nothing fetches them. Every op that needs a file says so when none is there (`unavailable`, exit 4),
  naming the folder. E2 also needs `<folder>/spp-fleet.csv` and the day's binding-constraint file (it sets
  each hour's class: without it the day's hours are not cleared, and the reasons say why). A blank demand, NSI or reserve cell, or a DC-tie hour missing from its file, is never read as 0 MW:
  that hour is not cleared and the result's reasons name what it lacked. A file that does not end with a line break is
  refused as cut.
- A day with no file is `not_found` (exit 3) with the range on disk.
- Parameters are dated and never backdated: a key with no row on a day means unknown, not the same as later. The market
  builds from 2026-11-03 (`market.FIRST_BUILT`), so ops that need the whole market start there. `markets.params --at
  <earlier day>` still lists every parameter in force then; the reserve requirements it lists on such a day are the first
  buildable structure's, so read only the parameters.
- `spp.dc-ties --catalogue` and `spp.areas` read the parameter tables and need no files.

## Limits to know

- `markets.nodes` refuses until the node registry is built and copied to `<data root>/spp/nodes`, and
  `markets.losses` returns factors without coordinates until then. A built registry carries coordinates only on stations that
  passed the auto-accept rule or a person's decision; SPP's public files give too little reference truth to open that rule yet,
  so expect most or all pnodes to have none. Never read a missing coordinate as a location, and never guess one.
- The generic price ops take `--source` with any of `da_lmp_by_location` (the default), `da_lmp_by_bus`, `rtbm_lmp_by_location` and
  `rtbm_lmp_by_bus`; a real-time source reads the real-time constraints, and `markets.constraints` counts market-to-market rows
  (`m2m_rows`). E0 and E1 hour classes on `markets.backcast` cannot see VRL prices; `backcast.run.scoreboard` marks them. E3 is not
  wired yet.
- **What the rungs show.** No figure measured on SPP's files ships with this package: run the rungs on your own files.
  E0 passes show that the published files are consistent and are read right (LMP = MEC + MLC + MCC on every row, one MEC
  per area and interval: hard bars from the published four-decimal rounding), not that a model reproduces SPP's prices;
  the hubs are recomputed from your `Hub_Definitions.csv` and reported, not used as bars. E1 is a report, `ok` null. E2
  needs `spp-fleet.csv`, and the offers it re-clears are released 90 days late. E3 is not built. Never say this package
  reproduces SPP's prices.
- E1 and E2 are report-only until their targets are measured: their `ok` is null ("not checked"), never a pass, unless
  something failed. E2's `balance:generation:<area>` is a balance check (the plate's demand and interchange are the
  published ones), not a test of the inferred commitment; `fitted:` metrics are what the commitment was fitted to.

## Refusals and exit codes

`unavailable` (4): no SPP file in your files folder, or a value is unknown on the day. `not_found` (3): no such file or day. `invalid_input` (2):
a bad day, area, tie or interval. No op answers `internal` for a bad file: it is refused as `unavailable`, naming the file. A file that parses but has
problems (repeated or missing intervals) is read, and an op lists the problems: `notes` on a `spp.*` op, `issues` on a `markets.*` op.

## Where the rest lives

Paths from the repository root (the package is `markets/spp`):

- `markets/spp/AGENTS.md`: conventions and invariants for working on this package.
- `markets/spp/docs/sources.md`, `markets/spp/src/chatlmp_spp/params/KEYS.md`: governing documents and every parameter.
- `markets/spp/docs/hardening.md`: what the hardening suites hold and how to run them.
