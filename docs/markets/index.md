# Markets

*Part of the [Chat LMP documentation](../index.md).*

The market packages add electricity markets to Chat LMP: a reconstructed network case for each market, its rules, the
files you can bring from its operator, and a check of how close the case comes to public yardsticks. They live in this
repository under `markets/`, and each one is a plug-in ([extending.md](../extending.md#plug-ins)) that installs on its
own. The core installs and runs without any of them.

**The market cases come from a data release** separate from this repository, published as release
[2026.12.01](https://github.com/leonhong18/chatlmp/releases/tag/2026.12.01): `chatlmp markets fetch <m>` downloads a
market's asset, checks it against the SHA-256 pinned in the package and unpacks it into the data directory. A case can
also be built on your machine instead, but the build reads an OpenStreetMap power-network GeoPackage that this
repository cannot make: [markets/data.md](data.md) says what it must hold, and that a public OpenStreetMap extract
alone is not enough yet.

> **Market cases are approximate public reconstructions.** The ERCOT, PJM, MISO, SPP, NYISO, CAISO and IESO cases are
> built from public sources. Each case's transmission network comes from OpenStreetMap, and the area each substation
> belongs to is inferred from OpenStreetMap operator tags, EIA records and footprints drawn from EIA-861 service
> territories over the Census Bureau's counties. Only the ERCOT case places generators from EIA-860 and load and
> interchange from EIA-930. The PJM, MISO, SPP, NYISO, CAISO and IESO cases carry OpenStreetMap's plants and a
> placeholder load sized to their whole interconnection, so their power flows show heavy overloads that say nothing
> about the real grid; their checks place EIA-860's generators and EIA-930's load on a copy of the network, in US areas
> only, and the other areas keep the placeholder load. They are not the ISOs' own network models, which are
> confidential, and no ISO has reviewed or endorsed them. Line impedances are typical values by voltage class, and so
> are line ratings, except where a FERC Form 1 rating applies: the ERCOT case gives a line whose owner (inferred) files
> Form 1 that owner's median rating for its voltage class, and a market check's copy gives a line with both ends in a
> US area the Form 1 class median of the largest utility in the nearest US county (each market's page quotes the
> method). Results will differ from the ISOs' own studies and from published prices. Do not use them for operational,
> planning, investment or trading decisions. Each market's page says what has been measured, with the figures, and
> what has not.
>
> ERCOT, PJM, MISO, SPP, NYISO, CAISO and IESO are named only to say which market a package or case is about. Chat LMP
> is not affiliated with or endorsed by any of them, and uses none of their logos.
>
> Network data © OpenStreetMap contributors, available under the Open Database License (ODbL) 1.0; the built network
> files, published in the data release, are offered under the ODbL. Data from the U.S. Energy Information
> Administration and county data from the U.S. Census Bureau (public domain). Line ratings from FERC Form 1 (ERCOT's
> case and the market checks): FERC Form 1 data via Catalyst Cooperative's Public Utility Data Liberation project
> (PUDL), CC-BY-4.0 (https://creativecommons.org/licenses/by/4.0/). ISO price and node files are never included: you
> download them yourself under each ISO's terms, and the tool reads them on your machine.

## The packages

| Market | Folder and package | Its page | What it adds |
|---|---|---|---|
| **ERCOT** | `markets/ercot/`, `chatlmp-market-ercot` | [ercot.md](ercot.md) | the ERCOT network case, the build and the checks behind it, and a reader for the ERCOT price reports you download (no market rules: ERCOT is a case package, not one of the `chatlmp markets` markets) |
| **PJM** | `markets/pjm/`, `chatlmp-pjm` | [pjm.md](pjm.md) | the PJM case (a slice of the Eastern network), its rules, and readers for PJM files you download |
| **MISO** | `markets/miso/`, `chatlmp-miso` | [miso.md](miso.md) | the MISO case (Eastern), its rules, and readers for MISO files you download by hand |
| **SPP** | `markets/spp/`, `chatlmp-spp` | [spp.md](spp.md) | the SPP case (Eastern and Western parts), its rules, and readers for SPP files you download |
| **NYISO** | `markets/nyiso/`, `chatlmp-nyiso` | [nyiso.md](nyiso.md) | the NYISO case (Eastern), its rules, and readers for NYISO files you download |
| **CAISO** | `markets/caiso/`, `chatlmp-caiso` | [caiso.md](caiso.md) | the CAISO case (a slice of the Western network), its rules, and readers for CAISO files you download |
| **IESO** | `markets/ieso/`, `chatlmp-ieso` | [ieso.md](ieso.md) | the Ontario network case (Eastern), its rules, and readers for IESO reports you download |
| shared layer | `markets/common/`, `chatlmp-markets` | this page | what every market uses: the market data model, dated parameters, price components, the network builder, the verifier and the Markets view |

Each market's page starts with what its case is, the figures from its `verification.json`, its known gaps, and how to
bring that operator's files.

**Installing.** A root `uv sync` installs the core alone, and `uv sync --all-packages` adds every market. To add some
of them, name each in one command: `uv sync --package chatlmp-pjm --package chatlmp-miso`. Each `uv sync` replaces
the set installed before it, so a later `uv sync --package chatlmp-miso` on its own removes PJM again, and a
`--package` sync leaves out the root project's development tools. A market package brings the shared layer and the core
with it. `chatlmp doctor` then lists the loaded plug-ins and the inputs each still needs. The Markets view and a
market's map panels are UI extensions: list them in `CHATLMP_UI_EXT`, the shared layer's first, when you start the app
from the repository root, for example
`CHATLMP_UI_EXT=$PWD/markets/common/frontend-ext:$PWD/markets/pjm/frontend-ext scripts/dev`
([extending.md](../extending.md#ui-extensions)).

## Matched and verified

A market earns each of two labels check by check. Each market's checks write `markets/<m>/verification.json` with
every figure (every market in this copy has one), and its page and the README quote that file. A check that cannot run is
reported as **not measured**, never as passed; a market that fails a check is named as failing it; and a check that
passes by construction, because the build makes it true, is marked **by construction**.

**What the labels mean.** Matched means the case is consistent with the public data it was built from (OpenStreetMap's
lines, EIA's generators, EIA-930's load and interchange), and that it solves as a DC power flow. It does not mean its
topology, impedances, ratings, flows or prices match the ISO's. Verified means Matched, plus an AC power flow within
the voltage band, a DC-OPF with no limit relaxed, and agreement with the operator's published prices. The price
comparison runs only on your machine, from files you downloaded, so "verified" is a label you can only earn locally,
by design: no `verification.json` committed here carries it.

**Matched** means every one of these passes, on public data (public-domain or ODbL; the line ratings of the ERCOT case
and of every market's checks are also CC-BY, from FERC Form 1 via PUDL, where a line takes a Form 1 rating):

| Check | What it measures | Bar |
|---|---|---|
| N1 Topology | circuit-km per voltage class within the market's footprint, against the raw OpenStreetMap lines | ≥ 0.90 |
| N2 Official total | circuit-km against the operator's or a utility's published figure, where one exists | ≥ 0.85; where no official figure is on hand the check is *not measured*, and that blocks Matched |
| N3 Ties | EIA-930 neighbour pairs present (United States); every published pair accounted for | ≥ 90% |
| N4 Area evidence | share of the market's substations placed by OpenStreetMap operator tags or EIA records | reported, no bar |
| G1 Generators | operable EIA-860 nameplate in the footprint placed on buses, by MW, and per fuel. "Operable" includes standby and out-of-service units, and a unit counts as placed on any bus within 25 km | ≥ 95%, and ≥ 90% per fuel |
| L1 Load | hourly load per balancing area equal to EIA-930 demand, allocated to buses by EIA-861 sales or Census population | equal; the allocation method is reported. By construction: the build sets the load to the demand |
| L2 Interchange | net interchange per balancing area after a DC-OPF, against EIA-930 for the chosen hour | within 10% of EIA-930's net interchange, or within 1% of the area's EIA-930 demand where that is larger; the gap is also given as a share of the demand, the figure that compares across markets |
| S1 DC power flow | the case solves: a DC power flow at the DC-OPF's dispatch | one island over all buses; generation minus load before the reference bus within 1 MW; every in-service branch's DC angle difference at most 30°. The island and the balance hold by construction (the builds keep one component, and the DC-OPF balances its dispatch); the capacity and angle parts can fail. Only physical branches are judged: a slice's equivalent branches, each a stand-in for an eliminated part of the network, are counted and left out of the angle rule |

**Verified** means Matched, plus:

| Check | What it measures | Bar |
|---|---|---|
| S2 AC power flow | an AC solve at the matched injections | converges, voltages 0.9–1.1 pu; converging only with synthetic reactive compensation is a qualified result, never a pass |
| S3 DC-OPF | a DC-OPF on fuel-based costs | optimal on fuel-based costs with no branch limit relaxed; binding constraints reported |
| P1 Prices | model prices against the operator's published prices, over at least 24 hours: hub or zone price correlation and congestion-sign agreement | correlation ≥ 0.70 and congestion-sign agreement ≥ 0.70, over at least 24 hours. `chatlmp markets verify` solves one hour per run, so no market can pass P1, or be verified, by it yet |

P1 runs only on your machine, from price files you downloaded yourself. No figure derived from an operator's prices is
published in these docs: most operators' terms (below) do not allow it, and the same rule holds for every market. A
`verification.json` says `"publishable": true` when it holds no figure derived from an operator's prices; it says
nothing about whether the checks pass.

## Where each market stands

**ERCOT is matched, not verified. PJM, MISO, SPP, NYISO, CAISO and IESO are measured, and none of them is matched or
verified:** each fails at least one check, and every failure and every check not measured is named below. Matched
means the case is consistent with the public data it was built from (OpenStreetMap's lines, EIA's generators, EIA-930's
load and interchange). It does not mean its topology, impedances, ratings, flows or prices match the ISO's. Every figure
here is in that market's `verification.json`.

| Check | ERCOT |
|---|---|
| N1 Topology | passes: 345 kV 0.961, 138 kV 0.959, 69 kV 0.968 of OpenStreetMap inside the footprint (a floor only) |
| N2 Official total | passes: at most 0.951 of the "over 54,100 miles" of ERCOT's [2024 Long-Term System Assessment for the ERCOT Region](https://www.ercot.com/files/docs/2024/12/20/2024_ltsa_report.zip) (December 2024), a floor, so 0.951 is an upper bound |
| N3 Ties | passes, partly by construction: both EIA-930 pairs, 4 asynchronous ties (three DC back-to-back and Laredo's variable-frequency transformer, an AC tie); each tie's neighbour is chosen by its latitude |
| N4 Area evidence | 188 counties by EIA-861 sales weighted by population (ERCOT counts counties, not substations) |
| G1 Generators | passes: 99.2% of EIA-860 MW |
| L1 Load | passes by construction: 71,638 MW = EIA-930 |
| L2 Interchange | passes by construction: 456 MW (the ties are fixed schedules from EIA-930's interchange; no DC-OPF is run; the bar allows 716 MW, 1% of ERCOT's demand) |
| S1 DC power flow | passes, partly by construction: one island and generation equals load before the reference bus (both by construction); branch angles at most 26.4°, the part that can fail |
| S2 AC power flow | **not a pass**: converges only with synthetic reactive compensation (14,846 MVAr at 2,945 buses), a qualified status that blocks verified; without it, 159 buses are below 0.9 pu |
| S3 DC-OPF | **fails**: optimal only with 35 branch limits relaxed |
| P1 Prices | not measured: local only, one hour per run (`python -m chatlmp_market_ercot verify --prices FILE`); the bar is at least 24 hours with a hub price correlation of at least 0.70 and the published spread sign on at least 70% of hub-hours |
| Label | matched |
| Blocking | S2, S3, P1 |

The six markets the shared verifier measures (✓ passes, ✗ fails, – not measured; N4 is reported, with no bar). S1 and
S3 are one solve of the whole interconnection, shared by every market on it: each cell gives the shared figure and the
market's own area (the branches with an end in it).

| Check | PJM | MISO | SPP | NYISO | CAISO | IESO |
|---|---|---|---|---|---|---|
| N1 Topology against OpenStreetMap | ✓ 0.990 | ✓ 0.988 | ✓ 0.986 | ✗ 0.981 (765 kV 0.854) | ✓ 0.966 (route-km) | ✓ 1.011 |
| N2 Against an official circuit-km total | – no official figure on hand | – no official figure on hand | ✓ 0.862 | ✗ 0.506 (138 kV) | – no official figure on hand | ✓ 0.977 |
| N3 EIA-930 neighbour pairs present | ✓ 6 of 6 pairs | ✓ 9 of 10 pairs, by construction (passes only on its miss's written explanation) | ✗ 4 of 5 pairs | ✓ 3 of 3 pairs | ✗ 9 of 11 pairs | – not measured (US-only bar); both EIA-930 pairs present |
| N4 Area evidence | 0.686 | 0.559 | 0.440 | 0.764 | 0.238 | 0.578 |
| G1 EIA-860 generators placed on buses | ✓ 0.998 | ✓ 0.996 | ✓ 0.994 | ✓ 0.999 | ✓ 0.965 | – no EIA data for Ontario |
| L1 Load equals EIA-930 demand | ✓ by construction | ✓ by construction | ✓ by construction | ✓ by construction | ✓ by construction | – no EIA data for Ontario |
| L2 Net interchange against EIA-930 | ✗ 9,993 vs 426 MW (gap 11.6% of demand) | ✗ -760 vs 138 MW (gap 1.2% of demand) | ✗ -7,290 vs -112 MW (gap 18.2% of demand) | ✓ -1,898 vs -2,037 MW (gap 1.0% of demand) | ✗ 4,548 vs -4,738 MW (gap 32.6% of demand) | – no EIA data for Ontario |
| S1 DC power flow | ✗ shared Eastern solve: 7 branches over 30°; none in PJM's area | ✗ shared Eastern solve: 7 branches over 30°; none in MISO's area | ✗ shared Eastern solve: 7 branches over 30°; none in SPP's area | ✗ shared Eastern solve: 7 branches over 30°; none in NYISO's area | ✗ shared Western solve: 11 branches over 30°; none in CISO's area | ✗ shared Eastern solve: 7 branches over 30°; none in IESO's area |
| S2 AC power flow | ✗ only with compensation, 40 buses outside the band | ✗ no convergence | ✗ no convergence | ✗ no convergence | ✗ no convergence | ✗ no convergence |
| S3 DC-OPF on fuel-based costs | ✗ shared Eastern solve: 194 limits relaxed; 77 in PJM's area | ✗ shared Eastern solve: 194 limits relaxed; 50 in MISO's area | ✗ shared Eastern solve: 194 limits relaxed; 7 in SPP's area | ✗ shared Eastern solve: 194 limits relaxed; 11 in NYISO's area | ✗ shared Western solve: 107 limits relaxed; 17 in CISO's area | ✗ shared Eastern solve: 194 limits relaxed; none in IESO's area |
| P1 Model prices against published prices (local only) | – local only | never (MISO's terms) | – local only | – local only | – local only | – local only |
| Label | not matched | not matched | not matched | not matched | not matched | not matched |
| Blocking | N2, L2, S1, S2, S3, P1 | N2, L2, S1, S2, S3, P1 | N3, L2, S1, S2, S3, P1 | N1, N2, S1, S2, S3, P1 | N2, N3, L2, S1, S2, S3, P1 | N3, G1, L1, L2, S1, S2, S3, P1 |

- **What was measured** (the verifier on the network build of 2026-11-30, measured on 2026-12-01): the whole
  interconnection each market sits in, the Eastern network `east-osm` (the files' `case.id` is its build's own id,
  `ei-core`), or the Western network `west-osm` (`osm-west`) for CAISO, on a copy with EIA-860's operable units placed
  on buses and EIA-930's demand for the hour ending 2026-10-10 20:00 UTC as the load of each area both give a layer
  for. The other areas keep the network's own OpenStreetMap plants and its placeholder load, which is not a measured
  demand: 28,890 MW in the East (AEC, IESO, MHEB, NBSO, NSPI, SIKE, SPC and the stations no area claims) and 44,410 MW
  in the West ((unassigned), AESO, BCHA, BHBA, CEN, WACM and WAUW), a third of the Western solve's load. One DC-OPF and
  a DC power flow at its dispatch; S2 on each market's `<m>-ac-osm` case; N1 to N4 from the network build's own report.
  The figures describe that copy, not the cases as they ship. Each market's page gives every figure with its bar, and
  the command that measures it again.
- **Line ratings** on that copy follow the method each file states (`ratings.method`, quoted on each market's page):
  only a line with both ends in an area EIA-930 reports as a balancing authority (US areas only) takes a FERC Form 1
  rating, the circuit-mile median of its voltage class from the latest Form 1 report since 2020 of the utility with the
  largest EIA-861 retail sales in the US county whose centroid is nearest the line's midpoint, where that utility files
  Form 1 under a matching name; every other line keeps the case's own, typical rating. That is about a third of the
  line km of each network; no Ontario line takes one. A line's rating is that utility's class median, not its owner's.
- **S1 and S3 are one solve of the whole interconnection**, so the five Eastern markets share their status and
  whole-network figures, and the table gives each market's own area beside them. None of the East's branches over 30°,
  and none of the West's, has an end in a measured market's area: S1 fails on branches outside every measured market.
  S1 judges physical branches only: measured on a slice, its equivalent branches are counted and left out of the angle
  rule.
- **ERCOT's own checks** measure N1, N4, S1, S2 and L2 differently from the shared verifier's, so its column is not
  comparable cell by cell with the six; [ercot.md](ercot.md) says how each is measured.
- **MISO** is never price-verified: its terms forbid automated access and derivative works of its data, so the package
  has no automated download, and the price comparison is not to be run on MISO's files. It can be Matched at most.
- **IESO cannot be matched by this method.** G1, L1, L2 and N3 rest on EIA data, which stop at the border: EIA-860,
  EIA-861 and EIA-930 do not cover Ontario, and EIA-930's neighbour pairs cover US balancing areas only. Until the
  verifier takes IESO's own public generator and demand reports as an input, those checks stay not measured, and
  IESO stays not matched whatever the rest shows.
- **SPP** is judged on its Eastern footprint (EIA-930's SWPP) only: no check is judged on its western footprint, and no
  label applies to the West cases. Its file also reports the West build's own N1, N3 and N4 figures beside the East's,
  marked `judged: false`: reported, never judged (N1 0.88 of OpenStreetMap's route-km, 115 kV at 0.777; N3 6 of 7
  EIA-930 pairs, AZPS/SWPW missing). **CAISO** is measured on the CISO balancing area only, not the WEIM or EDAM
  participants.

## Where the data comes from

| Data | How it reaches you | Terms |
|---|---|---|
| The networks (a case per market) with their OpenStreetMap-placed plants | a data release separate from this repository, published as release 2026.12.01: each asset is pinned by SHA-256 in the package and `chatlmp markets fetch <m>` installs it, with the market's `verification.json` (the `east` and `west` assets with their network checks). A local build (`chatlmp markets build <m>`) is the alternative; it reads an OpenStreetMap power-network GeoPackage that this repository cannot make ([markets/data.md](data.md) says what it must hold) | ODbL 1.0, © OpenStreetMap contributors |
| EIA-860 generators, EIA-930 hourly demand and interchange, EIA-861 sales | EIA's files are not in the release: you download them from eia.gov, and a local build and the checks read them on your machine (`chatlmp markets verify` for PJM, MISO, SPP, NYISO, CAISO and IESO; `python -m chatlmp_market_ercot verify` for ERCOT). The release carries values derived from them: the area labels resting on EIA records and EIA-861 footprints (below), and what a case's page says it takes (the ERCOT case's generators, load and ties) | public domain |
| Census county data | the Census files are not in the release: you download the county gazetteer and the county population estimates (which the ERCOT build and every market's checks read) from the Census Bureau, and the same commands read them. The release carries values derived from them: the market footprints drawn over the Census counties (below), and what a case's page says it takes (the ERCOT case's county loads) | public domain |
| FERC Form 1 line statistics via PUDL (ERCOT case and every market's checks) | not in the release: a local ERCOT build and `chatlmp markets verify` read the PUDL table you download; the ERCOT case's ratings, where a line's owner files Form 1, and those of lines inside US areas in each market's checks, where the nearest county's largest utility files one, are derived from it | CC-BY-4.0 (https://creativecommons.org/licenses/by/4.0/): "FERC Form 1 data via Catalyst Cooperative's Public Utility Data Liberation project (PUDL), CC-BY-4.0" |
| Operator price, node, constraint and bid files | never shipped: you download them under the operator's terms and file them with `chatlmp pjm import --files <folder>` (or `miso`, `spp`, `nyiso`, `caiso`, `ieso`), which keeps them in `<data>/pjm/files`, `<data>/miso/archive`, `<data>/spp/files`, `<data>/nyiso/files`, `<data>/caiso/files` or `<data>/ieso/files`; ERCOT's price check reads the report you name (`python -m chatlmp_market_ercot verify --prices FILE`) | the operator's (below) |

None of these files is in git: [markets/data.md](data.md) has the release, the local build and the share-alike terms,
and [data.md](../data.md) lists every dataset Chat LMP uses.

Files you download from an operator can also relabel the areas of the network's substations on your machine, as a local
enrichment of a build (`--enrich`, [markets/data.md](data.md#your-own-operator-files)). The released networks never
use them, so their area labels rest on OpenStreetMap operator tags, EIA records, footprints drawn from EIA-861 and
the Census counties, and the graph alone.

## Operators' files and their terms

As quoted from each operator's terms when the packages were written; ERCOT's were read again on 2026-11-30. Check the
current terms before you download.

| Operator | What its terms say | What that means here |
|---|---|---|
| **ERCOT** | ERCOT's [Terms of Use](https://www.ercot.com/help/terms) (last updated 07/20/2023), item 5: "The publicly available contents of this website may be used, reproduced, and redistributed, provided that the contents are not modified and that you maintain all copyright and other notices contained in the contents, including this Agreement. Notwithstanding the foregoing, raw data provided in public portions of this website may be used, reproduced, and redistributed in compilations, charts, and analyses without maintaining such notices. ERCOT does not guarantee the accuracy of any such compilations, charts, or analyses." | you download the reports yourself; the package reads them. The core's default reserve requirements are a summary computed from the AS Plan reports ERCOT posts, an analysis of raw data under the item's second sentence. Its AS demand-curve parameters (`AORDC`) are four parameters reproduced unmodified from ERCOT's posted AORDC workbook ("AORDC Regression Fit Parameters for RTC+B Go-Live"), under the item's first sentence: ERCOT is named as their source, and its Terms of Use are linked here and in THIRD_PARTY.md |
| **PJM** | "Members may republish data, however non-members are specifically prohibited from republishing data" | you download PJM's files yourself; no row or figure from them ships |
| **MISO** | users may "not use any automated means, including … agents, robots, scripts, or spiders", and are "not permitted to … create derivative works of, distribute" | download by hand only; no automated download, and no price comparison to be run |
| **NYISO** | "Access to this Web site does not confer any license or ownership interest in either the form or content" | you download NYISO's files yourself; no row or figure from them ships |
| **SPP** | "Permission is implicitly granted to copy and distribute … (with appropriate citation) EXCEPT when such materials will be used, in whole or in part, within a commercial publication … Any commercial use of these materials requires prior, express written authorization" | you download SPP's files yourself; no row or figure from them ships. Chat LMP reads the clause's permission to copy and distribute "with appropriate citation" as covering the package's cited facts and short quotes from SPP's documents, each carried with its citation; this is the project's reading, not legal advice ([spp.md](spp.md)) |
| **CAISO** | "No material … may be copied, reproduced, republished … except (i) as authorized in these Terms of Use"; the materials "may be used by you provided that you keep intact all copyright, trademark and other proprietary notices and that you credit the California ISO" | you download CAISO's files yourself; no row or figure from them ships, and CAISO content you show must credit the California ISO |
| **IESO** | "you are granted a limited, non-exclusive, non-sublicensable, non-transferrable licence to use and reproduce the Content", provided IESO's notice is included on all reproductions | you download IESO's reports yourself; the package's IESO content carries the notice and is not under Apache-2.0 ([ieso.md](ieso.md)) |

What the repository does take from grid operators (the core's ERCOT reserve defaults and AS demand-curve parameters,
the parameter tables' facts from governing documents, file layouts, and a few names kept to read your files) is listed
under "Grid operators' content" in the repository's THIRD_PARTY.md.

## Coverage

The PJM, MISO, SPP (East), NYISO and IESO cases are slices of one Eastern Interconnection network, built from
OpenStreetMap's power lines in the United States and Canada; the CAISO and SPP West cases are slices of one Western
Interconnection network built the same way; ERCOT's case is its own interconnection, and its page says what it is
built from. Inside those networks only these markets have a case of their own: the Southeast, New England, the
Canadian provinces other than Ontario, and the Western balancing areas outside CISO and SPP West are part of a network
without a market case, and their area labels are weaker. Québec, Newfoundland and Labrador have no network.
