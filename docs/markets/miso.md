# MISO

> **What this case is.** A reconstruction of MISO's transmission network from OpenStreetMap: OpenStreetMap's lines and
> stations, with OpenStreetMap's power plants as its generators and a placeholder load (a share of plant capacity
> spread over the stations of the whole Eastern Interconnection). Which area each station is in is inferred from
> OpenStreetMap operator tags, EIA-860 plants near the station and market footprints drawn from EIA-861 service
> territories over the Census county gazetteer; EIA-930's neighbour pairs only check the build's ties. No EIA
> generator, capacity or load value is placed on the case. It is not MISO's model and is not endorsed by MISO. Because
> the placeholder load is sized to the whole interconnection, a DC power flow on these cases shows many branches over
> their ratings: that is expected, and says nothing about MISO's grid.
>
> **Verification** (`markets/miso/verification.json`, measured on 2026-12-01 by the shared verifier on the network
> build of 2026-11-30): **MISO is not matched and not verified**, and it can never be price-verified. It fails L2 (net
> interchange), S1 (DC power flow, on the Eastern solve it shares), S2 (AC power flow) and S3 (DC-OPF, on the same
> shared solve); N2 (an official circuit-km total) is not measured, and P1 (prices) is never offered under MISO's
> terms. It passes N1 (0.988 of OpenStreetMap's circuit-km), N3 (9 of 10 EIA-930 pairs, by construction: only because
> its one miss has a written explanation), G1 (0.996 of EIA-860 nameplate placed) and L1 (by construction). The figures
> describe the whole Eastern network (`east-osm`) with EIA-860's generators and EIA-930's demand for the hour ending
> 2026-10-10 20:00 UTC placed on a copy, not the case as it ships. Matched means the case is consistent with the public
> data it was built from (OpenStreetMap's lines, EIA's generators, EIA-930's load and interchange). It does not mean its
> topology, impedances, ratings, flows or prices match MISO's.
>
> **Known gaps:**
> - L2: with EIA's fleet and load in place, the model's net export is -760 MW where EIA-930 reports 138 MW, a gap of
>   1.2% of MISO's demand.
> - S1: the shared Eastern solve has 7 branches with a DC angle difference over 30°, none of them with an end in MISO's
>   area. S3: its DC-OPF relaxes 194 branch limits, 50 of them on branches with an end in MISO's area.
> - S2: AC does not converge on `miso-ac-osm`, with or without synthetic reactive compensation.
> - N2: no official MISO circuit-km total is on hand.
> - The shipped case's own generators are OpenStreetMap plants and its load a placeholder. Manitoba is cut from the MISO
>   slice on purpose; MISO's pricing nodes are not placed on the network.
>
> **Your own MISO files:** MISO's terms forbid using "any automated means, including … agents, robots, scripts, or
> spiders" and say you are "not permitted to … create derivative works of, distribute" its content. Save the files
> by hand from MISO's public site and file them with `chatlmp miso import --files <folder>`.

## Status

**MISO is not matched and not verified, and it cannot be price-verified.** "Matched" means the case is consistent with
the public data it was built from (OpenStreetMap's lines, EIA's generators, EIA-930's load and interchange) and that it
solves; it does not mean its topology, impedances, ratings, flows or prices match MISO's. MISO's terms forbid
derivative works, so no comparison of model prices with MISO's published prices (check P1) is offered for MISO: the
most MISO can be is "matched", never "verified" (matched, not price-verified).

The package `chatlmp-miso` (`uv sync --package chatlmp-miso`) ships MISO's market rules (dated, cited parameters), a
reader for each MISO report whose layout a MISO Readers' Guide documents, a generic reader for the other reports
(driven by a column mapping you supply; see below), the market's agent commands and its UI sections. It registers
MISO's two cases from the separate data release ([Market data](data.md)):

- `miso-osm`: MISO in full, its neighbours' bulk system as a physical ring, the rest of the Eastern network reduced to
  DC equivalents; for DC studies.
- `miso-ac-osm`: MISO in full with physical branches only, its ties held at the Eastern core's DC flows. Physical
  branches only; AC does not converge on it yet.

**The data release is published** as release `2026.12.01`
([release page](https://github.com/leonhong18/chatlmp/releases/tag/2026.12.01)): `chatlmp markets fetch miso`
downloads the pinned asset, checks its SHA-256 against the pin and unpacks both cases into `<data>/markets/miso/`;
each case's notice then carries the verification packed with the asset, its label ("not matched") and what blocks it.
The release holds only the OpenStreetMap-built network, never a file from MISO, and nothing is downloaded from MISO.
The checks below also need the whole Eastern network, `east-osm`, from the `east` asset (`chatlmp markets fetch
east`). A local build (`chatlmp markets build east` and `chatlmp markets build miso`) is the alternative, but it needs
an OpenStreetMap power GeoPackage with columns this repository cannot produce from public OpenStreetMap data alone
([Market data](data.md)). A copy of an asset file on your own disk can be fetched as a mirror: `chatlmp markets fetch
miso --url file:///path/to/chatlmp-network-miso-2026.12.01.tar.gz` checks it against the same pin
([Market data](data.md), "Fetching it").

Every check below is quoted from `markets/miso/verification.json`: measured and passing, measured and failing, or not
measured, with the verifier's own bar; a check marked "by construction" passes by the way the case or the check is
built, whatever the grid is like. "Matched" needs N1, N2, N3, G1, L1, L2 and S1 to pass (N4 is reported, never a bar).

What was measured: the whole Eastern network, `east-osm` (the network `miso-osm` is cut from; the file's `case.id` is
its build's own id, `ei-core`), on a copy with EIA-860's operable units placed on buses and EIA-930's demand for the
hour ending 2026-10-10 20:00 UTC as the load of each area both give a layer for (332,892 MW in all). The other areas
(AEC, IESO, MHEB, NBSO, NSPI, SIKE, SPC and the stations no area claims) keep the network's own injections:
OpenStreetMap's plants (53,614 MW in service) and its placeholder load, 28,890 MW, a share of plant capacity, not a
measured demand. One DC-OPF and a DC power flow at its dispatch; S2 on `miso-ac-osm` rebuilt at those injections; N1
to N4 from the network build's own report, tied to the case measured (`east-osm`) by its `case.npz` checksum. S1 and S3
are one solve of the whole Eastern network, shared by every Eastern market: their status is the whole network's, and
each result gives MISO's own area beside it (the branches with an end in MISO's area). S1 judges physical branches
only: on a slice, its equivalent branches (each a stand-in for an eliminated part of the network) are counted and left
out of the angle rule; the whole network measured here has none.

Line ratings, as the file states its method (`ratings.method`): "each in-service overhead line with both ends in an
area EIA-930 reports as a balancing authority (US areas only: no Canadian or Mexican area is one) takes a FERC Form 1
class rating: the circuit-mile median of its voltage class, from the latest Form 1 report since 2020, of the utility
with the largest EIA-861 retail sales (each utility's sales spread by county population) in the US county whose
centroid is nearest the line's midpoint, where that utility files Form 1 under a matching name and reports lines of
that class; every other line, and every line in any other area, keeps the case's own rating (for a built network, the
typical rating of its voltage class)". That rated 29% of MISO's line km from Form 1, and 33% of the network's; the 11%
of the network's line km outside the US areas keeps its own rating. A line's rating is that utility's class median,
not its owner's own rating.

| Check | Bar | Result |
|---|---|---|
| N1 Topology against OpenStreetMap | circuit-km per kV class within the footprint >= 0.90 of raw OpenStreetMap (not by construction, but a floor: it compares the network with the OpenStreetMap it was built from, so it cannot see what OpenStreetMap lacks) | **passes**: 0.988 of OpenStreetMap's circuit-km in the footprint, all classes together |
| N2 Against an official circuit-km total | circuit-km >= 0.85 of the published figure, where one exists (where no official figure is on hand, N2 is not measured, and that blocks matched) | not measured: no official circuit-km figure is on hand, so nothing checks the network's size against a figure from outside OpenStreetMap |
| N3 EIA-930 neighbour pairs present | EIA-930 neighbour pairs present >= 90% (US); every published pair accounted for | **passes**, **by construction**: 9 of 10 EIA-930 pairs present (0.90), only because its one miss (MISO/SIKE) has a written explanation, a note written for the build, not a measurement; without it N3 would fail |
| N4 Area evidence | reported, no bar | reported: 0.559 of the market's stations placed by OpenStreetMap operator tags, EIA records or a curated placement |
| G1 EIA-860 generators placed on buses | operable EIA-860 nameplate in the footprint placed on buses >= 95% by MW, and per fuel >= 90% (a unit counts as placed when a bus of the market lies within 25 km of its plant: it measures that the fleet sits near the network, not which bus each unit is connected to) | **passes**: 0.996 of EIA-860 operable nameplate in the footprint placed (211,809 of 212,642 MW); lowest fuel: gas at 0.991 |
| L1 Load equals EIA-930 demand | hourly load equals EIA-930 demand, allocated to buses by EIA-861 sales (method reported) (the total passes by construction: the area's load is set to EIA-930's demand; what can fall short is how much of EIA-861's sales the allocation places) | **passes** **by construction**: 75,176 MW, EIA-930's demand for the hour; 0.961 of EIA-861's sales placed on buses |
| L2 Net interchange against EIA-930 | net interchange within 10% of EIA-930's for the chosen hour, or within 1% of the area's EIA-930 demand where that is larger, after DC-OPF (the gap is also given as a share of the area's EIA-930 demand) | **fails**: net export -760 MW against EIA-930's 138 MW (a 898 MW gap, 1.2% of MISO's 75,176 MW demand; the bar allows 752 MW, 1% of that demand) |
| S1 DC power flow | the case solves: one island over all buses; generation minus load before the reference absorbs anything within 1 MW at the DC-OPF dispatch; every in-service branch's DC angle difference at most 30 degrees (two parts hold by construction, the balance at the DC-OPF's dispatch and one island on a network built as one component; the capacity and angle parts can fail) | **fails** on the shared Eastern solve: 7 branches over 30° (the largest 58.4°), none of them with an end in MISO's area (the largest angle there 28.0°); 1 island, generation equal to load before the reference bus |
| S2 AC power flow | converges at the matched injections, voltages 0.9-1.1 p.u. | **fails**: does not converge, with or without synthetic reactive compensation (24,846 MVAr at 9,645 buses) on `miso-ac-osm` |
| S3 DC-OPF on fuel-based costs | optimal on fuel-based costs with no branch limit relaxed; binding constraints reported | **fails** on the shared Eastern solve: optimal only with 194 branch limits relaxed (14,693 MW over them in total), 50 of them on branches with an end in MISO's area (5,647 MW) |
| P1 Model prices against published prices (local only) | at least 24 hours compared, on the user's machine from user-supplied files: hub or zone price correlation >= 0.70 and congestion-sign agreement >= 0.70 | never: MISO's terms forbid derivative works of its content, so no comparison with MISO's published prices is offered |

**Measuring it yourself.** The file's `reproduce` entry is the command that gives these figures again:

```
chatlmp markets verify --market miso --case <case> --ac-case <ac-case> --network-checks <network-checks> \
  --scope all --hour 2026-10-10T20:00Z --eia860 eia8602025.zip --eia861 f8612025.zip \
  --eia930 EIA930_BALANCE_2025_Jan_Jun.csv --eia930 EIA930_BALANCE_2025_Jul_Dec.csv \
  --eia930 EIA930_BALANCE_2026_Jan_Jun.csv --eia930 EIA930_BALANCE_2026_Jul_Dec.csv \
  --counties 2024_Gaz_counties_national.zip --population co-est2024-alldata.csv \
  --pudl out_ferc1__yearly_transmission_lines_sched422.parquet
```

- `<case>` is the whole Eastern network, `east-osm`, from the `east` asset (`<data>/markets/east/cases/east`); its
  content must hash to the file's `case.fingerprint`. `<ac-case>` is `miso-ac-osm`, from the `miso` asset
  (`<data>/markets/miso/cases/miso-ac`). `<network-checks>` is the network build's N1-N4 report, which the `east` asset
  carries (`<data>/markets/east/network-checks/miso.json`). With both assets in place, these three flags can be left
  out: verify finds `east-osm`, `miso-ac-osm` and the report there by default.
- The input files, by the names the file gives them (their sha256 under its `inputs`): EIA-860 and EIA-861 for 2025,
  EIA-930's six-month BALANCE files for 2025 and 2026 (EIA revises them, so a later download can give other figures),
  the Census Bureau's 2024 county gazetteer and its Vintage 2024 county population estimates, and the FERC Form 1
  transmission-line table of Catalyst Cooperative's PUDL (CC-BY-4.0). Each also has a default place under your data
  folder (`chatlmp markets verify --help` names them). Without `--hour`, verify takes the latest 20:00 UTC the
  BALANCE files hold; without the population estimates it spreads EIA-861 sales by the substations in each county,
  and without the PUDL table every line keeps the case's own rating, so the figures differ.
- The result goes to `<data>/markets/verification/miso.json` (or `--out`), outside every asset. From then on the case
  notices quote it as your own local run, with its date, hour and inputs, not as the published verification.

To measure the slice `miso-osm` instead, give it with `--case` and the network it was cut from with `--core`, so its
boundary injections are kept; S1 then judges the slice's physical branches only, its equivalent branches counted and
left out. The whole-network form above is the published measurement. The verifier refuses MISO price files
(`--prices`, `--price-map`) before reading them. The result stays on your machine; it is not one of this page's
figures.

## Your own MISO files

The package never contacts MISO: it has no download path of any kind, because MISO's terms forbid automated access.
You save the reports you want by hand, in a browser, from MISO's public site, under MISO's terms, keeping the names MISO
gives them, and file them on your own machine:

```
chatlmp miso import --files ~/Downloads/miso
```

Files are copied into your data folder (`<data dir>/miso/archive`), sorted by product and day; nothing leaves your
machine, and nothing read from them is ever part of a published case or figure.

**Read out of the box.** Each of these has a reader for the layout its MISO Readers' Guide documents (the guides are
listed in `markets/miso/docs/sources.md`), and nothing more:

| Reports | Readers' Guide |
|---|---|
| Day-ahead ex-ante and ex-post LMPs, real-time preliminary and final LMPs (hourly) | MISO Pricing Reports Readers' Guide |
| Day-ahead ex-ante and ex-post, real-time preliminary and final ASM MCPs (hourly) | MISO Pricing Reports Readers' Guide |
| Day-ahead binding constraints; real-time binding constraints and their overrides | the day-ahead and real-time Binding Constraints Readers' Guides |
| Binding Constraints Supplemental | Binding Constraints Supplemental File Readers' Guide |
| Day-ahead and real-time binding Sub-Regional Power Balance constraints | the DA and RT Binding SRPB Constraints Readers' Guides |
| Real-time intraregional scheduled flow | Real-Time Intraregional Scheduled Flow Report Readers' Guide |
| Daily forecast and actual load by Local Resource Zone | Daily Forecast and Actual Load Report by Local Resource Zone Readers' Guide |
| Next-day scheduled interchange | Next Day Net Scheduled Interchange (NSI) Report Readers' Guide |

**No longer read out of the box.** No Readers' Guide this package names documents a layout for these, so the package
reads them only through a column mapping you write for your own files: the five-minute real-time LMPs, the five-minute
ex-ante and ex-post reserve MCPs, the day-ahead short-term reserve and ramp MCPs, the year-to-date binding constraints,
the look-ahead by region, the generation fuel mix, the multiday operating margin, and NSI and NAI series. Without a
mapping, the import skips such a file and says why. The mapping is a TOML file, `<data dir>/miso/archive/mapping.toml`
(or the file `$CHATLMP_MISO_MAPPING` names), with one table per product: your file's column names, the fields they
fill, and how its time is written. The file must be long, one row per record. An example, with invented column names:

```toml
# EXAMPLE_* names are invented: replace each with the column name in your own file.
[rt_5min_expost_lmp]
time = { column = "EXAMPLE_INTERVAL_START", format = "%Y-%m-%d %H:%M", stamp_is = "begin", minutes = 5, zone = "EST" }
columns = { EXAMPLE_NODE = "node", EXAMPLE_PRICE = "lmp", EXAMPLE_CONGESTION = "mcc", EXAMPLE_LOSS = "mlc" }
```

Every product's fields, and one invented table for each, are in `markets/miso/src/chatlmp_miso/data/mapping.example.toml`
and the docstring of `markets/miso/src/chatlmp_miso/data/mapped.py`.

The back-cast's E2 rung re-clears the masked offers you file and reports how far its energy price is from the one in
your own MISO price files. It is report-only, runs only on your machine, is never part of a label, and its results are
not for publication.

## Licences and attribution

Network data © OpenStreetMap contributors, available under the Open Database License (ODbL) 1.0; the built network
files are themselves offered under the ODbL. EIA-860, EIA-861 and Census county data (public domain) are used only to
assign substations to areas and draw the market's footprint; no EIA generator, load or interchange data is placed on
the shipped MISO cases. The verification figures above also rest on EIA-860, EIA-861 and EIA-930 and the Census
Bureau's county population estimates placed on a copy, and on line ratings derived from FERC Form 1 data via Catalyst
Cooperative's Public Utility Data Liberation project (PUDL), CC-BY-4.0 (https://creativecommons.org/licenses/by/4.0/).
MISO price and node files are never included: you save them yourself under MISO's terms, and the tool reads them on
your machine.

Market cases are approximate public reconstructions. Results will differ from MISO's own studies and from published
prices. Do not use them for operational, planning, investment or trading decisions.
