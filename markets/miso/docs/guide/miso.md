# MISO on Chat LMP: the agent's guide

This guide is for an agent (or a person) driving Chat LMP on the MISO market through `chatlmp-miso`. The `chatlmp`
commands below work from any directory. Start with `chatlmp markets list --market miso`, and read each op's `--help`
(over MCP, its `schema`) before using its numbers: they carry the same warnings as this page.

## MISO's terms: no automated access, files saved by hand

MISO's website terms forbid automated access ("agents, robots, scripts, or spiders"), so this package never downloads
anything and contacts no MISO host. You save the reports yourself, by hand, from MISO's public site (its market reports
page), under its terms, keeping the names MISO gives them, and file them:

```
chatlmp miso import --files ~/Downloads/miso      # checks each file with its parser, then files a copy
```

MISO's terms also forbid redistribution and derivative works: MISO prices cannot be used for a published price
comparison. Keep the files and every number read from them on your own machine, and never paste raw MISO files or
rows into anything shared.

## Read before using any number

These are the facts every answer about MISO depends on. `chatlmp miso rdt --help` states them in full. A generic op states
those that bear on it in its help and all of them in its result (`market_notes`) and in `chatlmp markets guide --market miso`.

**Components, signs and reference.**
- LMP = MEC + MLC + MCC at every node, every sign +1. The files publish LMP, MLC and MCC; MEC is their residual, one value per interval across CPNodes. MLC = -MLSF x MEC.
- MEC is the price at a load-weighted reference bus: MEC is not lambda (not a system lambda) and not a hub price.
- Never read MEC as an ERCOT system lambda: ERCOT's lambda carries no losses, while a MISO price has its own loss component against the load-weighted reference, so compare like with like.

**Time base.**
- Hours are hour-ending EST all year: no DST, no repeated hour. `interval_end` in results is UTC.
- `markets decompose --interval` takes the UTC end (EST + 5 h) or an index that counts from 0, so hour-ending 8 is `--interval 7`.

**Ex-ante and ex-post.**
- Ex-post (ELMP) prices settle; ex-ante prices are the dispatch run. Never score an ex-ante back-cast against ex-post prices.

**Market structure.**
- Day-ahead SCUC and SCED are separate stages, and real-time dispatch is one five-minute interval with no dispatch look-ahead.

**Reserves and the RDT.**
- Reserve MCPs are cumulative: Reg includes the Spin and Operating Reserve scarcity duals.
- RDT duals sit inside every node's MCC (the North/Central-South transfer limit), so congestion is not only the binding transmission constraints.
- Shortage parameters changed on 2025-09-30 (VOLL, ORDC, circuit breakers): switch sets on that date.

**Offers.**
- Offer-disclosure lag: masked cleared offers post three months late, and carry the region only.
- Masked offers are never attributed to a unit or a location: no node, owner or unit type.

**What this data cannot tell you.**
- No op names the unit that set a price, its owner, its offer, or which side of the RDT a node is on: say so rather than estimate. A node's MCC equal to one side's `rdt_in_mcc` suggests that side only if nothing else bound that hour, and that is an inference.
- `markets constraints` is the day-ahead report only, as totals per constraint (`binding_rows` counts constraint-intervals).
- In `miso elmp-effect`, `max_abs_delta_lmp` is the largest change at any CPNode that hour, and `locations` holds each node's means over the days asked: neither is one node's change in one hour.
- This package names no hub, node or interface: those come with the files you file (and, for hub membership, a node registry you supply in `<archive>/nodes/`).

**Terms.**
- Terms code miso-files:forbidden.none.forbidden@2026-11-07: MISO's terms forbid automated access, redistribution and derivative works, so nothing downloads MISO's files: a person saves them by hand and files them with `chatlmp miso import --files <folder>`. Never paste raw MISO files or rows into anything shared, and never publish a comparison of MISO's prices.

**Synthetic data.** An archive with a `SYNTHETIC` file at its root (the test and benchmark world) makes every result that reads it say so, in `provenance.synthetic` (with `basis: synthetic`) and a `synthetic` field at the top of the result: its prices, nodes and days are invented, so never present them as MISO's. Parameters and terms are cited documents and stay real.

**Network.**
- The network is reconstructed from OpenStreetMap; the real model is CEII and must never be requested.

**What is inferred, and how you can tell.**
- Inferred inputs are marked: `provenance.inferred` on these results, `confidence` and `note` on parameters (for example the North/Central weight behind regional prices, from published load, and E2's commitment).

## Installing

The core alone (`chatlmp`) has no `markets` command. MISO needs three packages from the Chat LMP repository: the core,
`chatlmp-markets` (the shared market method, `markets/common`) and `chatlmp-miso` (`markets/miso`). Install the core as
the tool with the other two added, from a checkout:

```
uv tool install --from <checkout> chatlmp --with <checkout>/markets/common --with <checkout>/markets/miso
chatlmp markets list --market miso        # names miso
```

MISO's files are read from `$CHATLMP_MISO_ARCHIVE` (default `<data dir>/miso/archive`), which is also where
`chatlmp miso import` files them; `chatlmp doctor` names that folder as the `miso_archive` input.

## Network cases

Two network cases come with the package, from the Chat LMP network data release: `miso-osm`, the DC slice (MISO in
full, the rest of the Eastern Interconnection as equivalents), and `miso-ac-osm` (MISO's physical branches only, the
other areas cut at their ties; AC does not converge on it yet). They are approximate public reconstructions from
OpenStreetMap (ODbL): OpenStreetMap's lines and plants, a placeholder load sized to the whole Eastern Interconnection
(so a DC power flow shows many branches over their ratings, as expected), and EIA-861 and Census data for the footprint
only, with typical parameters by voltage class. No EIA-860 generator or EIA-930 load and interchange data is placed on
them yet. They are not MISO's network model, and not for operational, planning, investment or trading decisions.

The release is published (release 2026.12.01): `chatlmp markets fetch miso` downloads the ODbL network release, never
anything from MISO, checks it against the SHA-256 the package pins and unpacks both cases; each case's notice then
carries the packed verification's label. A local build is the alternative, and needs an OpenStreetMap power GeoPackage
with columns this repository cannot produce from public OpenStreetMap data alone (`docs/markets/data.md`):

```
chatlmp markets fetch miso                                          # the release's asset
chatlmp markets build miso --source power.gpkg --inputs east.yaml   # a GeoPackage in the build's own schema
```

They land in `<data dir>/markets/miso/`, which a fetch or a build replaces whole; MISO's own files (the archive, masked
supply, back-cast results) live apart, under `<data dir>/miso/`. `chatlmp markets verify --market miso --case
<the case folder>` measures a case on your machine; its notice then gives the label, with what "matched" means: the case
is consistent with the public data it was built from, not that its topology, impedances, ratings, flows or prices match
MISO's. The committed measurement, with its label, what it means and each check's figures, is `markets/miso/verification.json`
in the Chat LMP repository, and the repository's page `docs/markets/miso.md` explains it. MISO is at most "matched, not
price-verified": its terms rule out a published price comparison.

## Getting started

```
chatlmp miso import --files ~/Downloads/miso      # file the reports you saved by hand
chatlmp markets list --market miso        # the structure, and which data the archive has
chatlmp markets decompose --market miso --day 2026-03-02 --limit 20
chatlmp markets backcast --market miso --rung E0 --days 7
```

Every op answers one JSON document. `markets.backcast`, `miso.rdt` and `miso.elmp-effect` are jobs: `--detach` returns an
id at once, then `chatlmp jobs status <id>`, `jobs wait <id>`, `jobs results <id>`, `jobs cancel <id>` (a cancelled job's
result is marked `partial` with the days it finished).

An op that needs something missing refuses with the reason (`unavailable`, exit 4) and what would fix it. For example,
with nothing filed yet:

```
$ chatlmp miso rdt
{"error": {"code": "unavailable", "message": "market 'miso' has no da_pbc files yet: nothing is filed in <archive>",
 "fix": "download the reports yourself in a browser from MISO's public site, under its terms, then `chatlmp miso import
 --files <folder>` checks and files them (MISO's terms forbid automated access: nothing downloads MISO's files); ..."}}
```

## The ops

Generic (`--market miso`): `markets.list`, `decompose`, `constraints`, `losses`, `sf`, `nodes`, `backcast`, `params`.
Each one's help gives its `--market miso` command under `next`. A call with no `--source` reads the ex-ante day-ahead
file; `--source da_expost_lmp`, `rt_lmp_prelim`, `rt_lmp_final` or `rt_5min_expost_lmp` reads another
(`chatlmp markets list --market miso` names them). Binding constraints exist only for the ex-ante day-ahead file, so
`markets sf` and an E1 back-cast refuse the others. MISO's own:

**`miso.import`**: files reports you downloaded by hand. It only files what you saved yourself; it never downloads.
Each file is checked by its reader (the name, the layout, the day in its title against the day in its name), then
copied, never moved, into `<archive>/<product>/<YYYY-MM-DD>/<name>`. One row per file: `filed`; `kept` (the same bytes
are already filed); `versioned` (new bytes under a name already filed that day: filed beside it as
`<stem>__<sha12>.<ext>`, and the newest filing is the one read); `skipped` (with the reason; nothing of it is copied).
A year-to-date file (`2026_da_bc_HIST.csv`) has no day in its name and is filed under the day it is imported (EST).
An NSI or NAI series you save yourself is named `YYYYMMDD[THHMM]_nsi_5min.json` or `YYYYMMDD[THHMM]_nai.json`.

Which reports are read out of the box: those whose layout a MISO Readers' Guide documents (the hourly LMPs and ASM
MCPs, the day-ahead and real-time binding constraints and overrides, the supplemental constraint file, the SRPB
power-balance constraints, the real-time intraregional scheduled flow, load by Local Resource Zone, and the next-day
interchange report; `docs/sources.md` names each guide). Every other report (the five-minute LMPs and MCPs, the STR and
ramp MCPs, the year-to-date constraints, the look-ahead by region, the fuel mix, the operating margin, NSI and NAI) is
read only through a column mapping you write for your own files: `<archive>/mapping.toml`, or the file
`$CHATLMP_MISO_MAPPING` names, one table per product, from your column names to the package's fields. Without one,
the import skips such a file and says why. The fields and an example with invented column names are in
`chatlmp_miso/data/mapping.example.toml` and the docstring of `chatlmp_miso/data/mapped.py`.

```
chatlmp miso import --files ~/Downloads/miso
chatlmp miso import --files 20260308_da_exante_lmp.csv --files 20260307_da_bc.xls
```

**`miso.rdt`**: the North/Central-South Regional Directional Transfer (3,000 MW southbound, 2,500 MW northbound) as
published. Reads `da_pbc` (or `rt_pbc` with `--run rt`), `rt_irsf`, the ex-ante MEC and regional load.

```
chatlmp miso rdt --day 2026-03-02
chatlmp miso rdt --run rt --day 2026-03-02 --limit 288
chatlmp miso rdt --day 2026-03-02 --days 30 --detach
```

Per binding interval: `direction`, `posted` (read as MISO's negative-posted dual; the sign on RDT rows is unverified
until a real archive runs, so it is listed in `provenance.inferred`, and a positive post is noted), `mu` (its magnitude),
`penalty_priced` (a Schedule 28B step or the row's posted curve set it, not redispatch), and, day-ahead only, `mec`, the
`north_central` and `south` prices and `rdt_in_mcc`, the RDT term inside a node's MCC on each side. The regional prices
need the reference's weight on North/Central, which MISO does not publish, so it comes from published load and is listed
in `provenance.inferred`; `--north-central-weight 0.75` overrides it. Real-time has no regional prices here, because the
RT LMP files are ex-post prices.

**`miso.elmp-effect`**: ex-post minus ex-ante on the day-ahead market, per hour and per CPNode. Real time has no
ex-ante LMP file. An hour is `flagged` when |ΔMEC| exceeds $1.00, the same rule that keeps it out of the E2 bars.

Both ops give `currency` (ISO 4217, USD for MISO): what their prices, shadow prices and bands are in. Nothing is converted.

```
chatlmp miso elmp-effect --day 2026-03-02
chatlmp miso elmp-effect --day 2026-03-02 --days 30 --detach
chatlmp miso elmp-effect --location HUB --limit 10
```

## Explaining a high hour

```
chatlmp markets decompose --market miso --day 2026-03-02 --interval 7 --location HUB   # hour-ending 8: --interval counts from 0
chatlmp miso rdt --day 2026-03-02
chatlmp miso elmp-effect --day 2026-03-02
```

Compare the hour's energy with `energy_series` (the rest of the day) before blaming congestion: a high MEC raises every
node. Then split MCC into `rdt_in_mcc` and the rest. Name the unit behind the price only to say no op can.

## The back-cast ladder

`chatlmp markets backcast --market miso --rung E0|E1|E2`.

| Rung | What it proves | Bars |
|---|---|---|
| E0 | There is one MEC per interval (the identity LMP = MEC + MLC + MCC holds by construction: MISO publishes no MEC, so it is derived as the remainder, and is reported only) | hard (verified) |
| E1 | Shift and loss factors reproduce the published MCC and MLC; each shift factor includes the RDT dual; each day is fitted with the day before it (`pool_days` 2) | report-only: "not checked" (`ok` null) unless the sign, identifiability or a repeated row fails |
| E2 | A regional copper plate of the masked offers reproduces the ex-ante MEC | report-only, on your machine only; ex-post is never scored |

Each rung scores the ex-ante day-ahead file. Masked offers carry the region only, and commitment is inferred from
published aggregates, so E2 is an inference, marked as such. E2 compares its re-cleared energy price with the MEC in
your own MISO files: it runs only on your machine, is never part of a verification label, and its results are not for
publication (MISO's terms rule out a published price comparison). `ok` is true, false or null: null is "not checked",
never a pass. E0 compares prices to the cent (a tolerance this package chooses, not a figure MISO publishes).

No rung has been run on a real MISO day in this package's tests: MISO's files are filed only by hand and none is
committed, so the recorded-day test skips and every result the tests check comes from the synthetic world. E0's
"verified" label means its bar can fail on a real file (one MEC per interval), not that it has been run on one; E0
shows only that the published files are consistent and read right, never that a model reproduces MISO's prices.

Where `<archive>/nodes/` lists a hub's members, E0 also recomputes the hub as their equal-weight mean and scores it,
report-only: hub membership is not public, so no bar is measured, and a miss is a note, never a reason.

E0 cannot see a constant offset on every LMP, or every MCC reversed together with its shift factors: both leave every
published relation intact. A price file must price at least two locations per interval. The binding constraints are
the `da_bc` and `da_pbc` reports together: with one missing, the day has none (the reason names it).

E2 never clears a missing input as zero. An hour is left out, and the result's reasons name what it lacked, when
`da_pbc` or `da_bc` is not filed for the day, when the ex-post file is not filed (its ELMP hours could not be
flagged), or when a blank-region offer and no `fleet.csv` pool the regions in an hour the RDT bound. Filing the
missing file later re-clears the day. Masked offers have no parser yet, so E2 needs a package in
`$CHATLMP_MISO_MASKED`.

## Never

- Never download MISO's files by script, and never script any request to a MISO host: save them by hand and file them
  with `chatlmp miso import`.
- Never paste raw MISO files or rows into anything shared, and never publish a comparison of MISO's prices.
- Never request MISO's network model, planning cases or anything CEII.
- Never infer the unit or location behind a masked offer.
