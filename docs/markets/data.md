# Market data: the release, a local build, and your own files

*Part of the [Chat LMP documentation](../index.md) · [Markets](index.md).*

The market cases need data that never goes into git: the reconstructed networks, the public tables that label them,
and the operator files you bring. This page says where each comes from, how it reaches your data directory, and on what
terms. [data.md](../data.md) lists every dataset Chat LMP uses, the core's included.

**These are approximate public reconstructions.** They are not the ISOs' own network models, which are confidential,
and no ISO has reviewed or endorsed them. Line and transformer parameters are typical values by voltage class, the
generators are OpenStreetMap's power plants, the load is a placeholder, and the area each substation belongs to is
inferred. Results will differ from the ISOs' own studies and from published prices. Do not use them for operational,
planning, investment or trading decisions.

## What the release holds

**The release is published** as release 2026.12.01 of the Chat LMP repository on GitHub, separate from the
repository's code: its page, <https://github.com/leonhong18/chatlmp/releases/tag/2026.12.01>, lists the nine assets.
Each asset's file, address, size and SHA-256 are pinned in the markets package (`release/assets.json`), and
`chatlmp markets fetch <asset>` installs it ("Fetching it"). The other way to get a case is to build it yourself,
which needs a GeoPackage this repository cannot make (see "Building it yourself").

The release is laid out as one asset per market, plus the two interconnection cores the markets are cut from:

| Asset | Cases it holds | Built from |
|---|---|---|
| `pjm`, `miso`, `nyiso`, `ieso` | `<asset>-osm` and `<asset>-ac-osm`: that market's two cases from the Eastern core | the East build |
| `spp` | `spp-osm`, `spp-ac-osm` (Eastern) and `spp-west-osm`, `spp-west-ac-osm` (Western) | the East and West builds |
| `caiso` | `caiso-osm` and `caiso-ac-osm`, from the Western core | the West build |
| `east`, `west` | `east-osm`, `west-osm`: the whole interconnection core | the East and West builds |
| `ercot` | `ercot-osm` | the ERCOT package's own builder ([ercot.md](ercot.md)) |

A market package opens its own market's cases, and `chatlmp doctor` lists the ones installed. No package registers
the cores `east-osm` and `west-osm`: they are the networks the market cases are cut from, kept for rebuilding and
checking, and no command opens them as cases.

**What an East or West case holds.** A network from OpenStreetMap: buses, lines and transformers, with typical
resistance, reactance, charging and rating by voltage class. Its generators are OpenStreetMap's power plants and
stand-alone units with a stated output. Its load is a placeholder, a fixed share of the placed capacity spread over the
stations of the whole interconnection. A market's case therefore carries far more load than the market serves, and a
power flow on it shows many overloaded branches; that is expected. No EIA generator, capacity or load value is in these
cases. EIA-860, EIA-861 and the Census gazetteer decide only which area each station is in and where the market
footprints lie (for IESO's cases, only the stations on the US side). Station and line names are OpenStreetMap's `name`
tags, except that the West build writes "DC" for "HVDC" in converter stations' names. The ERCOT case is built
differently, with EIA data placed on it: [ercot.md](ercot.md) says what it holds.

A market has two cases:

- `<m>-osm` keeps the market in full and its neighbours' bulk system as a physical ring, and reduces the rest of the
  interconnection to DC equivalents, so loop flow through the neighbours stays; it is for DC studies.
- `<m>-ac-osm` keeps the market in full with physical branches only and cuts every other area at its ties, with the
  core's flows fixed there as injections. Where the market's own substations form pockets that reach the rest of it
  only through a neighbour's yard, the buses on the shortest path joining them are kept too (they keep their own area),
  so the case is one network. **It has physical branches only, and AC does not converge on it yet** at the placeholder
  injections. It is where an AC study would start once the injections are real.

Both record, in `case.json`'s `meta.boundary`, the part of each bus's load that stands for the system outside the case
(the DC equivalents' injections and the cut ties' fixed flows), so a tool that replaces the load can add it back. An
`-ac-osm` case also lists its connector buses (`meta.slice.connector_buses`).

**Line ratings** are the core's typical rating for the line's voltage class (its conductor and usual bundle). Where an
OpenStreetMap line is tagged with its bundle (`wires`: single, double, triple, quad) on every way it follows, the
build scales its rating by the tagged subconductors over the class's usual number. The GeoPackage the builds read today
does not carry that tag, so the networks built from it use class ratings throughout; a build from an OpenStreetMap file
that keeps it uses the tag. OpenStreetMap carries no thermal ratings, and no public source on hand gives them for the
East and West builds.

**Transformer banks** are not in OpenStreetMap either: a station shows its voltage levels, not its transformers. Each
pair of adjacent levels gets the typical bank size for that pair (100 MVA for 138/69 kV, 600 MVA for 345/138 kV, …),
and as many banks as its low side needs, by a stated rule. The need is half the combined rating of the line circuits at
the low-side bus, plus the generating capacity at that bus and every level below it in the station. The rule never
uses fewer banks than the core's (two where the low side has three or more circuits) and never more than four per pair.
Parallel banks are one equivalent branch: the ratings times their number, the impedance divided by it. A large plant
tied at a low voltage can still exceed four banks: the overload then stays visible.

**Areas** are assigned from public evidence only: OpenStreetMap operator tags read through this project's own operator
table, EIA-860 plants near the stations, market footprints drawn from EIA-861's service territories over the Census
counties, the hand-drawn outlines, and (in the East) the GeoPackage's country of each station.

Each asset is one file, `chatlmp-network-<asset>-<release>.tar.gz`, pinned by its SHA-256 in the markets package:
release 2026.12.01's are `chatlmp-network-pjm-2026.12.01.tar.gz` and so on, under
<https://github.com/leonhong18/chatlmp/releases/download/2026.12.01/>. It holds the built cases (`case.npz`,
`case.json` and a `report.json` of build figures), a manifest `asset.json` that lists every source with what it
decides in the asset, its year and its terms, and an `ATTRIBUTION.md` with the ODbL notice and every source's credit.
A market's asset also holds the market's published `verification.json` when it was measured on the very build packed,
so every case's notice quotes its label; the `east` and `west` assets hold the build's N1-N4 network checks, one
`network-checks/<market>.json` per market of that build ("Checking a case"). In release 2026.12.01 every market's asset
carries its `verification.json` (ERCOT's says "matched"; PJM's, MISO's, SPP's, NYISO's, CAISO's and IESO's "not
matched", each with what blocks it), and the `east` and `west` assets carry their network checks. Matched means the
case is consistent with the public data it was built from; it does not mean its topology, impedances, ratings, flows or
prices match the ISO's ([index.md](index.md#matched-and-verified)). No operator file, and nothing read from one, is in
an asset. A build enriched with an operator's files is never packed, and neither is one that read its footprints,
operator table or converter list from your own files. The OpenStreetMap extract is not in the release either.

## Fetching it

```
chatlmp markets fetch pjm
```

This downloads the asset from the release, checks its size and SHA-256 against the pin in the package, and unpacks it
into `$CHATLMP_DATA/markets/<asset>/` in one step. A download that does not match the pin is refused and deleted, and
whatever you had before stays as it was. An archive that holds anything but plain files and folders under its one top
folder (an absolute path, a `..`, a link or a device) is refused too. The result names the asset's notice and its
`ATTRIBUTION.md`.

To fetch from a mirror, give the URL and the checksum you trust: `chatlmp markets fetch pjm --url <url> --sha256
<64 hex digits>`. The URL may be `http`, `https` or `file`, so a copy of the asset file on your own disk works too:
`--url file:///path/to/chatlmp-network-pjm-<release>.tar.gz`. Take the checksum from the release's own list, the
`pins.json` the packer writes beside the assets (its `assets.<asset>.sha256`), or the pin in the markets package;
never from the mirror alone. The asset is checked against it and unpacked as a pinned fetch would be. Until a market
package registers the `markets` commands, the same functions run as `python -m chatlmp_markets.release fetch pjm`, and
`python -m chatlmp_markets.release status` lists every asset, whether it is released and whether it is in place. Each
`python -m chatlmp_markets.release` command first loads the installed plug-ins, as `chatlmp` does (`CHATLMP_PLUGINS=`
empty loads none), so an asset a package registers itself, ERCOT's, is known to it too.

## Building it yourself

```
chatlmp markets build caiso --source power.gpkg --inputs west.yaml --osm-extract 2026-10-08
chatlmp markets build spp --source power.gpkg --inputs east=east.yaml --inputs west=west.yaml
```

This rebuilds an asset on your machine from an OpenStreetMap GeoPackage and the public EIA and Census tables, then packs
and unpacks it exactly as a released asset would be. It is the way to check a release or to build from a newer extract.
`--osm-extract` gives the date of the OpenStreetMap extract the GeoPackage was made from: the builds do not read it
from the file, so without it the asset's `osm_extract` is empty and each case's terms say the date was not recorded.
The result says whether the market's committed `verification.json` was packed with the asset: it is only when it was
measured on this very build (the same inputs give the same cases), and otherwise the result says why, and the case
notices say "Verification: not measured." until you run `chatlmp markets verify` yourself. The ERCOT asset is the ERCOT
package's own build, with its own arguments (an `.osm.pbf` or a GeoPackage, and as `--inputs` only the Census Texas
outline): [ercot.md](ercot.md) has them, and a market case that is not in place names its asset's build command, as
does a refused fetch.

**What `--source` must be.** The builders read a GeoPackage of OpenStreetMap's power layers made from a Geofabrik
extract by Open Infrastructure Map's imposm mapping and SQL (BSD-3-Clause). It needs the layers `power_line`,
`power_substation_polygon`, `power_substation_point` and `power_plant`, with the columns the core's reader uses
([the OSM region builder](../osm-region.md)). For the East build it also needs two columns that only that processing
writes: `ref_eia` on `power_plant` (OpenStreetMap's `ref:EIA` tag) and `country` on the two substation layers. That
processing is not part of this repository, and an `.osm.pbf` has neither column, so **a release asset cannot yet be
built from a public OpenStreetMap extract with this repository alone**. `markets build` refuses a source that is not
such a GeoPackage and names what it lacks.

`--inputs` is a YAML file naming the inputs by path, relative to the YAML's own folder. Give one file for every build,
or one per build as `east=FILE` and `west=FILE`; the `spp` asset needs both builds, and a `BUILD=FILE` for a build the
asset does not run is refused rather than ignored. These are every key the builds accept; any other is refused by
name, and an operator's file is never one of them:

| Key | Build | What it is |
|---|---|---|
| `gpkg` | East, West | the GeoPackage (`--source` replaces it) |
| `eia860` | East, West | EIA-860's annual zip as EIA publishes it, for example `eia8602025.zip` (its plant sheet is read) |
| `eia861` | East, West | EIA-861's annual zip, for example `f8612025.zip` (service territories, and sales by utility and state) |
| `eia930` | East, West | EIA-930's six-month INTERCHANGE CSV, for example `EIA930_INTERCHANGE_2026_Jan_Jun.csv` (the West takes a list); it only checks the build's ties |
| `census_counties` | East, West | the Census county gazetteer zip, for example `2024_Gaz_counties_national.zip` |
| `yardsticks` | East | optional: a CSV of published circuit-km totals for the build's N2 check, with columns `market`, `class`, `metric`, `value`, `low`, `high` and `source` |
| `equiv_tol`, `equiv_max_per_bus` | East | optional: how the slices' DC equivalents are pruned (3e-5 and 150 by default) |
| `operator_rules` | East | optional: your own operator table instead of the packaged one |
| `footprints` | East, West | optional: a GeoJSON of footprints read instead of drawing them from EIA-861 (the West writes its drawing there when the file does not exist) |
| `keep_converters` | East | optional: extra OpenStreetMap ids of converter stations to keep |

The year in each EIA and Census file name is recorded in the build's report, and the packer copies it into the asset's
sources. The last three keys put your own tables in place of the package's, so the build's report lists them under
`replaced`. Packing refuses such a build, as it refuses an enriched one, because it cannot tell where your tables came
from. `markets build` packs what it builds, so it refuses them too; run the network builders themselves for a build
that uses them (below).

The East build needs about 8 GB of memory and a few minutes on a recent laptop; the West build less. A build runs with
no enrichment, and a built asset and a fetched one look the same to every command. The build folders stay under
`$CHATLMP_DATA/markets/.build-<asset>/` so a rebuild can reuse them; delete them when you no longer need them.

## Checking a case

`chatlmp markets verify` checks a case against the public data it was built from ([index.md](index.md) has the checks
and the labels). It reads the EIA-860 and EIA-861 zips, the Census gazetteer, and EIA-930's six-month **BALANCE** CSVs
(demand and interchange by hour), not the INTERCHANGE file the build reads. Without one of those four, given by its
flag or found in its default place (`<data>/eia860/eia860*.zip`, `<data>/eia861/f861*.zip`,
`<data>/market/raw/eia/EIA930_BALANCE_*.csv`, `<data>/census/*Gaz_counties*.zip`), it refuses before it solves
anything and names each one missing: without them every area would keep the network's placeholder load and plants.
Without `--case` it measures the market's interconnection network (`east-osm` or `west-osm`, with `<market>-ac-osm`
for S2), as the published files do; give another case folder with `--case`, for example
`$CHATLMP_DATA/markets/pjm/cases/pjm` (a slice: add `--core` with the network it was cut from).

Its N1-N4 checks come from a network build, written by `python -m chatlmp_markets.network.checks --east DIR --west DIR
--out DIR`; each market's file there names the cases it was measured on, its build's core among them, by the SHA-256
of their `case.npz`. The `east` and `west` assets carry those files for the markets of their build, so a fetched core
has them without the build's folders: `$CHATLMP_DATA/markets/east/network-checks/<market>.json` for PJM, MISO, SPP,
NYISO and IESO, and `$CHATLMP_DATA/markets/west/network-checks/caiso.json` for CAISO
(`chatlmp_markets.release.layout.network_checks_file` finds them). Without `--network-checks`, verify reads a
`network-checks` folder or `network-checks.json` beside the case or in the folders above it up to its asset's top,
else that asset file; a report found that way that does not tie to the case is left out, and N1-N4 say why. A report
is read only when it ties to the case measured: by its fingerprint, or by a listed case's `case.npz` checksum (the case
itself, a slice's `--core`, or the AC case once every bus of it is found in the case measured). One given with
`--network-checks` that ties to nothing, or names another case or build, is refused before anything is solved. N2's
official rows cite their publication (`document`, `edition`, `url`) from the markets package's own table,
`chatlmp_markets/network/yardsticks.csv`, which says where this copy records no URL or date.

Each `verification.json` records the command that measures it again: `reproduce.command`, with `reproduce.folders`
saying what each placeholder (`<case>`, `<ac-case>`, `<network-checks>`) stands for, and its input files by name and
SHA-256 under `inputs`. EIA revises the BALANCE files, so a copy with another SHA-256 gives other figures. A case
notice that quotes your own run says so, with its date, hour and inputs, never as the published verification.

## Your own operator files

Operator price, node, constraint and bid files are never part of the release. You download them from the operator's
public site under its terms ([index.md](index.md#operators-files-and-their-terms)), and the tool reads them on your
machine. Each market package files them with its own import command, in its own folder outside the asset folder:

| Market | Command | Folder (or the variable that moves it) |
|---|---|---|
| PJM | `chatlmp pjm import --files <folder or file>` | `<data>/pjm/files` (`CHATLMP_PJM_ARCHIVE`) |
| MISO | `chatlmp miso import --files <folder or file>` | `<data>/miso/archive` (`CHATLMP_MISO_ARCHIVE`) |
| SPP | `chatlmp spp import --files <folder or file>` | `<data>/spp/files` (`CHATLMP_SPP_FILES`) |
| NYISO | `chatlmp nyiso import --files <folder or file>` | `<data>/nyiso/files` (`CHATLMP_NYISO_ARCHIVE`) |
| CAISO | `chatlmp caiso import --files <folder or file>` | `<data>/caiso/files` (`CHATLMP_CAISO_FILES`) |
| IESO | `chatlmp ieso import --files <folder or file>` | `<data>/ieso/files` (`CHATLMP_IESO_FILES`) |

ERCOT's price reports are read as [ercot.md](ercot.md) says.
MISO's files are downloaded by hand only: its terms forbid automated access.

The network builders also take operator files as a local enrichment that relabels substation areas: `python -m
chatlmp_markets.network.east_build all --inputs east.yaml --enrich local.yaml --out DIR`, and the same `--enrich` on
`python -m chatlmp_markets.network.west build`. The enrichment file names your files by key, and each builder lists the
keys it reads. This package ships no code read from an operator's files: its operator table names PJM's transmission
zones, MISO's local balancing areas and Florida's utilities by their public names, and no SPP area code at all, so with
SPP's files you also give `spp_codes`, your own map from the codes they use to areas (`chatlmp_markets.network.enrich`
says how to write it).
An enriched build records what enriched it in its report, and packing refuses it, as it refuses a build whose report
does not say; `chatlmp markets build` never enriches. Nothing an enrichment reads leaves your machine.

## Where the files land

Every asset unpacks to `$CHATLMP_DATA/markets/<asset>/` ([the data guide](../data.md) says where the data directory
is). A new copy is unpacked beside the old one and swapped in with a rename, so a market package never reads a
half-written asset. An asset folder holds only the files its asset wrote, which its `asset.json` lists (`files`):
`asset.json`, `ATTRIBUTION.md`, the case folders under `cases/` and, when packed, `verification.json` or
`network-checks/`. If the folder holds anything else, at any depth, such as your own inputs, a local build or a
verification result kept there, fetch and build refuse to replace it and name each such file, rather than delete it.
Keep your own files elsewhere: `chatlmp markets verify` writes its results to `$CHATLMP_DATA/markets/verification/`,
outside every asset. A market package finds its case by case id and lists it in `chatlmp doctor` once it is in place.
Unpacked files get the time they were unpacked.

## Licence and attribution

Network data © OpenStreetMap contributors, available under the Open Database License (ODbL) 1.0. The built network
files are a database derived from OpenStreetMap, and they are themselves offered under the ODbL 1.0
(<https://opendatacommons.org/licenses/odbl/1-0/>; the licence text is not bundled). If you share them, or a database
adapted from them, keep the attribution and offer the adapted database under the ODbL. Each case's `case.json` carries
that notice and the extract's date (when the build recorded one) in `meta.terms`, so a case file taken out of its asset
still says them, and a loaded case keeps that text, the market's own following it. If you publicly use results you
compute from the networks (produced works, in the ODbL's terms), they must carry a notice that they contain information
from OpenStreetMap, available under the ODbL 1.0; and if they come from a database you adapted from the networks (a
case you edited, say), you must also offer their recipients that adapted database, or a file of your changes or of
how you made them, in a machine-readable form (ODbL sections 4.3 and 4.6). The software is licensed separately, under
Apache-2.0.

A source with its own credit is credited in the asset that uses it. The ERCOT build can rate its lines from FERC Form 1
via Catalyst Cooperative's PUDL, under CC-BY-4.0 (<https://creativecommons.org/licenses/by/4.0/>). Its build writes
that credit into an `ATTRIBUTION.txt` beside its case, which the packer packs with the case, and the packer refuses any
asset whose builder does not name its sources, so `asset.json` and `ATTRIBUTION.md` list them too; `ATTRIBUTION.md`
gives each CC-BY source's licence address beside its credit.

## Sources and terms

The East and West assets are built from these sources. Each asset's own `asset.json` lists the ones it uses, with the
data year, and the ERCOT asset lists its builder's sources ([ercot.md](ercot.md)).

| Source | What it decides in the asset | Terms |
|---|---|---|
| OpenStreetMap, as a Geofabrik extract processed by Open Infrastructure Map's imposm mapping and SQL | the network and the plants placed as generators; in the East build, also the country of stations outside the United States (OpenStreetMap's boundary relations, through the GeoPackage's country attribute) | © OpenStreetMap contributors, Open Database License (ODbL) 1.0; the processing code is BSD-3-Clause |
| NOAA U.S. Maritime Limits and Boundaries and Census Bureau TIGER/Line, through the GeoPackage's country attribute | which stations are in the United States, so the US area labels stop at the border (East build, labels only) | U.S. Government works, public domain in the United States; the Census Bureau asks to be credited as the source. The GeoPackage does not record the TIGER/Line year, so the release gives it when packing (`--vintage noaa-tiger=<year>`) |
| EIA-860, EIA-861 | the areas of stations near EIA-860's plants and of utilities' stations; the market footprints | U.S. Energy Information Administration: "government publications are in the public domain and are not subject to copyright protection"; EIA asks that an acknowledgement include the publication date: a released asset gives the data year and the publication date (`--published eia-860=<date>`, which packing a release requires). Release 2026.12.01 credits EIA-861 (its 2025 data) with its publication date, 2026-10-07, and EIA-860 and EIA-930 with the year 2026: no exact day was on record when they were packed, and the assets' `ATTRIBUTION.md` says so and points to EIA's page for each form. A local build's gives the data year, and its `ATTRIBUTION.md` says where EIA gives the date |
| EIA-930 | nothing in the network files: it checks the build's ties, and the `east` and `west` assets' N1-N4 checks compare with its published neighbour pairs | as EIA-860 |
| Census county gazetteer | county locations, which place EIA-861's territories for the footprints | U.S. Census Bureau, a U.S. Government work, public domain in the United States |
| The operator tables (`network/regions/operator_rules.csv` for the East, `network/west/evidence.py` for the West) | which utility's substations belong to which area | this project's own heuristics, published as such and unverified; each East rule says whether an EIA-861 utility name matches it (`eia861`) or none does (`manual`) |
| The drawn outlines (`network/regions/*.yaml` for the East, the Western outline in `network/west/region.py`) | ERCOT's boundary (cut from the Eastern build), Ontario's footprint, and the border outlines that stop the US footprints at the Canadian and Mexican borders (both builds) | drawn for this project from general geography, approximate; a few river-border vertices (the Niagara, Detroit, St Clair and Rainy rivers, the St Lawrence near Cardinal, and the Rio Grande at El Paso, Reynosa and Brownsville) were adjusted against OpenStreetMap's substations and their country labels, and the Western outline passes just east of the OpenStreetMap-positioned DC ties ([osm-region.md](../osm-region.md)) |
| The DC-tie lists (`network/east.py`, `network/west/region.py`) | which DC elements the cases list, and their nominal ratings | nominal ratings from public descriptions, each marked with its source or as unverified; positions are OpenStreetMap stations' positions, or rough positions where none matches |
| The typical parameters (the core's `chatlmp.model.typical`) | every line's and transformer's resistance, reactance, charging and rating | this project's own typical values by voltage class |

Each asset credits only the tables its own build read: an East asset names the East's outlines, operator table and
DC-tie list (`chatlmp-tables-east`), a West asset the West's (`chatlmp-tables-west`), and SPP's asset both.

## The asset format

The archive holds one top folder named after the asset:

```
<asset>/
  asset.json          the manifest (below)
  ATTRIBUTION.md      the ODbL notice, the sources and their credits
  cases/<case>/case.npz, case.json, report.json (and a registered builder's ATTRIBUTION.txt)
  verification.json   a market asset only: its publishable verification, when measured on the build packed
  network-checks/<market>.json   the east and west assets only: the build's N1-N4 checks per market
```

| `asset.json` field | Holds |
|---|---|
| `format` | 1 |
| `asset` | the asset's name, which must match the name it was fetched as |
| `release` | the release label (a local build's is `local-<date>` unless given) |
| `built` | the day the build finished |
| `licence` | `ODbL-1.0` |
| `cases` | each case id mapped to its folder inside the asset, for example `{"pjm-osm": "cases/pjm"}` |
| `osm_extract` | the date of the OpenStreetMap extract, when known (null: the build did not record it) |
| `enriched` | always `[]`: no packed build was enriched |
| `sources` | every source the cases are built from: `id`, `name`, `licence`, `attribution`, `url`, `use` (what it decides), `vintage` (its data year) and, where the release recorded one, `published` (its publication date) |
| `checked_with` | sources a build only checked itself against (nothing from them is in the network files), in the same shape |
| `notice` | the one-paragraph disclaimer the market's commands show |
| `files` | every file the asset holds, as paths inside its folder: what a later fetch or build may replace (nothing else) |

The packer also writes into each East or West case's `case.json` the ODbL notice and the extract's date
(`meta.terms`, `meta.osm_extract`), and into each case's `report.json` its build's `enriched` list. The build's own
files are left as they were.

The pins sit in the markets package's `release/assets.json`, one entry per asset: `file`, `url`, `sha256` and
`bytes`. Every asset's pin is filled for release 2026.12.01; an entry with no `sha256` would mean that asset is not
released, and `fetch` would refuse it. A release is written with `python -m chatlmp_markets.release pack --build
east=DIR --build west=DIR --out DIST --release <label> [--osm-extract <date>] [--verification <asset>=FILE]
[--no-committed-verification] [--vintage <source>=<value>] [--published <source>=<date>]`. Since it loads the
installed plug-ins first ("Fetching it"), ERCOT's registered asset is packed by the same command. It refuses an
enriched build, a build with replaced tables, and a registered build that names no sources. `--osm-extract` is written
into `asset.json` for a build whose report does not record the extract's date, including one that names only the file
it read (ERCOT's says "GeoPackage <file>"). Each market asset gets the market's committed
`markets/<market>/verification.json` (or the file `--verification` gives) only when that verification was measured on
the builds packed: its `case.fingerprint` must be the fingerprint of one of their cases, so a verification of another
build is refused when given and left out, with the reason, when committed. `--vintage` and `--published` record what
a build cannot (the TIGER/Line year, EIA's publication dates); because EIA asks a credit of its data to include the
publication date, `pack` refuses an asset that credits an EIA form without its `--published` date (a local
`markets build` packs without them, and its `ATTRIBUTION.md` says the date was not recorded). `--published` takes a
date as YYYY-MM-DD, or as YYYY-MM or YYYY when only the month or the year is on record; the asset's `ATTRIBUTION.md`
then says that no exact day was on record when it was packed, and that EIA's page for the form gives it. It writes
the assets and a `pins.json` beside them: their checksums and sizes, the assets skipped, and what was done with each
market's verification. Release 2026.12.01 was packed with `--osm-extract 2026-10-08 --vintage noaa-tiger=2025
--published eia-860=2026 --published eia-861=2026-10-07 --published eia-930=2026`.
