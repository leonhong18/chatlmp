# IESO (Ontario)

> **What this case is.** A reconstruction of the Ontario transmission network from OpenStreetMap (extract of
> 2026-10-08), with OpenStreetMap's plants as its generators and a placeholder load sized to the whole interconnection,
> so a DC power flow on it shows heavy overloads that say nothing about Ontario's grid. Only ERCOT's case places EIA-860
> and EIA-930 data; EIA's data stop at the border, and IESO's own generator and demand reports are not placed on this
> case yet. It is not IESO's model and is not endorsed by IESO.
>
> **Verification** (`markets/ieso/verification.json`, measured on 2026-12-01 by the shared verifier on the network
> build of 2026-11-30): **IESO is not matched and not verified, and it cannot be matched by this method.** The checks
> "matched" needs rest on EIA data, and EIA-860, EIA-861 and EIA-930 stop at the border: G1 (generators), L1 (load) and
> L2 (interchange) are not measured, because the verifier does not yet take IESO's own generator and demand reports as
> an input, and N3 (neighbour pairs) is not measured, because EIA-930 has pairs for US balancing areas only. Of the
> rest, it fails S1 (DC power flow) and S3 (DC-OPF), both on the Eastern solve it shares and with no failing branch in
> IESO's own area, and S2 (AC power flow); P1 (prices) is not measured, and it passes N1 (1.011 of OpenStreetMap's
> circuit-km) and N2 (0.977 of the circuit-km Hydro One publishes). The figures describe the whole Eastern network
> (`east-osm`) with EIA-860's generators and EIA-930's demand for the hour ending 2026-10-10 20:00 UTC placed on a copy
> in the US areas; Ontario keeps the network's own plants and placeholder load. Matched means the case is consistent
> with the public data it was built from (OpenStreetMap's lines, EIA's generators, EIA-930's load and interchange). It
> does not mean its topology, impedances, ratings, flows or prices match IESO's. Verified adds a solved AC case, a
> DC-OPF with no limit relaxed and published prices matched over at least 24 hours, which only runs on your machine: it
> is a local-only label, never published.
>
> **Known gaps:**
> - G1, L1, L2: generators are OpenStreetMap plants and the load a placeholder, and no EIA layer reaches Ontario;
>   measured once on an earlier build with IESO's own reports, the generator check (G1) failed, because that network
>   kept no plant names, and the load allocation (L1) did not meet its bar, because the buses carry no IESO zone labels
>   (those figures are not in `verification.json`, so this page does not quote them).
> - N3: the ties to MISO and NYISO are weak.
> - S1: the shared Eastern solve has 7 branches with a DC angle difference over 30°, none of them with an end in IESO's
>   area. S3: its DC-OPF relaxes 194 branch limits, none of them on a branch with an end in IESO's area. Both fail on
>   the rest of the Eastern network, not on Ontario's.
> - S2: AC does not converge on `ieso-ac-osm`, with or without synthetic reactive compensation.
>
> **Your own IESO files:** IESO's Terms of Use say that, "provided that the following is included on all
> reproductions" (IESO's notice, quoted under "Licences and IESO content"), "you are granted a limited, non-exclusive,
> non-sublicensable, non-transferrable licence to use and reproduce the Content". Download the reports yourself from
> IESO's public reports site and import them with `chatlmp ieso import --files <folder>`.

## Status

**IESO is neither matched nor verified.** The package `chatlmp-ieso` (`uv sync --package chatlmp-ieso`) ships IESO's
market rules (dated, cited parameters), the readers for IESO's published report formats, readers that place IESO's
generators and load from your own reports, the market's agent commands and its UI sections, and it registers IESO's two
cases from the separate data release ([Market data](data.md)):

- `ieso-osm`: Ontario in full, its neighbours' bulk system as a physical ring, the rest of the Eastern network reduced
  to DC equivalents; for DC studies.
- `ieso-ac-osm`: Ontario in full with physical branches only, its ties held at the Eastern core's DC flows. An AC solve
  does not converge on it yet.

The data release is published as release `2026.12.01`
([release page](https://github.com/leonhong18/chatlmp/releases/tag/2026.12.01)): `chatlmp markets fetch ieso`
downloads the pinned asset, checks its SHA-256 against the pin and unpacks both cases into `<data>/markets/ieso/`;
each case's notice then carries the verification packed with the asset, its label ("not matched") and what blocks it.
`chatlmp markets fetch east` and `chatlmp markets fetch ieso` install the two assets the checks below need. A copy of
an asset file on your own disk can be fetched as a mirror, checked against the same pin, never against the mirror
alone: `chatlmp markets fetch ieso --url file:///path/to/chatlmp-network-ieso-2026.12.01.tar.gz`
([Market data](data.md), "Fetching it"). The local path, the alternative to a fetch, is `chatlmp markets build ieso
--source <GeoPackage> --inputs <east.yaml>`, and `chatlmp markets build east …` for the whole Eastern network the
verifier measures. [Market data](data.md), "Building it yourself", lists the inputs and what the GeoPackage must hold:
it is made by Open Infrastructure Map's processing of an OpenStreetMap extract, which this repository does not include,
so a public `.osm.pbf` alone is not enough. Until a case is in place, the two cases are listed as not available, with
that reason.

Every result on these cases carries the notice "Approximate public reconstruction of the IESO transmission network from
OpenStreetMap (ODbL): its lines, stations and power plants, with a placeholder load; EIA and Census data decide only
which area each station on the US side is in. Not IESO's model and not endorsed by IESO; not for operational, planning,
investment or trading decisions." It ends with the verification line every market's cases share: the label, the
checks that block it, that the verifier cannot match IESO (as above), and what the label means and does not mean, from
your own run of `chatlmp markets verify` when there is one (the line then says it is your own local run, with its date,
hour and inputs, not the published verification), else from the `verification.json` the asset carries (this file,
which the release packs only when it was measured on the very build packed); with neither, "Verification: not
measured." Both IESO cases quote the same line.

**Measuring it yourself.** The file's `reproduce` entry is the command that gives these figures again:

```
chatlmp markets verify --market ieso --case <case> --ac-case <ac-case> --network-checks <network-checks> \
  --scope all --hour 2026-10-10T20:00Z --eia860 eia8602025.zip --eia861 f8612025.zip \
  --eia930 EIA930_BALANCE_2025_Jan_Jun.csv --eia930 EIA930_BALANCE_2025_Jul_Dec.csv \
  --eia930 EIA930_BALANCE_2026_Jan_Jun.csv --eia930 EIA930_BALANCE_2026_Jul_Dec.csv \
  --counties 2024_Gaz_counties_national.zip --population co-est2024-alldata.csv \
  --pudl out_ferc1__yearly_transmission_lines_sched422.parquet
```

- `<case>` is the whole Eastern network, `east-osm`, from the `east` asset (`<data>/markets/east/cases/east`); its
  content must hash to the file's `case.fingerprint`. `<ac-case>` is `ieso-ac-osm`, from the `ieso` asset
  (`<data>/markets/ieso/cases/ieso-ac`). `<network-checks>` is the network build's N1-N4 report, which the `east` asset
  carries (`<data>/markets/east/network-checks/ieso.json`). With both assets in place, these three flags can be left
  out: verify finds `east-osm`, `ieso-ac-osm` and the report there by default. For a build of your own whose report
  is elsewhere, `python -m chatlmp_markets.network.checks --east <East build folder> --out <folder>` writes it
  ([Market data](data.md), "Checking a case"), and `chatlmp markets verify --market ieso --network-checks <that folder>`
  reads it.
- The input files, by the names the file gives them (their sha256 under its `inputs`): EIA-860 and EIA-861 for 2025,
  EIA-930's six-month BALANCE files for 2025 and 2026 (EIA revises them, so a later download can give other figures),
  the Census Bureau's 2024 county gazetteer and its Vintage 2024 county population estimates, and the FERC Form 1
  transmission-line table of Catalyst Cooperative's PUDL (CC-BY-4.0). Each also has a default place under your data
  folder (`chatlmp markets verify --help` names them; `--eia860` and the like point elsewhere). They place generators
  and load in the network's US areas only, and rate only lines inside them, so they set IESO's S1, S2 and S3 through
  the rest of the network. Without `--hour`, verify takes the latest 20:00 UTC the BALANCE files hold, so its figures
  are not this page's.
- It writes `<data>/markets/verification/ieso.json` (or `--out`), outside every asset (a fetch replaces an asset's
  folder), where both cases' notices read it, as your own local run. Without a network-check report, N1 to N4 are not
  measured. The EIA-860 and EIA-861 readers need `openpyxl`, which the shared layer installs with it, so an IESO-only
  install (`uv sync --package chatlmp-ieso`) has it. P1, the price comparison, runs only on your machine from your own
  files, and the verifier solves one hour per run, so P1 cannot pass yet and no case can be verified by it.

Every check below is quoted from `markets/ieso/verification.json`: measured and passing, measured and failing, or not
measured. The names and bars are the shared verifier's own (`chatlmp_markets.verify.schema`, `CHECKS` and `BARS`).
What was measured: the whole Eastern network, `east-osm` (the network `ieso-osm` is cut from; the file's `case.id` is
its build's own id, `ei-core`), judging IESO's area, at the hour the file records (`hour`: the hour ending 2026-10-10
20:00 UTC), on a copy with EIA-860's operable units placed on buses and EIA-930's demand for that hour as the load of
each US area both give a layer for (332,892 MW in all). The other areas, IESO among them (with AEC, MHEB, NBSO, NSPI,
SIKE, SPC and the stations no area claims), keep the network's own injections: OpenStreetMap's plants (53,614 MW in
service) and its placeholder load, 28,890 MW in all, a share of plant capacity, not a measured demand. One DC-OPF and a
DC power flow at its dispatch; S2 on `ieso-ac-osm` rebuilt at those injections; N1 to N4 from the network build's own
report, tied to the case measured (`east-osm`) by its `case.npz` checksum. S1 and S3 are one solve of the whole Eastern
network, shared by every Eastern market: their status is the whole network's, and each result gives IESO's own area
beside it (the branches with an end in IESO's area). S1 judges physical branches only: on a slice, its equivalent
branches are counted and left out of the angle rule; the whole network measured here has none.

Line ratings, as the file states its method (`ratings.method`): "each in-service overhead line with both ends in an
area EIA-930 reports as a balancing authority (US areas only: no Canadian or Mexican area is one) takes a FERC Form 1
class rating: the circuit-mile median of its voltage class, from the latest Form 1 report since 2020, of the utility
with the largest EIA-861 retail sales (each utility's sales spread by county population) in the US county whose
centroid is nearest the line's midpoint, where that utility files Form 1 under a matching name and reports lines of
that class; every other line, and every line in any other area, keeps the case's own rating (for a built network, the
typical rating of its voltage class)". No Ontario line takes a Form 1 rating (0% of IESO's line km); 33% of the
network's line km does, and the 11% outside the US areas, Ontario's included, keeps its own rating.

N2's yardstick is the one figure Hydro One publishes for its transmission lines in Ontario, in circuit-km: Hydro One
Limited, Management's Discussion and Analysis for the years ended December 31, 2023 and 2022 (year-end 2023,
information as of February 12, 2024; [Hydro One's report](https://www.hydroone.com/investorrelations/Reports/2023%20YE%20HOL%20MDA.pdf)).
It counts Hydro One's lines only, not other Ontario transmitters'.

| Check | Bar | Result |
|---|---|---|
| N1 Topology against OpenStreetMap | circuit-km per kV class within the footprint >= 0.90 of raw OpenStreetMap | **passes**: 1.011 of OpenStreetMap's circuit-km in the footprint, all classes together |
| N2 Against an official circuit-km total | circuit-km >= 0.85 of the published figure, where one exists | **passes**: 0.977 of the circuit-km Hydro One publishes (its 2023 annual report, above) |
| N3 EIA-930 neighbour pairs present | EIA-930 neighbour pairs present >= 90% (US); every published pair accounted for | not measured (a US-only bar): EIA-930 covers US balancing authorities only: the pairs IESO's US neighbours report (IESO/MISO, IESO/NYISO) are both present, and its Canadian ties have no EIA-930 pair, for as long as EIA-930 is the source |
| N4 Area evidence | reported, no bar | reported: 0.578 of the market's stations placed by OpenStreetMap operator tags, EIA records or a curated placement |
| G1 EIA-860 generators placed on buses | operable EIA-860 nameplate in the footprint placed on buses >= 95% by MW, and per fuel >= 90% | not measured: EIA-860 does not cover Ontario; the check needs IESO's own public generator reports (read by `chatlmp_ieso.fleet`), which are not an input of the verifier yet |
| L1 Load equals EIA-930 demand | hourly load equals EIA-930 demand, allocated to buses by EIA-861 sales (method reported) | not measured: EIA-861 and EIA-930 do not cover Ontario; the check needs IESO's own public demand reports (read by `chatlmp_ieso.load`), which are not an input of the verifier yet |
| L2 Net interchange against EIA-930 | net interchange within 10% of EIA-930's for the chosen hour, or within 1% of the area's EIA-930 demand where that is larger, after DC-OPF | not measured: EIA-930 does not cover Ontario, so there is no published interchange to compare with |
| S1 DC power flow | the case solves: one island over all buses; generation minus load before the reference absorbs anything within 1 MW at the DC-OPF dispatch; every in-service branch's DC angle difference at most 30 degrees | **fails** on the shared Eastern solve: 7 branches over 30° (the largest 58.4°), none of them with an end in IESO's area (the largest angle there 22.8°); 1 island, generation equal to load before the reference bus |
| S2 AC power flow | converges at the matched injections, voltages 0.9-1.1 p.u. | **fails**: does not converge, with or without synthetic reactive compensation (1,883 MVAr at 538 buses) on `ieso-ac-osm` |
| S3 DC-OPF on fuel-based costs | optimal on fuel-based costs with no branch limit relaxed; binding constraints reported | **fails** on the shared Eastern solve: optimal only with 194 branch limits relaxed (14,693 MW over them in total), none of them on a branch with an end in IESO's area |
| P1 Model prices against published prices (local only) | at least 24 hours compared, on the user's machine from user-supplied files: hub or zone price correlation >= 0.70 and congestion-sign agreement >= 0.70 | not measured: local only, from your own price files, never published; the verifier solves one hour per run, so it cannot pass yet |

"Matched" needs N1, N2, N3, G1, L1, L2 and S1 (N4 is reported, never a bar); "verified" adds S2, S3 and P1. Matched
means the case is consistent with the public data it was built from; it does not mean its topology, impedances,
ratings, flows or prices match IESO's. What the verifier states about the checks that cannot fail: where L1 is
measured its total passes by construction (the area's load is set to EIA-930's demand for the hour; how much of
EIA-861's sales the allocation placed is the part that can fall short), and for IESO it is not measured. S1 does not
pass by construction: its balance and one island hold by how the case and the DC-OPF are built, but its capacity and
angle parts can fail. N1 to N4 come from the network build, which marks none of them as by construction.

## Generators and load

The released cases carry OpenStreetMap's plants and a placeholder load; no IESO file feeds them. On your machine,
generators can be placed on them from IESO's public Generator Output and Capability report
(`PUB_GenOutputCapability_YYYYMMDD.xml`, daily), and load from IESO's hourly Ontario demand report (`PUB_Demand.csv`
and `PUB_Demand_YYYY.csv`, one file per year, the unstamped file being the current year) and its hourly demand by IESO
zone (`PUB_DemandZonal.csv` and `PUB_DemandZonal_YYYY.csv`). Both are read from your own downloaded files; none of them
ships with the package.

`chatlmp_ieso.fleet` reads the generator report and places each unit on the network's generators by name and fuel,
with a generic rule documented in the module (no list of IESO names ships); a unit's size is the day's largest hourly
available capacity. `chatlmp_ieso.load` reads the demand reports (hours are Eastern Standard Time, hour-ending 1 to 24
all year) and puts an hour's Ontario Demand on the buses: by IESO zone when the buses carry zone labels, otherwise in
proportion to the case's own bus loads, and checks that the buses carry the published total.

Neither check has run on the released network, and the shared verifier does not run them yet. When they were run on
an earlier build, G1 failed (that network kept bus names but not plant names, so the name rule found few units to
place) and L1's allocation bar was not met (the total balanced, but on the network's placeholder shares, since its buses
carry no IESO zone). No figure from that run is published.

## What the package gives today

`chatlmp-ieso` is a market package of Chat LMP built on the shared market layer `chatlmp-markets`. It holds IESO's
rules, not IESO's data: every value is a dated parameter cited to the IESO Market Rules or Market Manuals, and the only
IESO data it reads is the files you download yourself.

**Its own ops** (CLI `chatlmp ieso …`; over MCP `ieso_…`):

| Op | What it answers |
|---|---|
| `ieso.import` | copies IESO reports you downloaded into your files folder, file by file: `imported`, `unchanged` or `refused` with the reason |
| `ieso.interties` | the day-ahead intertie LMP split into reference, loss, internal congestion, external congestion and NISL, the intertie congestion price and the scheduling limits, per intertie zone of your files |
| `ieso.oemp` | the day-ahead Ontario Zonal Price, the Ontario Electricity Market Price (with an LFDA you give) and the all-in cost by line, with the Global Adjustment labelled out of market |

**The generic market ops it feeds** (`chatlmp markets … --market ieso`): `decompose` (LMP = reference + loss +
congestion, per location), `constraints` (binding constraints and shadow prices), `losses`, `sf`, `backcast` (E0 exact
decomposition of published prices, E1 congestion and loss from fitted factors on held-out hours, E2 a fundamental model
of the reference price that is never a re-clear), `params` (every dated parameter with its citation), `list` and
`guide`. `markets nodes` answers once you build a node registry on your machine from your own files.

**Markets-view sections** (a UI extension listed after the shared layer's): price components, intertie zones and the
load price under Prices, penalty-priced constraints under Constraints, requirements by location set under Reserves, the
rung table under Scoreboard, and the files folder and IESO's terms; every card ends with IESO's notice. They are
typechecked and rendered without a browser in the tests, and have not been checked in a browser.

**Parameter tables:** price limits and caps, penalty prices by run, operating-reserve demand curves, reserves and their
cascade, losses and the reference bus, aggregate pricing rules, interchange (radial intertie zones and the NISL), market
power mitigation, settlement and the Global Adjustment, virtual transactions, the process timeline, and the data-access
rules (what IESO publishes and when).

## Supplying your own files

1. Download the reports you need yourself from IESO's public reports site, https://reports-public.ieso.ca/public/ (plain
   files, no key, no login). Keep each file as IESO names it, for example `PUB_DAHourlyEnergyLMP_20261106.csv`. The site
   keeps each report online only for a limited time (IESO's Data Directory lists the periods), so download what you
   need while it is there.
2. Import them:

   ```
   chatlmp ieso import --files ~/Downloads/ieso/
   chatlmp doctor
   ```

   The files go into `$CHATLMP_IESO_FILES`, else `ieso/files` under your Chat LMP data folder (`$CHATLMP_DATA`), next
   to the package's other own data (`ieso/backcast`, `ieso/nodes`) and never inside `markets/ieso`, which a fetch of the
   release would replace whole. Only IESO report names the package recognises are accepted, each checked against its
   report's format. IESO rewrites a few files in place (such as the yearly demand files), so a later download of a name
   already there takes the name and is the one read; the earlier file is kept beside it as `<stem>__<sha12>.<ext>`,
   never lost. Nothing is sent anywhere. There is no `chatlmp markets import` command yet; `chatlmp ieso import
   --files` is the one that works.
3. Run the ops. Every result that shows IESO report content carries IESO's notice (`attribution` on the `ieso.*` ops,
   and in `market_notes` on the `markets.*` ops): keep it on anything you reproduce.

The files stay on your machine.

## Licences and IESO content

The package's code is under the Apache License 2.0. IESO content in it is not: the parameter tables, their key list
and the source list restate and quote IESO's Market Rules, Market Manuals and other IESO documents. IESO's Terms of Use
grant "a limited, non-exclusive, non-sublicensable, non-transferrable licence to use and reproduce the Content",
provided its notice is included on all reproductions, so that content is not sublicensable and the Apache-2.0 grant
does not extend to it. Every table carries the notice in its header, `chatlmp markets params --market ieso` carries it
in `market_notes`, and the package's `NOTICE` says the same. IESO's notice, the one text this page and the package
use:

Copyright © 2004-2026 Independent Electricity System Operator, all rights reserved. This information is subject to the
Terms of Use set out in the IESO’s website (www.ieso.ca)

Network data © OpenStreetMap contributors, available under the Open Database License (ODbL) 1.0. The verification
figures above also rest on data from the U.S. Energy Information Administration (EIA-860, EIA-861, EIA-930) and the
U.S. Census Bureau (public domain), placed on a copy in the network's US areas, and on line ratings derived from FERC
Form 1 data via Catalyst Cooperative's Public Utility Data Liberation project (PUDL), CC-BY-4.0
(https://creativecommons.org/licenses/by/4.0/), on lines inside the US areas only. Market cases are approximate public
reconstructions; do not use them for operational, planning, investment or trading decisions.

## What is not included

- The network cases' files (the data release, `2026.12.01`: `chatlmp markets fetch ieso`).
- No IESO report file ships, and no value read from one is in the package's code, tables, tests or this page, except
  the report format the readers parse: file and report names, column names, the `.REFERENCE:LMP` suffix that marks the
  reference row (found by that suffix, never by a station's name) and the fixed `ONTARIO_ZONAL_PRICE` label.
- No price, constraint, pricing-node or intertie-zone list, limit or registry derived from IESO files.
- Any automated download from IESO's site, and IESO's credentialed Reports API.
- IESO's own network model, which is not public and must never be requested.
- Offers and bids, which IESO never publishes: replaying the day-ahead market is impossible, and no masked offer is ever
  attributed to a unit or a location.
