# SPP (Southwest Power Pool, Integrated Marketplace)

> **What this case is.** A reconstruction of the SPP transmission network (East, balancing authority SWPP, and West,
> SWPW) from OpenStreetMap (extract of 2026-10-08), with OpenStreetMap's plants as its generators and a placeholder
> load sized to the whole interconnection. EIA-861 service territories on Census counties set the market's footprint,
> and EIA-860 plants serve only as evidence of which area a station is in: no EIA-860 generator and no EIA-930 load or
> interchange is placed on these cases (of the market cases, only ERCOT's places EIA-860 and EIA-930 data). It is not
> SPP's model and is not endorsed by SPP.
>
> **Verification** (`markets/spp/verification.json`, measured on 2026-12-01 by the shared verifier on the network
> build of 2026-11-30, judging SPP's Eastern footprint only): **SPP is not matched and not verified.** It fails N3 (4 of
> 5 EIA-930 pairs), L2 (net interchange), S1 (DC power flow, on the Eastern solve it shares), S2 (AC power flow) and S3
> (DC-OPF, on the same shared solve); P1 (prices) is not measured. It passes N1 (0.986 of OpenStreetMap's circuit-km),
> N2 (0.862 of the circuit miles SPP publishes), G1 (0.994 of EIA-860 nameplate placed) and L1 (by construction). The
> figures describe the whole Eastern network (`east-osm`) with EIA-860's generators and EIA-930's demand for the hour
> ending 2026-10-10 20:00 UTC placed on a copy, not the case as it ships. Matched means the case is consistent with the
> public data it was built from (OpenStreetMap's lines, EIA's generators, EIA-930's load and interchange). It does not
> mean its topology, impedances, ratings, flows or prices match SPP's.
>
> **Known gaps:**
> - L2: with EIA's fleet and load in place, the model's net export is -7,290 MW where EIA-930 reports -112 MW, a gap of
>   18.2% of SPP's demand.
> - N3: the SIKE/SPP pair EIA-930 reports has no tie in the model: Sikeston's only lines in OpenStreetMap reach other
>   areas (4 of 5 pairs).
> - S1: the shared Eastern solve has 7 branches with a DC angle difference over 30°, none of them with an end in SPP's
>   area. S3: its DC-OPF relaxes 194 branch limits, 7 of them on branches with an end in SPP's area.
> - S2: AC does not converge on `spp-ac-osm`, with or without synthetic reactive compensation, nor yet on
>   `spp-west-ac-osm`.
> - The West is reported, never judged: the file gives the West build's figures for N1, N3 and N4 beside the East's,
>   marked `judged: false`, and no label applies to the West cases (below, "The West").
> - The shipped cases' own load is a placeholder sized to the whole interconnection, so a DC power flow on them shows
>   many branches far over their ratings. That is expected, and it is not a result.
> - SPP's pricing nodes are not placed on the network: the node matcher runs only on SPP files you supply.
>
> **Your own SPP files:** SPP's terms say "Permission is implicitly granted to copy and distribute … (with appropriate
> citation) EXCEPT when such materials will be used, in whole or in part, within a commercial publication … Any
> commercial use of these materials requires prior, express written authorization". You download SPP's files yourself
> from SPP's public Integrated Marketplace portal (portal.spp.org) under those terms, and import them with
> `chatlmp spp import --files <folder>`. The tool reads them only on your machine. The package ships no SPP file and
> no row, node id, price, or count or other figure measured on one; what it keeps of SPP's files is their format (file
> names, columns and the four-decimal rounding of prices) and the public names SPP's own reports use for its areas, the
> West DC ties and the trading hubs, so it can read the files you download.

## Status

**SPP is neither matched nor verified.** Matched means the case is consistent with the public data it was built from
(OpenStreetMap's lines, EIA's generators, EIA-930's load and interchange). It does not mean its topology, impedances,
ratings, flows or prices match SPP's. Verified adds a solved AC case, a DC-OPF with no limit relaxed and published
prices matched over at least 24 hours, which only runs on your machine. "Verified" is a label for your own machine
only, by design: a `verification.json` that holds a price comparison (P1) is marked local only and never publishable,
so no published page says "verified". `chatlmp markets verify` solves one hour per run, so P1 cannot pass and no case
can be verified by it yet.

The package `chatlmp-spp` (`uv sync --package chatlmp-spp`) ships SPP's market rules (dated parameters cited to SPP's
tariff, Integrated Marketplace Protocols and market monitor reports), the readers for SPP's published file layouts, the
market's agent commands (`chatlmp spp areas`, `spp dc-ties`, `spp curves`, `spp import`, and the `chatlmp markets …
--market spp` commands) and its sections of the Markets view (their layout has not been checked in a browser), and it
registers SPP's four cases from the separate data release ([Market data](data.md)):

- `spp-osm`: SPP East (SWPP) in full, its neighbours' bulk system as a physical ring, the rest of the Eastern network
  reduced to DC equivalents; for DC studies.
- `spp-ac-osm`: SPP East in full with physical branches only, its ties held at the Eastern core's DC flows; physical
  branches only, and AC does not converge yet.
- `spp-west-osm`: SPP West (SWPW) in full, the same way on the Western network; for DC studies.
- `spp-west-ac-osm`: SPP West with physical branches only, its ties held at the Western core's DC flows; AC does not
  converge yet.

### Getting the cases

The data release is published as release `2026.12.01`
([release page](https://github.com/leonhong18/chatlmp/releases/tag/2026.12.01)): `chatlmp markets fetch spp`
downloads the pinned asset, checks its SHA-256 against the pin and unpacks the four cases into `<data>/markets/spp/`;
the East cases' notices then carry the verification packed with the asset, its label ("not matched") and what blocks
it, and the West cases' notices say no label applies to them. `chatlmp markets fetch east` and `chatlmp markets fetch
spp` install the two assets the checks below need. A copy of an asset file on your own disk can be fetched as a
mirror, checked against the same pin, never against the mirror alone: `chatlmp markets fetch spp --url
file:///path/to/chatlmp-network-spp-2026.12.01.tar.gz` ([Market data](data.md), "Fetching it").

The local path, the alternative to a fetch, is `chatlmp markets build spp --source <OpenStreetMap power GeoPackage> --inputs east=<east inputs.yaml>
--inputs west=<west inputs.yaml>`: SPP's asset needs both builds; `chatlmp markets build east` makes the `east` asset
the checks measure. [Market data](data.md) names every input and the GeoPackage's columns, and says why a release asset
cannot yet be built from a public OpenStreetMap extract with this repository alone.

### Measuring it

With the release's cases on your machine, the shortest command is:

```
chatlmp markets verify --market spp
```

- It measures SPP's Eastern footprint (EIA-930's SWPP) on the whole Eastern network, `east-osm` (from the `east`
  asset, which must be in place as well), runs the AC check (S2) on `spp-ac-osm`, and reads N1 to N4 from the network
  build's report that the `east` asset carries (`<data>/markets/east/network-checks/spp.json`; `--network-checks
  <file>` names another, written by `python -m chatlmp_markets.network.checks`, as [Market data](data.md) says;
  without one they are not measured). To measure a slice such as `spp-osm` instead, give it with `--case` and the
  network it was cut from with `--core`, so its boundary injections are kept; S1 then judges the slice's physical
  branches only, its equivalent branches counted and left out.
- It reads the EIA-860 and EIA-861 zips, the Census county gazetteer and population estimates, EIA-930's six-month
  BALANCE CSVs and PUDL's FERC Form 1 table from their default places under `<data>` (`chatlmp markets verify --help`
  lists them); `--eia860`, `--eia861`, `--counties`, `--population`, `--pudl` and `--eia930` point elsewhere. Reading
  the EIA workbooks needs `openpyxl`; if it is missing, the verifier says so and how to add it.
- Without `--hour` it takes the latest 20:00 UTC the BALANCE files hold, so its figures are not this page's. The
  file's `reproduce` entry is the command that gives this page's figures again:

  ```
  chatlmp markets verify --market spp --case <case> --ac-case <ac-case> --network-checks <network-checks> \
    --scope all --hour 2026-10-10T20:00Z --eia860 eia8602025.zip --eia861 f8612025.zip \
    --eia930 EIA930_BALANCE_2025_Jan_Jun.csv --eia930 EIA930_BALANCE_2025_Jul_Dec.csv \
    --eia930 EIA930_BALANCE_2026_Jan_Jun.csv --eia930 EIA930_BALANCE_2026_Jul_Dec.csv \
    --counties 2024_Gaz_counties_national.zip --population co-est2024-alldata.csv \
    --pudl out_ferc1__yearly_transmission_lines_sched422.parquet
  ```

  `<case>` is `east-osm` (`<data>/markets/east/cases/east`, whose content must hash to the file's
  `case.fingerprint`), `<ac-case>` is `spp-ac-osm` (`<data>/markets/spp/cases/spp-ac`) and `<network-checks>` the
  report above; with both assets in place these three can be left out. The input files are named as downloaded, with
  their sha256 under the file's `inputs`: EIA-860 and EIA-861 for 2025, EIA-930's BALANCE files for 2025 and 2026 (EIA
  revises them, so a later download can give other figures), the Census Bureau's 2024 gazetteer and Vintage 2024
  population estimates, and the FERC Form 1 transmission-line table of Catalyst Cooperative's PUDL (CC-BY-4.0).
  Without the population estimates the sales are spread by the substations in each county, and without the PUDL table
  every line keeps the case's own rating, so the figures differ.
- It writes `<data>/markets/verification/spp.json`, outside every asset (a fetch never replaces it), and the case
  notices read it from there, as your own local run with its date, hour and inputs, not as the published verification.

### The checks

Every check below is quoted from `markets/spp/verification.json`: measured and passing, measured and failing, or not
measured. The bars are the shared verifier's own (`chatlmp_markets.verify.schema.BARS`), and what it says about a
check that passes by construction or cannot see something is given beside the bar.

What was measured: the whole Eastern network, `east-osm` (the network `spp-osm` is cut from; the file's `case.id` is
its build's own id, `ei-core`), judging SPP's Eastern footprint (EIA-930's SWPP), on a copy with EIA-860's operable
units placed on buses and EIA-930's demand for the hour ending 2026-10-10 20:00 UTC as the load of each area both give
a layer for (332,892 MW in all). The other areas (AEC, IESO, MHEB, NBSO, NSPI, SIKE, SPC and the stations no area
claims) keep the network's own injections: OpenStreetMap's plants (53,614 MW in service) and its
placeholder load, 28,890 MW, a share of plant capacity, not a measured demand. One DC-OPF and a DC power flow at its
dispatch; S2 on `spp-ac-osm` rebuilt at those injections; N1 to N4 from the network build's own report, tied to the
case measured (`east-osm`) by its `case.npz` checksum. S1 and S3 are one solve of the whole Eastern network, shared by
every Eastern market: their status is the whole network's, and each result gives SPP's own area beside it (the
branches with an end in SPP's area). S1 judges physical branches only: on a slice, its equivalent branches are counted
and left out of the angle rule; the whole network measured here has none. N2's yardstick is the total circuit miles
SPP publishes for its system: the ratio is the only figure quoted from it.

Line ratings, as the file states its method (`ratings.method`): "each in-service overhead line with both ends in an
area EIA-930 reports as a balancing authority (US areas only: no Canadian or Mexican area is one) takes a FERC Form 1
class rating: the circuit-mile median of its voltage class, from the latest Form 1 report since 2020, of the utility
with the largest EIA-861 retail sales (each utility's sales spread by county population) in the US county whose
centroid is nearest the line's midpoint, where that utility files Form 1 under a matching name and reports lines of
that class; every other line, and every line in any other area, keeps the case's own rating (for a built network, the
typical rating of its voltage class)". That rated 33% of SPP's line km from Form 1, and 33% of the network's; the 11% of
the network's line km outside the US areas keeps its own rating. A line's rating is that utility's class median, not
its owner's own rating.

| Check | Bar | Result |
|---|---|---|
| N1 Topology against OpenStreetMap | circuit-km per kV class within the footprint >= 0.90 of raw OpenStreetMap (not by construction, but a floor: it compares the network with the OpenStreetMap it was built from, so it cannot see what OpenStreetMap lacks) | **passes**: 0.986 of OpenStreetMap's circuit-km in the footprint, all classes together |
| N2 Against an official circuit-km total | circuit-km >= 0.85 of the published figure, where one exists (where no official figure is on hand, N2 is not measured, and that blocks matched) | **passes**: 0.862 of the circuit miles SPP publishes for its whole system, in km |
| N3 EIA-930 neighbour pairs present | EIA-930 neighbour pairs present >= 90% (US); every published pair accounted for | **fails**: 4 of 5 EIA-930 pairs present (0.80); missing, with a written explanation: SIKE/SPP |
| N4 Area evidence | reported, no bar | reported: 0.440 of the market's stations placed by OpenStreetMap operator tags, EIA records or a curated placement |
| G1 EIA-860 generators placed on buses | operable EIA-860 nameplate in the footprint placed on buses >= 95% by MW, and per fuel >= 90% (a unit counts as placed when a bus of the market lies within 25 km of its plant: it measures that the fleet sits near the network, not which bus each unit is connected to) | **passes**: 0.994 of EIA-860 operable nameplate in the footprint placed (102,660 of 103,232 MW); lowest fuel: oil at 0.964 |
| L1 Load equals EIA-930 demand | hourly load equals EIA-930 demand, allocated to buses by EIA-861 sales (method reported) (the total passes by construction: the area's load is set to EIA-930's demand; what can fall short is how much of EIA-861's sales the allocation places) | **passes** **by construction**: 39,485 MW, EIA-930's demand for the hour; 0.939 of EIA-861's sales placed on buses |
| L2 Net interchange against EIA-930 | net interchange within 10% of EIA-930's for the chosen hour, or within 1% of the area's EIA-930 demand where that is larger, after DC-OPF (the gap is also given as a share of the area's EIA-930 demand) | **fails**: net export -7,290 MW against EIA-930's -112 MW (a 7,178 MW gap, 18.2% of SPP's 39,485 MW demand; the bar allows 395 MW, 1% of that demand) |
| S1 DC power flow | the case solves: one island over all buses; generation minus load before the reference absorbs anything within 1 MW at the DC-OPF dispatch; every in-service branch's DC angle difference at most 30 degrees (two parts hold by construction, the balance at the DC-OPF's dispatch and one island on a network built as one component; the capacity and angle parts can fail) | **fails** on the shared Eastern solve: 7 branches over 30° (the largest 58.4°), none of them with an end in SPP's area (the largest angle there 26.65°); 1 island, generation equal to load before the reference bus |
| S2 AC power flow | converges at the matched injections, voltages 0.9-1.1 p.u. | **fails**: does not converge, with or without synthetic reactive compensation (12,955 MVAr at 4,443 buses) on `spp-ac-osm` |
| S3 DC-OPF on fuel-based costs | optimal on fuel-based costs with no branch limit relaxed; binding constraints reported | **fails** on the shared Eastern solve: optimal only with 194 branch limits relaxed (14,693 MW over them in total), 7 of them on branches with an end in SPP's area (184 MW) |
| P1 Model prices against published prices (local only) | at least 24 hours compared, on the user's machine from user-supplied files: hub or zone price correlation >= 0.70 and congestion-sign agreement >= 0.70 (one hour per `markets verify` run today, so it cannot pass yet) | not measured: local only, from your own price files, never published |

"Matched" needs N1, N2, N3, G1, L1, L2 and S1 to pass; "verified" adds S2, S3 and P1.

**The West.** No check is judged on SPP's western footprint: the solve, G1, L1 and L2 do not cover it, and no label
applies to the West cases (their notices say so). The file does report the West build's own figures for N1, N3 and N4
beside the East's, each marked `judged: false`, for WACM and WAUW (EIA-930's SWPW), which host SPP's Western members
but are not SPP's footprint exactly. They are reported, never judged, and never change a status:

- N1 (West): 0.88 of OpenStreetMap's route-km over all classes; 115 kV at 0.777 would be under the 0.90 bar.
- N3 (West): 6 of 7 EIA-930 pairs present; AZPS/SWPW is missing, with no explanation.
- N4 (West): 0.238 of 1,315 stations placed by OpenStreetMap operator tags, EIA records or a curated placement.

## Your own SPP files

The package never downloads anything from SPP. You download the files you want (day-ahead and real-time LMPs by
settlement location or bus, binding constraints, market clearing summaries, reserve prices, scarcity demand curves,
DC-tie flows, masked offers, and the modeling reports such as `Hub_Definitions.csv`) from SPP's public Integrated
Marketplace portal, under SPP's terms, keep each under the name the portal gives it, and file them on your own machine:

```
chatlmp spp import --files ~/Downloads/spp
```

Files are copied into your data folder (`<data>/spp/files`, or `$CHATLMP_SPP_FILES`), sorted by the portal's folders;
only names the package reads are taken, a file whose content is not the format its name claims is refused, a different
file under a name already there is kept beside it and never overwritten, and nothing leaves your machine. Nothing read
from them is ever part of a published case or figure, and every result read from them names SPP as its source.
Everything else the package keeps (back-cast results, a node registry you build, curated decisions) is under
`<data>/spp/` too, so `chatlmp markets fetch spp`, which replaces `<data>/markets/spp/` whole, never touches it. There
is no `chatlmp markets import` command yet; `chatlmp spp import` is the one that exists.

## Licences and attribution

Network data © OpenStreetMap contributors, available under the Open Database License (ODbL) 1.0; the built network
files are themselves offered under the ODbL. The market footprint comes from EIA-861 service territories (U.S. Energy
Information Administration) on Census counties (U.S. Census Bureau), and EIA-860 plants are used as area evidence (U.S.
Energy Information Administration), all public domain; no EIA generator, load or interchange data is placed on the
shipped cases. The verification figures above also rest on EIA-860, EIA-861 and EIA-930 and the Census Bureau's county
population estimates placed on a copy, and on line ratings derived from FERC Form 1 data via Catalyst Cooperative's
Public Utility Data Liberation project (PUDL), CC-BY-4.0 (https://creativecommons.org/licenses/by/4.0/). SPP price,
constraint, offer and node files are never included: you download them yourself under SPP's terms, and the tool reads
them on your machine. SPP's own network model is CEII and is never requested or used, and a masked offer is never
attributed to a unit, company or location. The package's parameter tables do carry cited facts and a few short quotes
from SPP's tariff, Integrated Marketplace Protocols, market monitor reports and public web pages, each with its
citation (copying "with appropriate citation" is what SPP's terms allow). Chat LMP reads carrying them, each cited, in
an Apache-2.0 repository as that copying with citation, not as a commercial publication of SPP's material. That is
Chat LMP's reading of SPP's terms, not legal advice; commercial use of SPP's own files still needs SPP's written
authorization.

Market cases are approximate public reconstructions. Results will differ from SPP's own studies and from published
prices. Do not use them for operational, planning, investment or trading decisions.
