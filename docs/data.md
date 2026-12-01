# Data, sources and terms

*Part of the [Chat LMP documentation](index.md).*

Chat LMP uses public data only: no CEII or NDA network models, no proprietary files, no logins. All
data lives outside the repository in `$CHATLMP_DATA` (default the platform's user data directory: `~/Library/Application Support/chatlmp` on macOS, `~/.local/share/chatlmp` on Linux).
Settings can also live in the per-user settings file ([architecture.md](architecture.md#environment-variables)).
Apart from the rows marked "in git" and the market packages' data release (release 2026.12.01), nothing below is
distributed with Chat LMP: the commands under the table fetch or build it on your machine, and uploads and caches are
made as you work.
A plug-in package's data is in its own guide, which `chatlmp doctor` names for each of its inputs; the market
packages' is in [markets/data.md](markets/data.md).

| Item | Location | Source | Terms |
|---|---|---|---|
| Texas2k (ACTIVSg2000, June 2016) | `cases/texas2k/Texas2000_June2016.{m,AUX,RAW}` | Texas A&M Electric Grid Test Case Repository, the "previous version" Google Drive link on the [ACTIVSg2000 page](https://electricgrids.engr.tamu.edu/electric-grid-test-cases/activsg2000/) (no form). sha256 of the zip `82c25e3f…08ba7`. | "This power system dataset is synthetic and does not represent any actual grid. It is provided by Texas A&M University researchers free for commercial or non-commercial use." Cite Birchfield et al., "Grid Structural Characteristics as Validation Criteria for Synthetic Networks," IEEE Trans. Power Systems 32(4), 2017. The current version is distributed through an email form; this project uses the previous version, which needs none. |
| IEEE 118-bus | `cases/ieee118/case118.m` | MATPOWER 8.0 `data/case118.m` | IEEE test case as distributed with MATPOWER. MATPOWER's LICENSE covers its code (BSD-3-Clause) and says only that the case files are not covered by it and were, "in most cases", included with permission or converted from public data; the IEEE data's own terms are not known to this project. Fetched on demand, never redistributed; the test fixtures hold only its bus and branch numbers and names beside solved results (the repository's THIRD_PARTY.md) |
| IEEE 300-bus | `cases/ieee300/case300.m` | MATPOWER 8.0 `data/case300.m` | as above |
| Basemap | `basemap/texas.pmtiles` (415 MB) | Extract (bbox −108.5, 24.5, −92.0, 37.5) of a North America Protomaps archive (`scripts/extract_basemap.sh <source.pmtiles>`; any Protomaps North America or planet build: [below](#basemap)) | © OpenStreetMap contributors (ODbL); Protomaps basemap |
| UI fonts and map glyphs | `frontend/public/{ui-fonts,fonts}` (in git, 2.7 MB) | Copied from the [North America Grid map](https://github.com/leonhong18/north-america-grid) (same author) | Saira, Overpass, IBM Plex: SIL Open Font License (`frontend/public/licenses/`) |
| PSS/E importer test files | `cases/psse-tests/{matpower,powermodels,veragrid}/` | MATPOWER 8.1 `lib/t`, PowerModels.jl v0.21.7 `test/data`, VeraGrid `src/tests/data/grids/RAW` via `scripts/fetch_test_models.py` (sha256 pinned) | MATPOWER's case and test files are outside its BSD-3-Clause code licence; PowerModels.jl BSD (its test data's origins unstated); VeraGrid MPL-2.0 code, its grid files' terms unstated. Fetched on demand for local tests, never redistributed or committed |
| CGMES conformity test models | `cases/cgmes/<model>/` (≈ 400 MB with the two official packages) | ENTSO-E's official test-configuration packages (v2.4.15 v4.0.3 and v3-0-3, linked on [entsoe.eu](https://www.entsoe.eu/data/cim/cim-conformity-and-interoperability/), no login) and pandapower's mirror, via `scripts/fetch_test_models.py` | CC BY-NC-SA 4.0 (non-commercial, attribution and share-alike: the licence file the v3-0-3 package ships; the v2.4.15 package has none of its own, and its models carry ENTSO-E's disclaimer: "Any use of the test configurations (models), documents and application profiles shall include a reference to ENTSO-E", per the [ENTSO-E page](https://www.entsoe.eu/data/cim/cim-conformity-and-interoperability/)), provided "as it is" by ENTSO-E. Local testing only: never redistributed or committed. |
| PyPSA example networks (test fixtures) | `tests/fixtures/pypsa/{ac-dc-meshed,storage-hvdc}/` (in git, 27 small CSV files, sha256 and the licence notice in `SOURCE.txt`) | PyPSA v1.2.4's own examples [`ac-dc-meshed`](https://github.com/PyPSA/PyPSA/tree/v1.2.4/examples/networks/ac-dc-meshed) and [`storage-hvdc`](https://github.com/PyPSA/PyPSA/tree/v1.2.4/examples/networks/storage-hvdc), unmodified | CC-BY-4.0, © PyPSA Contributors (PyPSA's REUSE.toml licenses `examples/**.csv` so; its code is MIT) |
| PyPSA's SciGrid-DE example | `cases/pypsa-examples/scigrid-de/` (0.8 MB) | the same repository via `scripts/fetch_test_models.py pypsa` (sha256 pinned) | CC-BY-4.0, © PyPSA Contributors |
| ERCOT's AS Plan summary and AS demand-curve parameters (the SCOPF's reserve defaults) | in git: `PLAN_2026` in `packages/solver/src/chatlmp/engine/reserves.py`, `AORDC` in `engine/asdc.py` | a summary computed from the AS Plan reports ERCOT posts (the median hourly quantity of each product over 2026), and the four fit parameters of ERCOT's posted "AORDC Regression Fit Parameters for RTC+B Go-Live" workbook, reproduced unmodified | [ERCOT's Terms of Use](https://www.ercot.com/help/terms), item 5. The summary is an analysis of raw data, which "may be used, reproduced, and redistributed in compilations, charts, and analyses without maintaining such notices"; the four parameters are ERCOT's contents, redistributed unmodified with ERCOT named as their source and its Terms of Use, as the item's first sentence allows (the repository's THIRD_PARTY.md quotes the item in full) |
| Market networks (market packages only) | `markets/<m>/` | the market packages' data release, published as [release 2026.12.01](https://github.com/leonhong18/chatlmp/releases/tag/2026.12.01): each asset is pinned by SHA-256 and `chatlmp markets fetch <m>` installs it; a local build is the alternative, and reads an OpenStreetMap power-network GeoPackage that this repository does not yet tell you how to make ([markets/data.md](markets/data.md)) | © OpenStreetMap contributors, Open Database License (ODbL) 1.0: the built network files are offered under the ODbL, and anything shown from them carries the credit "© OpenStreetMap contributors, ODbL", linked to [openstreetmap.org/copyright](https://www.openstreetmap.org/copyright). Not the operators' models, and endorsed by none ([markets/index.md](markets/index.md)) |
| OpenStreetMap values in the market packages' code (market packages only) | in git: a few object ids, station names, tag values and rounded station positions in the market build configurations, and the lengths measured on OpenStreetMap's lines in each `markets/<m>/verification.json`; [osm-region.md](osm-region.md) lists every place | written for this project against OpenStreetMap | © OpenStreetMap contributors, Open Database License (ODbL) 1.0; credited in the repository's THIRD_PARTY.md and in the NOTICE of each package that holds them |
| EIA-860, EIA-861 and EIA-930 (market packages only) | the files are never distributed: you download them from eia.gov for a local build or a market's checks. Values derived from them (area labels and footprints; the ERCOT case's generators, load and ties) are in the built cases, which the data release carries, and the market checks place their generators and load on a copy of the network | U.S. Energy Information Administration | public domain: "government publications are in the public domain and are not subject to copyright protection". Credit, with the publication date of the EIA release used, as EIA's copyright and reuse page asks: "Source: U.S. Energy Information Administration (<publication date>)". The data release's assets give EIA-861's publication date and, for EIA-860 and EIA-930, the year, as no exact day was on record when they were packed ([markets/data.md](markets/data.md#sources-and-terms)) |
| Census county data (market packages only) | the files are never distributed: you download the county gazetteer (and, for ERCOT, the county population estimates) from the Census Bureau. Values derived from them (the market footprints; the ERCOT case's county loads) are in the built cases | U.S. Census Bureau | public domain (a U.S. Government work); its TIGER files ask that the Census Bureau be acknowledged |
| FERC Form 1 line statistics (market packages only) | the file is never distributed: a local ERCOT build and every market's checks (`chatlmp markets verify`) read the PUDL table you download; the ERCOT case's line ratings, and the ratings of the lines in US areas whose owner files Form 1 in each market's checks (the figures each `markets/<m>/verification.json` records), are derived from it | [Catalyst Cooperative's Public Utility Data Liberation project (PUDL)](https://catalyst.coop/pudl/) | [Creative Commons Attribution 4.0](https://creativecommons.org/licenses/by/4.0/) (CC-BY-4.0). Credit: "FERC Form 1 data via Catalyst Cooperative's Public Utility Data Liberation project (PUDL), CC-BY-4.0 (https://creativecommons.org/licenses/by/4.0/)"; the ratings are derived from it (aggregated by owner and voltage class), not copied |
| Operator price, node and constraint files (market packages only) | wherever you keep them, read in place | each operator's public site, downloaded by you | each operator's own terms ([markets/index.md](markets/index.md#operators-files-and-their-terms)); never distributed with Chat LMP |
| Uploaded models | `uploads/<id>/` | whatever the user opens with "Open case…" | the user's own; may be confidential (CEII) and never leave this machine |
| Layout cache | `cache/layout-*.json` | computed (Kamada-Kawai) | — |

Rebuild everything with:

```
uv run python scripts/fetch_cases.py                 # Texas2k, IEEE 118 and IEEE 300
uv run python scripts/fetch_test_models.py           # the importers' test models (optional, about 400 MB)
scripts/extract_basemap.sh <north-america.pmtiles>   # or set CHATLMP_BASEMAP_SOURCE
```

## Basemap

The map's background is the core's one input (`chatlmp doctor` reports it as `basemap`): a Texas extract of a
[Protomaps](https://docs.protomaps.com/basemaps/downloads) basemap (© OpenStreetMap contributors). Download a North
America or planet build from Protomaps (copy it to your own storage; do not hotlink) and cut the Texas box out of it
with the [`pmtiles` CLI](https://docs.protomaps.com/pmtiles/cli):

```
scripts/extract_basemap.sh <north-america.pmtiles>   # writes $CHATLMP_DATA/basemap/texas.pmtiles
```

`CHATLMP_BASEMAP_SOURCE` names the source archive when no argument is given, and `CHATLMP_BASEMAP` points the app at
another `.pmtiles` file ([architecture.md](architecture.md#environment-variables)). Without one the map draws lines and
stations on a plain background. A plug-in's inputs are in its own guide, which `doctor` names for each.

## Modelling choices that change numbers

- **Generator costs.** The June-2016 Texas2k file gives every unit the same placeholder cost
  (10 $/MWh + 0.01 $/MW²h), so an OPF would only redistribute flow. Chat LMP's default "studio" costs
  are a documented fuel table (`packages/solver/src/chatlmp/model/costs.py`): nuclear ≈ $9, coal ≈ $24, gas $24–60
  depending on unit size (combined cycles vs peakers), hydro $6, wind ≈ $0.5/MWh, with a deterministic
  ±$1.5 spread and marginal cost rising ~15% across each unit's range. The case-file costs are one toggle
  away (`cost_model: "case"`).
- **OPF offers.** Each unit's cost curve becomes a 4-segment piecewise-linear offer, so the DC-OPF is an
  LP with exact simplex duals.
- **Wind.** The file's wind Pmax is nameplate (12.7 GW) while the case dispatches 5.0 GW. Chat LMP
  treats the case dispatch as available wind (Pmax = dispatch, Pmin = 0) and keeps nameplate for the
  wind-availability control. At 98% of nameplate and above, AC power flow with reactive limits has no solution
  on this 2016 synthetic grid (voltage collapse in West Texas); DC and the DC-OPF still solve.
- **Ratings.** Branch loading uses RATE_A. IEEE 118/300 carry no ratings, so the UI colours their
  branches by flow relative to the largest flow.
- **LMPs** are lossless (λ − Σ shift factor × shadow price), like ERCOT's
  published prices, with λ the reference-bus price.
