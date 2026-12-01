# Third-party material

The code in this repository is licensed under Apache-2.0 (`LICENSE`, `NOTICE`). The files below are other people's
work, or derived from it, bundled under their own terms. Data the tools fetch or build at run time (the cases, the
test models, the basemap) is never in the repository; its sources and terms are in the repository's `docs/data.md`.
The few values the code itself takes from such data are listed below too ("OpenStreetMap values in the code", "Grid
operators' content"). (Paths here are from the repository root, and none is a link, so that the copy of this file in
`frontend/` reads the same.)

## Fonts

Bundled under the SIL Open Font License 1.1: the font files in `frontend/public/ui-fonts/`, unmodified, and, in
`frontend/public/fonts/`, the map's glyphs, converted from the same fonts into MapLibre's SDF glyph sets (PBF
ranges), which the OFL counts as a modified version. Each glyph stack goes with one theme and its UI font
(`frontend/src/themes/themes.ts`): `lw-reg` and `lw-bold` with Live Wire's Saira, `tr-semi` and `tr-xbold` with
Transit's Overpass, `th-med` and `th-semi` with Thermal's IBM Plex Sans Condensed. Each licence text, with its
copyright notice, is in `frontend/public/licenses/`.

| Font | Copyright | Licence file |
|---|---|---|
| Saira | Copyright 2020 The Saira Project Authors (https://github.com/Omnibus-Type/Saira) | `Saira-OFL.txt` |
| Overpass | Copyright 2021 The Overpass Project Authors (https://github.com/RedHatOfficial/Overpass) | `Overpass-OFL.txt` |
| IBM Plex Mono | Copyright © 2017 IBM Corp. with Reserved Font Name "Plex" | `IBMPlexMono-OFL.txt` |
| IBM Plex Sans Condensed | Copyright © 2017 IBM Corp. with Reserved Font Name "Plex" | `IBMPlexSansCondensed-OFL.txt` |

## PyPSA example networks (test fixtures)

`tests/fixtures/pypsa/ac-dc-meshed/` and `tests/fixtures/pypsa/storage-hvdc/` are PyPSA v1.2.4's own example networks
(`examples/networks/`), redistributed unmodified. © PyPSA Contributors, licensed under the Creative Commons Attribution
4.0 International licence (CC-BY-4.0, https://creativecommons.org/licenses/by/4.0/) per PyPSA's `REUSE.toml`. The
source URLs and SHA-256 of every file are in `tests/fixtures/pypsa/SOURCE.txt`. No PyPSA code is copied here.

## Files derived from the sample cases

These files are this project's own, computed from or written against the public sample cases. None holds a copy of a
case file:

- `tests/fixtures/agent/*.json`: pinned results (summaries and top rows, with element numbers and names) of solves of
  `ieee118`, `ieee300` and `texas2k`.
- `tests/fixtures/qlimits/*.json`: reference AC voltages, angles and reactive-limited units of the same three cases.
- `tests/fixtures/psse/texas2k_demo.{con,mon,sub}`: hand-written PSS/E contingency, monitor and subsystem files that
  name Texas2k's buses, branches and areas by number.
- `examples/timeseries/texas2k-day.csv` (also bundled in the wheel): a made-up hourly day over Texas2k's area names.

Texas2k (ACTIVSg2000) is a synthetic grid that Texas A&M University researchers provide "free for commercial or
non-commercial use"; cite Birchfield et al., "Grid Structural Characteristics as Validation Criteria for Synthetic
Networks," IEEE Trans. Power Systems 32(4), 2017. The IEEE 118- and 300-bus cases are the IEEE test cases as
MATPOWER distributes them. MATPOWER's LICENSE (version 8.0) says of its case files only: "The MATPOWER case files
distributed with MATPOWER are not covered by the BSD license. In most cases, the data has either been included with
permission or has been converted from data available from a public source." The terms of the IEEE data themselves are
not known to this project. The fixtures above take from those two cases only their bus and branch numbers and names,
beside this project's own solved results. The case files themselves are fetched by `scripts/fetch_cases.py` and never
redistributed (`docs/data.md`).

## Market data (a separate data release)

The market packages under `markets/` read network data published as a separate data release, never in git: release
2026.12.01 (https://github.com/leonhong18/chatlmp/releases/tag/2026.12.01), whose assets are pinned by SHA-256 in the
markets package and installed by `chatlmp markets fetch` (`docs/markets/data.md`). Each asset carries its own
`ATTRIBUTION.md`. The release's cases, and the checks whose results each market package records in its
`verification.json`, are built from these sources, on their terms:

| Source | What the built cases and the checks take from it | Terms |
|---|---|---|
| OpenStreetMap | the transmission network (lines, substations, transformers) and plant locations | © OpenStreetMap contributors, available under the Open Database License (ODbL 1.0, https://opendatacommons.org/licenses/odbl/1-0/). The built network files are a derived database and are themselves offered under the ODbL, with this attribution; maps and results made from them are produced works and carry the credit "© OpenStreetMap contributors, ODbL", linked to https://www.openstreetmap.org/copyright |
| U.S. Energy Information Administration (EIA-860, EIA-861, EIA-930) | in every case, evidence for the substations' areas (EIA-860 plant records) and the market footprints (EIA-861 service territories); in the ERCOT case also its generators (EIA-860), its load (EIA-930 demand, spread by EIA-861 sales) and its tie schedules (EIA-930 interchange); in every market's checks, the generators and load placed on a copy of the network, in US areas only | public domain: "government publications are in the public domain and are not subject to copyright protection" (EIA's copyright and reuse page). Credit, in the form that page asks for, with the publication date of the EIA release used: "Source: U.S. Energy Information Administration (<publication date>)". The data release's assets give EIA-861's publication date (2026-10-07, for its 2025 data) and, for EIA-860 and EIA-930, the year 2026, as no exact day was on record when they were packed |
| U.S. Census Bureau | county data: Gazetteer points, for the market footprints and ERCOT's county cells; county population estimates, which weight ERCOT's county loads | public domain (a U.S. Government work); its TIGER files ask that the U.S. Census Bureau be acknowledged |
| FERC Form 1 via Catalyst Cooperative's PUDL | line ratings by owner and voltage class, derived from the utilities' transmission-line statistics (schedule 422): the ERCOT case's ratings, and, in every market's checks, the ratings of the lines in US areas whose owner files Form 1 | Creative Commons Attribution 4.0 (CC-BY-4.0, https://creativecommons.org/licenses/by/4.0/), as PUDL publishes its data (https://catalyst.coop/pudl/). Credit: "FERC Form 1 data via Catalyst Cooperative's Public Utility Data Liberation project (PUDL), CC-BY-4.0 (https://creativecommons.org/licenses/by/4.0/)"; the ratings are derived from it (aggregated by owner and voltage class), not copied |

No grid operator's data file is in the repository or in the release, and no row of one apart from the values
"Grid operators' content" below lists (ERCOT's four AORDC parameters, reproduced unmodified, among them): operator files are
read on the user's own machine from the user's own downloads (`docs/markets/index.md`). What the repository does carry
from grid operators is listed in "Grid operators' content" below.

## OpenStreetMap values in the code

A market's hand-written build configuration names a few OpenStreetMap values, a small extract kept with the code that
uses it:

- the ERCOT package (`markets/ercot`): the OpenStreetMap object ids of ERCOT's DC-tie yards and series-capacitor sites;
- the shared markets package (`markets/common`): converter-station names as OpenStreetMap spells them, the positions of
  DC ties and DC-link ends taken from OpenStreetMap stations (rounded), operator-tag rules written against the operator
  tags OpenStreetMap carries, and a few region-outline vertices placed against OpenStreetMap's substations;
- every market package's `verification.json`: circuit lengths per voltage class measured on OpenStreetMap's lines in
  the market's footprint, or ratios computed from them.

`docs/osm-region.md` lists every place. These values are credited "© OpenStreetMap contributors, ODbL 1.0" (the Open
Database License 1.0, https://opendatacommons.org/licenses/odbl/1-0/). The project treats them as a small set of facts,
kept with the code that uses them and credited under the ODbL's attribution terms, here and in the NOTICE of each
package that holds them.

## Grid operators' content

ERCOT, PJM, MISO, SPP, NYISO, CAISO and IESO are named in this repository only to say which market a package or case
is about. Chat LMP is not affiliated with or endorsed by any of them, and uses none of their logos.

The repository holds no grid operator's data file, and no row of one beyond ERCOT's four AORDC parameters below,
reproduced unmodified. What it does take from grid operators, and from
others who publish about their markets, is this, each under its publisher's terms:

- **ERCOT, in the core.** Two sets of values in `packages/solver/src/chatlmp/engine/`:
  - `reserves.py` `PLAN_2026`, the SCOPF's default ancillary-service requirements: a summary computed from the AS
    Plan reports ERCOT posts on its public website (the median hourly quantity of each product over 2026). It is an
    analysis of raw data on ERCOT's public website, which item 5 below lets anyone redistribute without ERCOT's
    notices.
  - `asdc.py` `AORDC`, the four fit parameters of the AS demand curves (μ* and σ* at each value of lost load),
    reproduced unmodified from ERCOT's posted "AORDC Regression Fit Parameters for RTC+B Go-Live" workbook. They are
    ERCOT's contents, redistributed under item 5's first sentence: unmodified, with ERCOT named as their source and
    ERCOT's Terms of Use, the Agreement that sentence names, at https://www.ercot.com/help/terms.

  The core also restates a few rules and conventions from ERCOT's Nodal Protocols, each cited by section where the code
  uses it, such as the day-ahead network-constraint penalties of Section 22, Attachment P (the SCOPF's default
  violation prices).

  ERCOT's Terms of Use (https://www.ercot.com/help/terms, last updated 07/20/2023), item 5: "The information presented
  on this website has been compiled by or for ERCOT for general information purposes only. The publicly available
  contents of this website may be used, reproduced, and redistributed, provided that the contents are not modified
  and that you maintain all copyright and other notices contained in the contents, including this Agreement.
  Notwithstanding the foregoing, raw data provided in public portions of this website may be used, reproduced, and
  redistributed in compilations, charts, and analyses without maintaining such notices. ERCOT does not guarantee the
  accuracy of any such compilations, charts, or analyses."
- **ERCOT, in the ERCOT package (`markets/ercot`).** Its network module restates two facts from ERCOT's revision
  requests: the list of transmission-owner series-capacitor sites in Planning Guide Revision Request 120 (PGRR120),
  and the count of series capacitors in the 345 kV network that Nodal Protocol Revision Request 1280 (NPRR1280) states;
  how many banks sit at each site is this project's own inference. Its `verification.json` uses ERCOT's published
  circuit-mile total as a yardstick (next bullet).
- **Published totals used as yardsticks.** Where a published total is on hand, a market package's `verification.json`
  compares the network's circuit length with it, restated with its source: NYISO's 2026 Gold Book (Table VI-2,
  circuit-km by voltage class), SPP's Fast Facts (line miles), ERCOT's 2024 Long-Term System Assessment (circuit miles)
  and Hydro One's 2023 Management's Discussion and Analysis (circuit-km).
- **The market packages' parameter tables.** Each market package's parameter tables restate facts from that
  operator's governing documents (tariffs, protocols, market rules, manuals, business practice manuals and Readers'
  Guides) and, in places, from other public documents about its market: FERC orders, market-monitor and regulator
  reports, stakeholder presentations and white papers, and the operator's public web pages. Each row cites the
  document it comes from, and a few carry short quotations. Some rows are published statistics rather than rules: the
  SPP package's tables hold figures from SPP's Market Monitoring Unit's State of the Market reports (for example
  `markets/spp/src/chatlmp_spp/params/observed.csv`) and from SPP's Fast Facts page
  (`markets/spp/src/chatlmp_spp/params/footprint.csv`). No row's value is read from an operator's data file; the names
  below are the one exception.
- **MISO, in the MISO package (`markets/miso`).** MISO's website terms forbid automated access. The MISO governing
  documents and terms page, the MISO stakeholder decks and MISO's November 2024 shortage-pricing white paper that the
  package's rows cite were read from copies first obtained by an automated download, before MISO's terms were read.
  None of those copies is in the repository; `markets/miso/docs/sources.md` lists the documents.
- **File layouts.** The market packages' readers know the names and layouts of the operator files they read (report
  names, sheets, column names, codes and labels), so that they can read the user's own downloads; they carry no values
  from those files. One such convention is in the core: the SCOPF treats a monitored row whose station kV is 0 or 1 as
  a generic (interface) constraint, as ERCOT's posted shadow-price report (NP4-191) marks such rows
  (`packages/solver/src/chatlmp/engine/scopf.py`).
- **Names from operators' files.** A few names an operator uses in its own posted files are kept only so that a reader
  recognises them in the user's own file: NYISO's zone, external-zone, proxy-bus and reference-row names, listed in its
  parameter tables with that source.
- **IESO, in the IESO package (`markets/ieso`).** The values and quotations it takes from the IESO's documents,
  wherever they sit in the package (its parameter tables and their key list, its source list, its guide, market notes,
  docstrings, tests and UI extension), are not licensed under Apache-2.0, and the package's licence expression says so
  (`Apache-2.0 AND LicenseRef-IESO-Terms-of-Use`). They remain under the IESO's Terms of Use, which grant "a limited,
  non-exclusive, non-sublicensable, non-transferrable licence to use and reproduce the Content", provided that this
  notice is included on all reproductions: "Copyright © 2004-2026 Independent Electricity System Operator, all rights
  reserved. This information is subject to the Terms of Use set out in the IESO’s website (www.ieso.ca)". The package
  reproduces them with that notice (`markets/ieso/NOTICE`).

## Screenshots

The map in the screenshots in `docs/screenshots/` is drawn on a Protomaps basemap, rendered from OpenStreetMap data:
© OpenStreetMap contributors (https://www.openstreetmap.org/copyright), available under the Open Database License
(ODbL 1.0). The images are produced works of that data: wherever one of them is shown, show the credit
"© OpenStreetMap contributors, ODbL", linked to https://www.openstreetmap.org/copyright, as the documentation's captions
do. The grid drawn over the map is a case's (docs/data.md gives each case's terms).

## Dependencies

Python dependencies are installed by `uv sync` (or with the package, by `uv tool install`) and JavaScript dependencies
by `npm install`. None is in this repository or in the Python wheels (`chatlmp`, `chatlmp-solver`, `chatlmp-agent`,
`chatlmp-server`, the market packages), and each carries its own licence. The one exception is the `chatlmp-ui` wheel,
which carries a built UI and so the JavaScript dependencies bundled into it (the last note). Two notes:

- **Copyleft licences among the runtime dependencies.** Some packages a running Chat LMP installs are licensed, wholly
  or in part, under licences with conditions on redistribution:
  - MPL-2.0: `certifi` (MPL-2.0; through pyproj, pyogrio and netCDF4), `tqdm` (MPL-2.0 AND MIT; through linopy, which
    PyPSA uses) and `orjson` (MPL-2.0 AND (Apache-2.0 OR MIT), as its own metadata states; `chatlmp-server` requires
    it).
  - GPL-2.0-or-later: `Levenshtein`. PyPSA (MIT) requires it and imports it on every `import pypsa`. Chat LMP builds
    every case as a PyPSA network, so a running Chat LMP loads it, though no module of this project imports it by name.
  - Native libraries inside the binary wheels: shapely's bundle GEOS (LGPL-2.1); scipy's bundle the GCC runtime
    libraries libgfortran and libgcc_s (GPL-3.0-or-later WITH GCC-exception-3.1) and libquadmath (LGPL-2.1-or-later);
    netCDF4's macOS wheel (netCDF4 comes through PyPSA) bundles GNU libiconv (LGPL). That is what the macOS wheels a
    `uv sync` installs hold; each platform's wheels bundle their own set, which each wheel's licence files list.

  None is modified or copied here. Anyone who redistributes an installed environment, a container image or a frozen
  build that includes them must meet each one's licence for it.
- **A built UI.** A checkout holds no JavaScript dependency. `npm --prefix frontend run build` writes `frontend/dist/`
  (git-ignored; the API serves it when it exists, and the `chatlmp-ui` wheel packs it as `chatlmp_ui/dist`), which
  bundles the UI's runtime dependencies: MapLibre GL JS and pmtiles (BSD-3-Clause), Preact, `@preact/signals`,
  `@preact/signals-core` and `fflate` (MIT), and `d3-contour` and `d3-array` (ISC). The build copies
  `frontend/public/licenses/` (the fonts' licences) and writes two files beside them, both set up in
  `frontend/vite.config.ts`:
  - `dist/licenses/dependencies.md`: the licence text of each npm package the bundle imports (Vite's `build.license`
    option). It has one entry per package, so it shows MapLibre's own licence only, and pmtiles' entry has no text,
    because pmtiles' npm package ships none.
  - `dist/licenses/inlined.md`: the notices of the libraries MapLibre GL JS carries inlined in its prebuilt bundles,
    and pmtiles' BSD-3-Clause text. The build reads the inlined packages from MapLibre's own source maps and each
    notice from that package, and stops if one is missing. For MapLibre 6.14.0 they are `@mapbox/point-geometry`,
    `@maplibre/geojson-vt`, `@maplibre/maplibre-gl-style-spec`, `earcut`, `kdbush`, `potpack`, `quickselect` and
    `tinyqueue` (ISC); `@mapbox/tiny-sdf` and `@mapbox/unitbezier` (BSD-2-Clause); `@mapbox/vector-tile` and `pbf`
    (BSD-3-Clause); `@maplibre/vt-pbf`, `bidi-js`, `gl-matrix` and `murmurhash-js` (MIT); and `@maplibre/mlt` (MIT OR
    Apache-2.0). pmtiles' npm package states only its licence and its author, so the file gives the standard
    BSD-3-Clause text under the holder the package names; the project's own copy is in its repository,
    https://github.com/protomaps/PMTiles.

  Anyone who distributes a built `frontend/dist/`, or a `chatlmp-ui` wheel made from it, must keep both files with it.
