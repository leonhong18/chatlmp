# CAISO (California ISO, WEIM and EDAM)

> **What this case is.** A reconstruction of the transmission network around the CAISO balancing area (CISO) from
> OpenStreetMap (extract of 2026-10-08), with OpenStreetMap's plants as its generators and a placeholder load. No
> EIA-860 generator and no EIA-930 load is placed on it: of the Chat LMP market cases, only ERCOT's places EIA data.
> Because the load is a placeholder, a DC power flow on it can overload many branches; that is expected, and its flows
> and prices show the method, not the grid. It is not CAISO's model and is not endorsed by CAISO. The package's market
> rules cover CAISO, the WEIM and the EDAM; the network checks below judge the CISO balancing area only.
>
> **Verification** (`markets/caiso/verification.json`, measured on 2026-12-01 by the shared verifier on the network
> build of 2026-11-30, the CISO balancing area only): **CAISO is not matched and not verified.** It fails N3 (9 of 11
> EIA-930 pairs), L2 (net interchange), S1 (DC power flow, on the Western solve it shares), S2 (AC power flow) and S3
> (DC-OPF, on the same shared solve); N2 (an official circuit-km total) and P1 (prices) are not measured. It passes N1
> (0.966 of OpenStreetMap's route-km), G1 (0.965 of EIA-860 nameplate placed) and L1 (by construction). The figures
> describe the whole Western network (`west-osm`) with EIA-860's generators and EIA-930's demand for the hour ending
> 2026-10-10 20:00 UTC placed on a copy, not the case as it ships. Matched means the case is consistent with the public
> data it was built from (OpenStreetMap's lines, EIA's generators, EIA-930's load and interchange). It does not mean its
> topology, impedances, ratings, flows or prices match CAISO's. Verified adds a solved AC case, a DC-OPF with no limit
> relaxed and published prices matched over at least 24 hours, which only runs on your machine: it is a local-only
> label, never published.
>
> **Known gaps:**
> - L2: with EIA's fleet and load in place, the model's net export is 4548 MW where EIA-930 reports -4738 MW, an
>   import, a gap of 32.6% of CISO's demand.
> - N3: the BPAT/CISO and CISO/SRP pairs EIA-930 reports have no tie in the model.
> - S1: the shared Western solve has 11 branches with a DC angle difference over 30°, none of them with an end in
>   CISO's area. S3: its DC-OPF relaxes 107 branch limits, 17 of them on branches with an end in CISO's area.
> - S2: AC does not converge on `caiso-ac-osm`, with or without synthetic reactive compensation.
> - N2: no official CAISO circuit-km total is on hand, so N2 is not measured and blocks matched.
> - The shipped cases' generators are OpenStreetMap plants and their load is a placeholder.
>
> **Your own CAISO files:** CAISO's terms say "No material … may be copied, reproduced, republished … except (i) as
> authorized in these Terms of Use", and those terms authorize use: the materials "may be used by you provided that you
> keep intact all copyright, trademark and other proprietary notices and that you credit the California ISO"; its API
> terms add "You may not use or access the CAISO API … for … benchmarking or competitive purposes". Download the files
> yourself from CAISO's public OASIS site and import them with `chatlmp caiso import --files <folder>`. CAISO content
> you import or show must credit the California ISO.

## Status

**CAISO is neither matched nor verified.** The package `chatlmp-caiso` (`uv sync --package chatlmp-caiso`) ships
CAISO's market rules (dated, cited parameters), the readers for OASIS's published file layouts, the market's agent
commands and its UI sections, and it registers CAISO's two cases from a separate data release
([Market data](data.md)):

- `caiso-osm`: the network around the CISO balancing area in full, its neighbours' bulk system as a physical ring, the
  rest of the Western network reduced to DC equivalents; for DC studies.
- `caiso-ac-osm`: the same network with physical branches only, cut at its ties, which are held at the Western core's
  DC flows. AC power flow does not converge on it yet.

**The data release is published** as release `2026.12.01`
([release page](https://github.com/leonhong18/chatlmp/releases/tag/2026.12.01)): `chatlmp markets fetch caiso`
downloads the pinned asset, checks its SHA-256 against the pin and unpacks both cases into `<data>/markets/caiso/`;
each case's notice then carries the verification packed with the asset, its label ("not matched") and what blocks it.
`chatlmp markets fetch west` and `chatlmp markets fetch caiso` install the two assets the checks below need. A copy of
an asset file on your own disk can be fetched as a mirror, checked against the same pin, never against the mirror
alone: `chatlmp markets fetch caiso --url file:///path/to/chatlmp-network-caiso-2026.12.01.tar.gz`
([Market data](data.md), "Fetching it"). The local path, the alternative to a fetch, is `chatlmp markets build caiso
--source <GeoPackage> --inputs <west.yaml>`, and `chatlmp markets build west …` for the whole West network the
verifier measures. [Market data](data.md), "Building it
yourself", lists the inputs and what the GeoPackage must hold: it is made by Open Infrastructure Map's processing of an
OpenStreetMap extract, which this repository does not include, so a public `.osm.pbf` alone is not enough.

Every case and every result on it carries its notice: "Approximate public reconstruction of the CAISO transmission
network from OpenStreetMap (ODbL): its lines, stations and power plants, with a placeholder load; EIA and Census data
decide only which area each station is in. Not CAISO's model and not endorsed by CAISO; not for operational, planning,
investment or trading decisions." It ends with the verification line every market's cases share: the label, the
checks that block it, and what the label means and does not mean (as above), from your own run of `chatlmp markets
verify` when there is one (the line then says it is your own local run, with its date, hour and inputs, not the
published verification), else from the `verification.json` the asset carries (this file, which the release packs only
when it was measured on the very build packed); with neither, "Verification: not measured." Both CAISO cases quote the
same line.

**Measuring it yourself.** The file's `reproduce` entry is the command that gives these figures again:

```
chatlmp markets verify --market caiso --case <case> --ac-case <ac-case> --network-checks <network-checks> \
  --scope all --hour 2026-10-10T20:00Z --eia860 eia8602025.zip --eia861 f8612025.zip \
  --eia930 EIA930_BALANCE_2025_Jan_Jun.csv --eia930 EIA930_BALANCE_2025_Jul_Dec.csv \
  --eia930 EIA930_BALANCE_2026_Jan_Jun.csv --eia930 EIA930_BALANCE_2026_Jul_Dec.csv \
  --counties 2024_Gaz_counties_national.zip --population co-est2024-alldata.csv \
  --pudl out_ferc1__yearly_transmission_lines_sched422.parquet
```

- `<case>` is the whole Western network, `west-osm`, from the `west` asset (`<data>/markets/west/cases/west`); its
  content must hash to the file's `case.fingerprint`. `<ac-case>` is `caiso-ac-osm`, from the `caiso` asset
  (`<data>/markets/caiso/cases/caiso-ac`). `<network-checks>` is the network build's N1-N4 report, which the `west`
  asset carries (`<data>/markets/west/network-checks/caiso.json`); for a build of your own, `python -m
  chatlmp_markets.network.checks --west <West build folder> --out <folder>` writes it ([Market data](data.md),
  "Checking a case"). With both assets in place, these three flags can be left out: verify finds `west-osm`,
  `caiso-ac-osm` and the report there by default, so `chatlmp markets verify --market caiso --hour 2026-10-10T20:00Z`
  measures the same network.
- The input files, by the names the file gives them (their sha256 under its `inputs`): EIA-860 and EIA-861 for 2025,
  EIA-930's six-month BALANCE files for 2025 and 2026 (EIA revises them, so a later download can give other figures),
  the Census Bureau's 2024 county gazetteer and its Vintage 2024 county population estimates, and the FERC Form 1
  transmission-line table of Catalyst Cooperative's PUDL (CC-BY-4.0). Each also has a default place under your data
  folder (`chatlmp markets verify --help` names them; `--eia860` and the like point elsewhere). Without `--hour`,
  verify takes the latest 20:00 UTC the BALANCE files hold; without the population estimates it spreads EIA-861 sales
  by the substations in each county, and without the PUDL table every line keeps the case's own rating, so the figures
  differ.
- It writes `<data>/markets/verification/caiso.json` (or `--out`), outside every asset (a fetch replaces an asset's
  folder), where the cases' notices read it, as your own local run. Without a network-check report, N1 to N4 are not
  measured. On `caiso-ac-osm` itself the interchange check is not measured: its ties are fixed injections at the flows
  of the network it was cut from, so L2 is measured on that network. The EIA-860 reader needs `openpyxl`, which the
  shared layer installs with it, so a CAISO-only install (`uv sync --package chatlmp-caiso`) has it. P1, the price
  comparison, runs only on your machine from your own files, and the verifier solves one hour per run, so P1 cannot
  pass yet and no case can be verified by it.

Every check below is quoted from `markets/caiso/verification.json`: measured and passing, measured and failing, or not
measured. The names and bars are the shared verifier's own (`chatlmp_markets.verify.schema`, `CHECKS` and `BARS`).
What was measured: the whole Western network, `west-osm` (the network `caiso-osm` is cut from; the file's `case.id` is
its build's own id, `osm-west`), judging the CISO balancing area, on a copy with EIA-860's operable units placed on
buses and EIA-930's demand for the hour ending 2026-10-10 20:00 UTC as the load of each area both give a layer for
(87898 MW in all). The other areas ((unassigned), AESO, BCHA, BHBA, CEN, WACM and WAUW) keep the network's own
injections: OpenStreetMap's plants (66952 MW in service) and its placeholder load, 44410 MW, a share of plant capacity,
not a measured demand, a third of the solve's load. One DC-OPF and a DC power flow at its dispatch; S2 on
`caiso-ac-osm` rebuilt at those injections; N1 to N4 from the network build's own report, tied to the case measured
(`west-osm`) by its `case.npz` checksum. S1 and S3 are one solve of the whole Western network: their status is the
whole network's, and each result gives CISO's own area beside it (the branches with an end in CISO's area). S1 judges
physical branches only: on a slice, its equivalent branches (each a stand-in for an eliminated part of the network) are
counted and left out of the angle rule; the whole network measured here has none. The Western build reports route-km
per class, so N1 compares route-km.

Line ratings, as the file states its method (`ratings.method`): "each in-service overhead line with both ends in an
area EIA-930 reports as a balancing authority (US areas only: no Canadian or Mexican area is one) takes a FERC Form 1
class rating: the circuit-mile median of its voltage class, from the latest Form 1 report since 2020, of the utility
with the largest EIA-861 retail sales (each utility's sales spread by county population) in the US county whose
centroid is nearest the line's midpoint, where that utility files Form 1 under a matching name and reports lines of
that class; every other line, and every line in any other area, keeps the case's own rating (for a built network, the
typical rating of its voltage class)". That rated 44% of CISO's line km from Form 1, and 30% of the network's; the 21%
of the network's line km outside the US areas ((unassigned), AESO, BCHA and CEN) keeps its own rating. A line's rating
is that utility's class median, not its owner's own rating.

| Check | Bar | Result |
|---|---|---|
| N1 Topology against OpenStreetMap | circuit-km per kV class within the footprint >= 0.90 of raw OpenStreetMap | **passes**: 0.966 of OpenStreetMap's route-km in the footprint, all classes together |
| N2 Against an official circuit-km total | circuit-km >= 0.85 of the published figure, where one exists | not measured: no official circuit-km figure is on hand, so nothing checks the network's size against a figure from outside OpenStreetMap |
| N3 EIA-930 neighbour pairs present | EIA-930 neighbour pairs present >= 90% (US); every published pair accounted for | **fails**: 9 of 11 EIA-930 pairs present (0.82); missing with no explanation: BPAT/CISO, CISO/SRP |
| N4 Area evidence | reported, no bar | reported: 0.238 of the market's stations placed by OpenStreetMap operator tags, EIA records or a curated placement |
| G1 EIA-860 generators placed on buses | operable EIA-860 nameplate in the footprint placed on buses >= 95% by MW, and per fuel >= 90% | **passes**: 0.965 of EIA-860 operable nameplate in the footprint placed (91081 of 94361 MW); lowest fuel: solar at 0.917 |
| L1 Load equals EIA-930 demand | hourly load equals EIA-930 demand, allocated to buses by EIA-861 sales (method reported) | **passes** **by construction**: 28509 MW, EIA-930's demand for the hour; 0.954 of EIA-861's sales placed on buses |
| L2 Net interchange against EIA-930 | net interchange within 10% of EIA-930's for the chosen hour, or within 1% of the area's EIA-930 demand where that is larger, after DC-OPF | **fails**: net export 4548 MW against EIA-930's -4738 MW (a 9286 MW gap, 32.6% of CISO's 28509 MW demand; the bar allows 474 MW, 10% of the net interchange, the larger of the two) |
| S1 DC power flow | the case solves: one island over all buses; generation minus load before the reference absorbs anything within 1 MW at the DC-OPF dispatch; every in-service branch's DC angle difference at most 30 degrees | **fails** on the shared Western solve: 11 branches over 30° (the largest 69.4°), none of them with an end in CISO's area (the largest angle there 19.9°); 1 island, generation equal to load before the reference bus |
| S2 AC power flow | converges at the matched injections, voltages 0.9-1.1 p.u. | **fails**: does not converge, with or without synthetic reactive compensation (26856 MVAr at 6356 buses) on `caiso-ac-osm` |
| S3 DC-OPF on fuel-based costs | optimal on fuel-based costs with no branch limit relaxed; binding constraints reported | **fails** on the shared Western solve: optimal only with 107 branch limits relaxed (6022 MW over them in total), 17 of them on branches with an end in CISO's area (760 MW) |
| P1 Model prices against published prices (local only) | at least 24 hours compared, on the user's machine from user-supplied files: hub or zone price correlation >= 0.70 and congestion-sign agreement >= 0.70 | not measured: local only, from your own price files, never published |

"Matched" needs N1, N2, N3, G1, L1, L2 and S1 (N4 is reported, never a bar); "verified" adds S2, S3 and P1. What the
verifier states about the checks that cannot fail: L1 passes by construction (the area's load is set to EIA-930's
demand for the hour; how much of EIA-861's sales the allocation placed is the part that can fall short). An N2 with no
official figure is not measured, and that blocks matched. S1 does not pass by construction: its balance and one island
hold by how the case and the DC-OPF are built, but its capacity and angle parts can fail. N1 to N4 come from the network
build, which marks none of them as by construction and says what each cannot see: N1, for one, compares the network
with the OpenStreetMap it was built from, a floor, not an outside yardstick.

## What the package gives today

`chatlmp-caiso` holds CAISO's rules, not CAISO's data: every value is a dated parameter cited to the CAISO tariff, a
business practice manual, the OASIS Interface Specification, the Western Energy Markets pages or CAISO's terms, and the
only CAISO data it reads is the files you download yourself.

**Its own ops** (CLI `chatlmp caiso …`; over MCP `caiso_…`):

| Op | What it answers |
|---|---|
| `caiso.files` | which OASIS reports are in your files folder (files, days, first and last day per product), CAISO's terms and the credit line |
| `caiso.import` | copies OASIS files you downloaded into your files folder, file by file: `imported`, `unchanged` or `refused` with the reason |
| `caiso.footprint` | which balancing authority areas are in the WEIM and the EDAM on a day, the processes each clears in and its entry dates, from the dated tables (and from your newest `ATL_APNODE` file, when you imported one) |
| `caiso.ghg` | the greenhouse-gas price component per BAA and location over days, which GHG areas were active, and any value that breaks the dated rule |
| `caiso.ir` | imbalance reserve (IRU, IRD) and reliability capacity (RCU, RCD) prices per EDAM BAA, with their parts and the parameters in force |

Every `caiso.*` result carries the credit "Source: California ISO (OASIS)" at its top level (`credit`, shown in table
output too) and in its provenance.

**The generic market ops it feeds** (`chatlmp markets … --market caiso`): `decompose` (the four-part price identity
LMP = MCE + MCC + MCL + MGHG, per location), `constraints` (binding constraints with penalty-priced flags), `losses`,
`sf`, `backcast` (the ladder E0 to E2: E0 is a reading check of published files, E1 and E2 are report-only), `params`
(every dated parameter with its citation), `list` and `guide`. `markets nodes` answers once you build a node registry on
your machine from your own files. Their results carry CAISO's terms and credit in `market_notes`.

**Markets-view sections** (a UI extension listed after the shared layer's): the component map by BAA, the constraints
with penalty-priced flags, imbalance reserves and the GHG component, the scoreboard by rung, and your files with CAISO's
terms. Each card that shows OASIS figures carries the credit visibly. They are typechecked and rendered by the tests
without a browser; they have not been checked in a browser. To show them, start the studio from the repository root
with both extensions, the shared one first:

```
CHATLMP_UI_EXT=markets/common/frontend-ext:markets/caiso/frontend-ext scripts/dev
```

**Parameter tables:** caps and floors, scarcity and flexible-ramp demand curves, reserves and their cascade, penalty
prices by run and regime, losses and the distributed-load reference, GHG areas, aggregate pricing rules, interchange,
market power mitigation, settlement, the process timeline, the WEIM and EDAM footprint by date, and the data-access rules
(public-bid lag, CAISO's terms). The file-format facts the readers need (component names, decimals, error codes, hour
labels) are constants in the readers, checked against your own files when they are read.

## Your own CAISO files

The package never downloads anything from OASIS or calls any CAISO API. You download the reports you want from CAISO's
public OASIS site (oasis.caiso.com), under CAISO's terms, in CSV format, keeping each zip as OASIS names it, and file
them on your own machine:

```
chatlmp caiso import --files ~/Downloads/oasis
chatlmp caiso files
```

Files are copied into your data folder (`$CHATLMP_CAISO_FILES`, else `<data>/caiso/files`), sorted by product and day;
nothing leaves your machine, and nothing read from them is ever part of a published case or figure. `--files` takes a
file or a folder and repeats. Only OASIS file names the package recognises are accepted, one operating day per file; a
different file with the name of one already there is refused, never overwritten. Everything the package keeps (your
files, back-cast results, node registries) lives under `<data>/caiso/`, outside the release's folder, which a fetch or
build of the asset replaces whole. There is no `chatlmp markets import` command yet;
`chatlmp caiso import --files` is the one that works.

Keep the credit "Source: California ISO (OASIS)" on anything you show or share from OASIS content, and follow CAISO's
terms for what you may copy or republish. No CAISO price-comparison figure is published with Chat LMP: CAISO's API terms
bar benchmarking and competitive use, and its terms allow no republishing except as authorized.

## What is not included

- The network case files: they come with the data release (`2026.12.01`, `chatlmp markets fetch caiso`), not with the
  package.
- Any CAISO data file: no OASIS download ships, and no figure computed on one is published (no prices, constraints,
  bids, node or hub lists, registries or results from real OASIS days). What the package keeps from CAISO is public:
  rule parameters restated, with citations and short quotes, from its tariff, business practice manuals and the OASIS
  Interface Specification (credited in the package's `NOTICE`), the published file format its readers check, and the
  public balancing-area codes.
- Any automated download from OASIS or a CAISO API.
- CAISO's own network model, which is CEII and must never be requested.
- Any attribution of a masked offer to a unit or a location.

## Licences and attribution

Network and plant data © OpenStreetMap contributors, available under the Open Database License (ODbL) 1.0; the built
network files are themselves offered under the ODbL. The market footprints come from EIA-861 service territories (U.S.
Energy Information Administration) on Census county data (U.S. Census Bureau), both public domain; no EIA generator,
load or interchange data is placed on the shipped cases. The verification figures above also rest on EIA-860, EIA-861
and EIA-930 and the Census Bureau's county population estimates placed on a copy, and on line ratings derived from FERC
Form 1 data via Catalyst Cooperative's Public Utility Data Liberation project (PUDL), CC-BY-4.0
(https://creativecommons.org/licenses/by/4.0/). CAISO price and node files are never included: you download them
yourself under CAISO's terms, and the tool reads them on your machine; CAISO content you show must credit the
California ISO.

Market cases are approximate public reconstructions. Results will differ from CAISO's own studies and from published
prices. Do not use them for operational, planning, investment or trading decisions.
