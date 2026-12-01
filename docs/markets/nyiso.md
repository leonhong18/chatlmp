# NYISO

> **What this case is.** A reconstruction of the NYISO transmission network from OpenStreetMap (extract of
> 2026-10-08): OpenStreetMap's lines and stations with typical line parameters by voltage class, OpenStreetMap's power
> plants as its generators and a placeholder load (a share of plant capacity spread over the stations of the whole
> Eastern Interconnection), not NYISO's load. Which area each station is in is inferred from OpenStreetMap operator
> tags, EIA-860 plants near the station and market footprints drawn from EIA-861 service territories over the Census
> county gazetteer; EIA-930's neighbour pairs only check the build's ties. No EIA generator, capacity or load value is
> placed on the case. A DC solve therefore shows many overloaded branches: they come from the placeholder load, not
> from NYISO's grid. It is not NYISO's model and is not endorsed by NYISO.
>
> **Verification** (`markets/nyiso/verification.json`, measured on 2026-12-01 by the shared verifier on the network
> build of 2026-11-30): **NYISO is not matched and not verified.** It fails N1 (765 kV at 0.854 of OpenStreetMap's
> circuit-km), N2 (138 kV at 0.506 of NYISO's published circuit-km), S1 (DC power flow, on the Eastern solve it
> shares), S2 (AC power flow) and S3 (DC-OPF, on the same shared solve); P1 (prices) is not measured. It passes N3 (3
> of 3 EIA-930 pairs), G1 (0.999 of EIA-860 nameplate placed), L1 (by construction) and L2 (net export -1,898 MW
> against EIA-930's -2,037 MW). The figures describe the whole Eastern network (`east-osm`) with EIA-860's generators
> and EIA-930's demand for the hour ending 2026-10-10 20:00 UTC placed on a copy, not the case as it ships. Matched
> means the case is consistent with the public data it was built from (OpenStreetMap's lines, EIA's generators,
> EIA-930's load and interchange). It does not mean its topology, impedances, ratings, flows or prices match NYISO's.
>
> **Known gaps:**
> - N2: in New York City and Long Island most 138 kV circuits are underground cables, which OpenStreetMap maps poorly,
>   so the 138 kV network has 0.506 of the circuit-km NYISO publishes; a rebuild from the same OpenStreetMap extract
>   will not close that gap.
> - N1: the build keeps 0.854 of OpenStreetMap's own 765 kV circuit-km.
> - S1: the shared Eastern solve has 7 branches with a DC angle difference over 30°, none of them with an end in
>   NYISO's area. S3: its DC-OPF is optimal only with 194 branch limits relaxed at penalty prices, 11 of them on
>   branches with an end in NYISO's area, so its prices are set by those penalties, not by NYISO's grid.
> - S2: AC does not converge on `nyiso-ac-osm`, with or without synthetic reactive compensation.
> - Phase shifters are not modelled. The shipped case's own generators are OpenStreetMap plants and its load a
>   placeholder sized to the whole Eastern Interconnection, so a DC solve on it shows many overloaded branches that
>   come from that load, not from NYISO's grid.
>
> **Your own NYISO files:** NYISO's terms say "Access to this Web site does not confer any license or ownership
> interest in either the form or content". Download the files yourself from NYISO's public site and import them with
> `chatlmp nyiso import --files <folder>`.

## Status

**NYISO is neither matched nor verified.** "Matched" means the case is consistent with the public data it was built
from (OpenStreetMap's lines, EIA's generators, EIA-930's load and interchange). It does not mean its topology,
impedances, ratings, flows or prices match NYISO's. "Verified" adds a comparison with published prices, which runs
only on your own machine.

The package `chatlmp-nyiso` (`uv sync --package chatlmp-nyiso`) ships NYISO's market rules (dated, cited
parameters), the readers for NYISO's published file layouts, the market's agent commands and its UI sections, and it
registers NYISO's two cases from the separate data release ([Market data](data.md)):

- `nyiso-osm`: NYISO in full, its neighbours' bulk system as a physical ring, the rest of the Eastern network reduced
  to DC equivalents; for DC studies.
- `nyiso-ac-osm`: NYISO in full with physical branches only, its ties held at the Eastern core's DC flows. AC does
  not converge on it yet.

**The data release is published** as release `2026.12.01`
([release page](https://github.com/leonhong18/chatlmp/releases/tag/2026.12.01)): `chatlmp markets fetch nyiso`
downloads the pinned asset, checks its SHA-256 against the pin and unpacks both cases into `<data>/markets/nyiso/`;
each case's notice then carries the verification packed with the asset, its label ("not matched") and what blocks it.
The checks below also need the whole Eastern network, `east-osm`, from the `east` asset (`chatlmp markets fetch
east`). A local build (`chatlmp markets build east` and `chatlmp markets build nyiso`) is the alternative, but it needs
an OpenStreetMap power GeoPackage that this repository does not yet show how to make ([Market data](data.md)). A copy
of an asset file on your own disk can be fetched as a mirror: `chatlmp markets fetch nyiso --url
file:///path/to/chatlmp-network-nyiso-2026.12.01.tar.gz` checks it against the same pin ([Market data](data.md),
"Fetching it").

Every check below is quoted from `markets/nyiso/verification.json`: measured and passing, measured and failing, or
not measured, with the verifier's own bar. "Matched" needs N1, N2, N3, G1, L1, L2 and S1 to pass (N4 is reported,
never a bar); "verified" adds S2, S3 and P1. P1 runs only on your machine from your own price files, over at least
24 hours, and `markets verify` solves one hour per run, so no case can be verified by it yet. A check marked "by
construction" passes because of how the case is built, not because it was compared with anything outside it.

What was measured: the whole Eastern network, `east-osm` (the network `nyiso-osm` is cut from; the file's `case.id` is
its build's own id, `ei-core`), on a copy with EIA-860's operable units placed on buses and EIA-930's demand for the
hour ending 2026-10-10 20:00 UTC as the load of each area both give a layer for (332,892 MW in all). The other areas
(AEC, IESO, MHEB, NBSO, NSPI, SIKE, SPC and the stations no area claims) keep the network's own injections:
OpenStreetMap's plants (53,614 MW in service) and its placeholder load, 28,890 MW, a share of plant capacity, not a
measured demand. One DC-OPF and a DC power flow at its dispatch; S2 on `nyiso-ac-osm` rebuilt at those injections; N1
to N4 from the network build's own report, tied to the case measured (`east-osm`) by its `case.npz` checksum. S1 and S3
are one solve of the whole Eastern network, shared by every Eastern market: their status is the whole network's, and
each result gives NYISO's own area beside it (the branches with an end in NYISO's area). S1 judges physical branches
only: on a slice, its equivalent branches (each a stand-in for an eliminated part of the network) are counted and left
out of the angle rule; the whole network measured here has none. N2's yardstick is the NYISO Gold Book 2026, Table
VI-2; this copy records no publication date or address for that edition.

Line ratings, as the file states its method (`ratings.method`): "each in-service overhead line with both ends in an
area EIA-930 reports as a balancing authority (US areas only: no Canadian or Mexican area is one) takes a FERC Form 1
class rating: the circuit-mile median of its voltage class, from the latest Form 1 report since 2020, of the utility
with the largest EIA-861 retail sales (each utility's sales spread by county population) in the US county whose
centroid is nearest the line's midpoint, where that utility files Form 1 under a matching name and reports lines of
that class; every other line, and every line in any other area, keeps the case's own rating (for a built network, the
typical rating of its voltage class)". That rated 31% of NYISO's line km from Form 1, and 33% of the network's; the 11%
of the network's line km outside the US areas keeps its own rating. A line's rating is that utility's class median,
not its owner's own rating.

| Check | Bar | Result |
|---|---|---|
| N1 Topology against OpenStreetMap | circuit-km per kV class within the footprint >= 0.90 of raw OpenStreetMap (not by construction, but a floor: it compares the network with the OpenStreetMap it was built from, so it cannot see what OpenStreetMap lacks) | **fails**: 0.981 of OpenStreetMap's circuit-km in the footprint, all classes together; below the bar: 765 kV at 0.854 |
| N2 Against an official circuit-km total | circuit-km >= 0.85 of the published figure, where one exists (where no official figure is on hand, N2 is not measured, and that blocks matched) | **fails**: 765 kV 0.865, 345 kV 0.869, 230 kV 0.973, 138 kV 0.506, 115 kV 1.056 of the circuit-km NYISO publishes per class (Gold Book 2026, Table VI-2); below the bar: 138 kV |
| N3 EIA-930 neighbour pairs present | EIA-930 neighbour pairs present >= 90% (US); every published pair accounted for | **passes**: 3 of 3 EIA-930 pairs present (1.00) |
| N4 Area evidence | reported, no bar | reported: 0.764 of the market's stations placed by OpenStreetMap operator tags, EIA records or a curated placement |
| G1 EIA-860 generators placed on buses | operable EIA-860 nameplate in the footprint placed on buses >= 95% by MW, and per fuel >= 90% (a unit counts as placed when a bus of the market lies within 25 km of its plant: it measures that the fleet sits near the network, not which bus each unit is connected to) | **passes**: 0.999 of EIA-860 operable nameplate in the footprint placed (45,577 of 45,625 MW); lowest fuel: storage at 0.987 |
| L1 Load equals EIA-930 demand | hourly load equals EIA-930 demand, allocated to buses by EIA-861 sales (method reported) (the total passes by construction: the area's load is set to EIA-930's demand; what can fall short is how much of EIA-861's sales the allocation places) | **passes** **by construction**: 13,404 MW, EIA-930's demand for the hour; 0.976 of EIA-861's sales placed on buses |
| L2 Net interchange against EIA-930 | net interchange within 10% of EIA-930's for the chosen hour, or within 1% of the area's EIA-930 demand where that is larger, after DC-OPF (the gap is also given as a share of the area's EIA-930 demand) | **passes**: net export -1,898 MW against EIA-930's -2,037 MW (a 139 MW gap, 1.0% of NYISO's 13,404 MW demand; the bar allows 204 MW, 10% of the net interchange, the larger of the two) |
| S1 DC power flow | the case solves: one island over all buses; generation minus load before the reference absorbs anything within 1 MW at the DC-OPF dispatch; every in-service branch's DC angle difference at most 30 degrees (two parts hold by construction, the balance at the DC-OPF's dispatch and one island on a network built as one component; the capacity and angle parts can fail) | **fails** on the shared Eastern solve: 7 branches over 30° (the largest 58.4°), none of them with an end in NYISO's area (the largest angle there 15.7°); 1 island, generation equal to load before the reference bus |
| S2 AC power flow | converges at the matched injections, voltages 0.9-1.1 p.u. | **fails**: does not converge, with or without synthetic reactive compensation (3,979 MVAr at 968 buses) on `nyiso-ac-osm` |
| S3 DC-OPF on fuel-based costs | optimal on fuel-based costs with no branch limit relaxed; binding constraints reported | **fails** on the shared Eastern solve: optimal only with 194 branch limits relaxed (14,693 MW over them in total), 11 of them on branches with an end in NYISO's area (1,144 MW) |
| P1 Model prices against published prices (local only) | at least 24 hours compared, on the user's machine from user-supplied files: hub or zone price correlation >= 0.70 and congestion-sign agreement >= 0.70 (one hour per `markets verify` run today, so it cannot pass yet) | not measured: local only, from your own price files, never published |

**Measuring it yourself.** The file's `reproduce` entry is the command that gives these figures again:

```
chatlmp markets verify --market nyiso --case <case> --ac-case <ac-case> --network-checks <network-checks> \
  --scope all --hour 2026-10-10T20:00Z --eia860 eia8602025.zip --eia861 f8612025.zip \
  --eia930 EIA930_BALANCE_2025_Jan_Jun.csv --eia930 EIA930_BALANCE_2025_Jul_Dec.csv \
  --eia930 EIA930_BALANCE_2026_Jan_Jun.csv --eia930 EIA930_BALANCE_2026_Jul_Dec.csv \
  --counties 2024_Gaz_counties_national.zip --population co-est2024-alldata.csv \
  --pudl out_ferc1__yearly_transmission_lines_sched422.parquet
```

- `<case>` is the whole Eastern network, `east-osm`, from the `east` asset (`<data>/markets/east/cases/east`); its
  content must hash to the file's `case.fingerprint`. `<ac-case>` is `nyiso-ac-osm`, from the `nyiso` asset
  (`<data>/markets/nyiso/cases/nyiso-ac`). `<network-checks>` is the network build's N1-N4 report, which the `east`
  asset carries (`<data>/markets/east/network-checks/nyiso.json`). With both assets in place, these three flags can be
  left out: verify finds `east-osm`, `nyiso-ac-osm` and the report there by default.
- The input files, by the names the file gives them (their sha256 under its `inputs`): EIA-860 and EIA-861 for 2025,
  EIA-930's six-month BALANCE files for 2025 and 2026 (EIA revises them, so a later download can give other figures),
  the Census Bureau's 2024 county gazetteer and its Vintage 2024 county population estimates, and the FERC Form 1
  transmission-line table of Catalyst Cooperative's PUDL (CC-BY-4.0). Each also has a default place under your data
  folder (`chatlmp markets verify --help` names them). Without `--hour`, verify takes the latest 20:00 UTC the
  BALANCE files hold, and L2, which passes at this hour, can fail at another; without the population estimates it
  spreads EIA-861 sales by the substations in each county, and without the PUDL table every line keeps the case's own
  rating, so the figures differ.
- The result goes to `<data>/markets/verification/nyiso.json` (or `--out`), outside every asset. From then on the case
  notices quote it as your own local run, with its date, hour and inputs, not as the published verification.

To measure the slice `nyiso-osm` instead, give it with `--case` and the network it was cut from with `--core`, so its
boundary injections are kept; S1 then judges the slice's physical branches only, its equivalent branches counted and
left out. The whole-network form above is the published measurement. The result stays on your machine; it is not one
of this page's figures.

## Your own NYISO files

The package never downloads anything from NYISO. You download the files you want (price, load, constraint and bid
files) from NYISO's public site, under NYISO's terms, and file them on your own machine:

```
chatlmp nyiso import --files ~/Downloads/nyiso
```

Files are copied into your data folder (`<data>/nyiso/files`, or the folder `CHATLMP_NYISO_ARCHIVE` names), sorted by
product and day; nothing leaves your machine, and nothing read from your files is part of a published case or figure.

The package knows NYISO's zone, external-zone and proxy-bus names, the name of its reference row, and the file names,
column layouts and time formats of the files it reads. The names are NYISO's own, cited to its tariff where it names
them in that spelling; the rest are marked as the names NYISO's posted price files use, kept only so the package can
recognise them in your own files. It holds nothing else from NYISO's files: no row, node id, PTID, constraint name,
interval stamp, coordinate, price or mapping to buses, and no count or other figure measured on them; its test
fixtures are invented, and a `SYNTHETIC` marker beside them says so.

## Licences and attribution

Network data © OpenStreetMap contributors, available under the Open Database License (ODbL) 1.0; the built network
files are themselves offered under the ODbL. Data from the U.S. Energy Information Administration (EIA-860, EIA-861)
and county data from the U.S. Census Bureau (both public domain), used in the shipped case only to assign stations to
areas. The verification figures above also rest on EIA-860, EIA-861 and EIA-930 and the Census Bureau's county
population estimates placed on a copy, and on line ratings derived from FERC Form 1 data via Catalyst Cooperative's
Public Utility Data Liberation project (PUDL), CC-BY-4.0 (https://creativecommons.org/licenses/by/4.0/). NYISO price
and node files are never included: you download them yourself under NYISO's terms, and the tool reads them on your
machine.

Market cases are approximate public reconstructions. Results will differ from NYISO's own studies and from published
prices. Do not use them for operational, planning, investment or trading decisions.
