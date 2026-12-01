# ERCOT: the public reconstruction (`ercot-osm`)

> **Market cases are approximate public reconstructions.** The ERCOT case is built from public sources: the
> transmission network from OpenStreetMap, generators from EIA-860, load and interchange from EIA-930, ERCOT's
> footprint and county loads from EIA-861 and Census county data, and line ratings by owner and voltage class from FERC
> Form 1. It is not ERCOT's own network model, which is confidential, and ERCOT has not reviewed or endorsed it.
> Impedances are typical values by voltage class, and so are the ratings of lines whose owners file no Form 1; the area
> each substation belongs to, each line's owner, where each generator connects and how load is spread are inferred.
> Every shunt capacitor in the case is synthetic, added by a stated rule so that the AC power flow can be solved; none
> is real equipment. Results will differ from ERCOT's own studies and from published prices. Do not use it for
> operational, planning, investment or trading decisions. This page lists what was matched and verified, with the
> measured figures, and what was not.
>
> Network data © OpenStreetMap contributors, available under the Open Database License (ODbL) 1.0; the built network
> files are themselves offered under the ODbL. Generator, sales, load and interchange data from the U.S. Energy
> Information Administration (public domain). County data, population estimates and the Texas outline from the U.S.
> Census Bureau (public domain). FERC Form 1 data via Catalyst Cooperative's Public Utility Data Liberation project
> (PUDL), CC-BY-4.0. Series-capacitor sites from ERCOT's public revision requests PGRR120 and NPRR1280, and the
> circuit-mile yardstick from ERCOT's 2024 Long-Term System Assessment for the ERCOT Region (December 2024). No ERCOT
> data file is included, and the case reads none; the price check (P1), the back-cast and the forecast read ERCOT
> reports you download yourself, on your machine.

**What this case is.** A reconstruction of the ERCOT transmission network at 345, 138 and 69 kV from OpenStreetMap,
with generators placed from EIA-860 2025, the asynchronous ties scheduled from EIA-930, and one hour's load from
EIA-930 (2026-10-10, hour ending 17, local time). OpenStreetMap has no 115 kV line inside ERCOT's footprint, so the case
has no 115 kV bus. It is not ERCOT's model and is not endorsed by ERCOT. The package is `chatlmp-market-ercot` (the
repository's `markets/ercot`), a Chat LMP plug-in that adds the case; the core installs and runs without it.

**ERCOT is a case package, not a `markets` market.** The shared markets layer's commands (`chatlmp markets list`,
`markets guide`, `markets verify`) cover the markets whose rules it carries, and ERCOT's are not among them: with only
this package installed, `markets list` is empty. ERCOT's case opens like any other (`chatlmp dc|ac|opf --case
ercot-osm`), and this package's own commands build and measure it (`python -m chatlmp_market_ercot …`, below).

## Verification

From `markets/ercot/verification.json` (the shared markets schema, version 2), measured 2026-12-01 (UTC) by this
package's verifier on a build from an OpenStreetMap GeoPackage of October 2026, the path `chatlmp markets build ercot
--source <file>` takes, with every input of the table under "Build it", the two optional ones included. That
GeoPackage is not published. A build from a public `.osm.pbf` (below) gives slightly different figures, and so does
any other extract. A check that did not run says "not measured"; a failed check is named as failing. The file's
`reproduce` entry gives the command, and its `inputs` pin every file read: the EIA, Census and PUDL files by sha256,
and the extract's two tables by `content_sha256`, a hash of their rows (a parquet file's bytes change with the program
that writes it; its rows do not). EIA revises its EIA-930 files, so a later download of the same half-year can give
other figures.

**The published verdict needs both optional inputs.** A build runs without them, but the figures here were measured
with both. Without the Census county population estimates, the same build's footprint takes in more counties,
OpenStreetMap 115 kV lines that are not ERCOT's fall inside it, N1 fails at 115 kV and the case is **not matched**.
Without PUDL's Form 1 table it stays matched, but S1, S2 and S3 give other figures. Without both, S2 fails outright:
some buses stay below 0.9 pu even with the synthetic shunts. `python -m chatlmp_market_ercot inputs` lists both, with
what changes without each.

**What the labels mean.** Matched means the case is consistent with the public data it was built from
(OpenStreetMap's lines, EIA's generators, EIA-930's load and interchange). It does not mean its topology, impedances,
ratings, flows or prices match ERCOT's. Verified would add a solved case and prices compared over at least 24 hours,
with a hub price correlation of at least 0.70 and the published sign on at least 70% of hub spreads (the shared
verifier's bar). It is a label for your own machine only, since published prices never go into a shared file, and
this package's price check compares one hour, so it cannot give it.

**Checks that pass by construction** are marked so here and in the file (each entry's `by_construction`, listed under
`labels.by_construction`): L1 and L2 cannot fail; N3 holds whenever OpenStreetMap has a converter on each side; and of
S1's three parts, the balance (the case's dispatch is the build's own DC-OPF) and the one island (the build keeps only
the network connected to ERCOT's seed stations) hold by construction, while the 30° angle part can fail. ERCOT's own
verifier also measures some checks differently from the shared verifier the other markets use (each entry's
`figures.differs_from_shared_verifier`), so ERCOT's column is not comparable check for check with theirs.

| Check | Bar | Result |
|---|---|---|
| N1 Topology against OpenStreetMap: circuit-km per kV class inside the footprint (+3 km), the case's lines and the raw OSM ways clipped alike | ≥ 0.90 (a floor; a ratio above 1 is not judged) | **Passes**: 345 kV 0.961, 138 kV 0.959, 69 kV 0.968; no OSM 115 kV line lies in the footprint |
| N2 Against an official total: circuit-miles against the "over 54,100 miles of transmission lines" of ERCOT's 2024 Long-Term System Assessment for the ERCOT Region (December 2024, https://www.ercot.com/files/docs/2024/12/20/2024_ltsa_report.zip) | ≥ 0.85 | **Passes**: at most 0.951 (the published figure is a floor, and the report does not say circuit or route miles) |
| N3 Ties: EIA-930 neighbour pairs with a modelled tie | ≥ 90% | **Passes**, partly by construction: both pairs (CEN, SWPP), 4 asynchronous ties (three DC back-to-back and Laredo's variable-frequency transformer, an AC tie); a converter's neighbour is set by its latitude. 3 converters inside the search box have no ERCOT station within reach and are left out |
| N4 Area evidence | reported | 188 of 254 Texas counties are ERCOT's by EIA-861 sales weighted by population (method below) |
| G1 Generators: operable EIA-860 nameplate in balancing authority ERCO on a station bus within 25 km | ≥ 95% by MW, ≥ 90% per fuel | **Passes**: 2,176 of 2,185 units, 172,206 of 173,577 MW, 99.2% (gas 98.0%, every other fuel 100%). Operable includes standby (SB, 89.9 MW) and out-of-service units (OS 2,201.1 MW, OA 552.8 MW): all are placed, and the out-of-service ones are switched off. A unit counts on the nearest station bus at its grid voltage, else at any voltage |
| L1 Load equals EIA-930 demand for the hour | equal | **Passes, by construction**: 71,638 MW (the build spreads exactly that demand) |
| L2 Net interchange against EIA-930 | within 10% of EIA-930's interchange, or 1% of ERCOT's EIA-930 demand where that is larger (the shared bar) | **Passes, by construction**: 456 MW export against EIA-930's 456 MW, a gap of 0.0% of demand (the band is 716.4 MW, 1% of demand); the ties are fixed schedules from EIA-930's pair interchange for the same hour, so this checks only that EIA-930's pair and total files agree (no DC-OPF is involved) |
| S1 DC power flow at the dispatch | one island over all buses; generation equals load within 1 MW before the reference bus absorbs anything; no branch angle difference above 30° | **Passes**, partly by construction: one island and generation equals load, both by construction; largest branch angle difference 26.4°, the part that can fail (spread across the case 111.8°); 35 branches over their rating, at most 137.3% |
| S2 AC power flow at the dispatch (Newton, flat start, reactive limits) | converges at the matched injections, 0.9-1.1 pu | **Not a pass: AC converges only with synthetic reactive compensation** (the schema's qualified status, `converges_with_compensation`, which blocks "verified"), and the build sizes those shunts with its own AC solve. Without them the AC converges with 159 buses below 0.9 pu (lowest 0.854); with the synthetic shunts (14,846 MVAr at 2,945 buses, below) every bus is within 0.954-1.048 pu. `chatlmp ac --case ercot-osm` solves the case with them |
| S3 DC-OPF at fuel-based costs | optimal with no branch limit relaxed | **Fails: optimal only with 35 branch limits relaxed** at their penalty (67 binding), all on 138 kV lines rated 217 MVA: 26 take Oncor's Form 1 rating (its 138 kV median, which is also the typical value), 7 belong to operators that file no Form 1 and 2 lie in counties whose largest utility files none |
| P1 Model prices against published prices | at least 24 hours compared, on your machine: hub price correlation ≥ 0.70, and each hub's spread to HB_NORTH with the published sign in ≥ 70% of hub-hours (the shared bar) | **Not measured in this file.** It runs on your machine from ERCOT price reports you download (`verify --prices`, below), over the one hour the case is built for, so it is never judged; a document holding the result is marked `publishable: false` |

**Verdict: matched, not verified.** Every "matched" check passes: L1 and L2 wholly by construction, N3 and S1 in part.
The AC power flow is solved only with synthetic reactive compensation, the DC-OPF relaxes 35 limits on 138 kV lines,
and prices are not compared in this file.

## Gaps that remain, and why

- **One rating per owner and class.** Form 1 rows are not matched to lines, so every line of an owner and class takes
  that owner's median, and a line's owner is itself inferred (below). Oncor's 138 kV median equals the typical value,
  and 26 of the 35 limits the DC-OPF relaxes are on lines given Oncor's rating.
- **Lines whose owners file no FERC Form 1.** Municipal utilities, river authorities, electric cooperatives and the
  competitive transmission companies file no Form 1, and Texas-New Mexico Power's last Form 1 lines are from 2006. Their
  lines keep typical ratings by voltage class; 9 of the 35 relaxed limits are on them.
- **Congestion patterns, and so prices, are only partly reproduced.** Dispatch is a DC-OPF at the studio's
  fuel-based costs, on these ratings, with no unit commitment, offers or contingencies. West Texas export congestion
  and the price spreads between hubs depend on exactly what the gaps above leave out.
- **No real shunts or reactive devices.** The AC power flow needs synthetic compensation (below).
- **One hour, and the inferences.** County loads by population, units placed by coordinates, ties split equally,
  footprint coarse along the seams (below).

## How it is built, and its known gaps

- **County sales.** EIA-861 gives each utility's sales (its retail and delivery-company files) and the counties it
  serves, but not how much of each. Each utility's sales are spread over its listed counties in proportion to their
  population (the Census Bureau's county population estimates, Vintage 2024). Spreading them evenly, or by the
  OpenStreetMap substations in each county, put a large utility's sales on its sparsely populated edge counties.
- **Footprint.** A county is ERCOT's when at least half the sales spread onto it are ERCOT utilities'. A county's
  area is the Voronoi cell of its Census Gazetteer point within the Texas outline, widened 5 km on the Gulf side only.
  Below 345 kV the network build cuts untagged ways outside it. Coarse along the seams.
- **Line ratings by owner.** Each line takes its owner's FERC Form 1 rating for its voltage class: the circuit-mile
  median of that owner's transmission lines in its latest report year (2025 for all three; filings before 2020 are
  never used), a conductor rated at its ampacity (a power law through three ACSR conductors of Glover, Sarma and
  Overbye's Table A.4) times its subconductors.
  - **Owners with Form 1 ratings:** Oncor (345 kV 1,084 MVA, 138 kV 217, 69 kV 49), CenterPoint (345 kV 1,540,
    138 kV 434) and AEP Texas (345 kV 1,084, 138 kV 217, 69 kV 108).
  - **Oncor's bundles:** its 345 kV rows never state a bundle (CenterPoint's and AEP Texas's do), so they are read
    with the class's typical two subconductors: single conductors that size are not strung at 345 kV.
  - **High-temperature conductors** (ACSS) are rated like ACSR of their size, which understates them.
  - **Who owns a line:** its OpenStreetMap operator tag, where every tagged way names the same owner (27% of
    circuit-km); otherwise the utility with the largest population-weighted EIA-861 sales in its county (73%), a
    proxy that is often, not always, the owner.
  - **Coverage:** 81% of circuit-km takes an owner's Form 1 rating; the rest keeps the core's typical rating by class,
    because its owner files no Form 1 (17%), the owner has no Form 1 line of that class (1%) or its county is unknown
    (1%). Cables (underground lines OpenStreetMap tags as cables) keep the core's cable ratings, whoever owns them.
  - **Bundle tags:** where every OpenStreetMap way of a typically rated line carries a bundle tag (`wires`), the shared
    markets layer's rule scales its rating. The GeoPackage the measured build read carries no `wires` tag; an `.osm.pbf`
    does, so a build from one rates some lines this way.
  - **Impedances** are the core's typical values by class.
- **Transformers** are typical banks by pair of classes (two where a station's low side has three or more line
  circuits), raised by the shared markets layer's rule to what the low side serves: max(the typical count, min(4,
  ceil((0.5 × the low side's line ratings + the generating capacity at and below it) / the bank's MVA))). 150 of 536
  voltage pairs were raised, 780 banks to 944. FERC Form 1 bank counts would be better, but PUDL's public tables do
  not carry the substation schedule.
- **Ties** are OpenStreetMap's converter sites near an ERCOT station: three DC back-to-back ties and Laredo's, which
  OpenStreetMap names a VFT (a variable-frequency transformer: an asynchronous AC tie, not DC). Each is tied to the
  nearest station bus within 25 km and scheduled at EIA-930's interchange with its neighbour, split equally over that
  neighbour's sites (EIA-930 has no per-tie split). A tie OpenStreetMap does not tag as a converter is not in the case:
  at Eagle Pass, for one, OpenStreetMap maps only a 138 kV substation.
- **Load placement is inferred.** EIA-930 demand is spread over counties by their population-weighted EIA-861 sales
  (above), then over each county's 138 kV station buses (69 kV only where it has none) in proportion to the rating of
  the branches at each, at most 40% of it, the excess going to the nearest buses with room. Q = 0.2 P at every load.
- **Synthetic reactive compensation (a modelling assumption, not real equipment).** Public data has no shunts,
  capacitor banks or reactive devices, so the build adds them by a stated rule, as synthetic grids do:
  1. every load bus gets a switched shunt capacitor equal to its load's reactive demand (unity power factor at the
     bus), capped per bus at 30 MVAr at 69 kV, 100 MVAr at 138 kV and 300 MVAr at 345 kV;
  2. the AC power flow is solved along a ramp from 30% to 100% of the hour's load and dispatch, and at each step a
     bus below 0.95 pu with room under its cap gets another step (5 MVAr at 69 kV, 10 at 138 kV, 25 at 345 kV);
  3. when a step does not converge, a load bus still below 0.95 pu with its shunt at the cap is one the network
     OpenStreetMap shows cannot carry: its load moves to the nearest 138 kV station.

  In the measured build the third step moved no load. The shunts total 14,846 MVAr at 2,945 buses (84.2 MVAr at
  69 kV, 350 at 345 kV, the rest at 138 kV), almost all of it the power-factor step. Every shunt is recorded per bus
  as synthetic in the case (`bus_shunt_synthetic_mvar`, `bus_shunt_tier`).
- **Generators are EIA-860 units at their summer capacity**, read and placed by the shared markets layer
  (`chatlmp_markets.fleet`: the nearest station bus within ±15% of the plant's grid voltage, else of any voltage,
  within 25 km; a unit farther than that stays out of the case and counts against G1). Operating (OP) and standby (SB)
  units are switched on; out-of-service units (OS, OA) are placed but switched off: 25 units, 2,408.5 MW of summer
  capacity. Wind and solar are available at the hour's EIA-930 output share of their capacity. No unit commitment,
  ramp limits or offers.
- **Series capacitors:** at the 11 345 kV sites ERCOT's PGRR120 lists, 18 banks in all, the number NPRR1280 states for
  the 345 kV network. Neither document counts banks per site: those counts are inferred from OpenStreetMap's
  compensator objects, and each bank compensates half of one circuit's reactance on the site's longest circuits
  (also inferred).
- **Not modelled:** transformer taps, real shunts and switched capacitors, reactive devices, series-capacitor bypass,
  and any element OpenStreetMap does not map.
- **One hour.** The case is one snapshot; other hours need a rebuild with `--hour`.

## Build it

The data release's `ercot` asset holds the case: release `2026.12.01`
([release page](https://github.com/leonhong18/chatlmp/releases/tag/2026.12.01)). `chatlmp markets fetch ercot`
downloads it, checks its SHA-256 against the pin in the markets package and unpacks it into
`$CHATLMP_DATA/markets/ercot/`; the case's notice then carries the verification packed with the asset, its label
("matched") and what that label means. Or build the case yourself: everything below is a file you download, and the
build fetches nothing. This package keeps its own files in `$CHATLMP_DATA/market-ercot/`, outside the folder an
installed asset would replace.

| Input | Where it goes (under `$CHATLMP_DATA`) | Source and terms |
|---|---|---|
| Your OpenStreetMap file: an `.osm.pbf` that covers the box -107, 25.5 to -93, 36.6 (lon/lat), or a GeoPackage with the power layers | anywhere: `build --source <file>` cuts `lines.parquet`, `substations.parquet` and `plants.parquet` from it into `market-ercot/extract/` | an OpenStreetMap download, for example a North America extract cut to the box with `osmium extract -b -107,25.5,-93,36.6 <in.osm.pbf> -o ercot-box.osm.pbf`. © OpenStreetMap contributors, ODbL 1.0 |
| Census cartographic boundary file of the states, 2025, 1:500,000 (`cb_2025_us_state_500k.zip`) | anywhere: `outline <file>` writes the Texas outline, `market-ercot/extract/texas.wkb` | census.gov, public domain |
| EIA-860 2025 | `eia860/eia8602025.zip` | eia.gov, public domain |
| EIA-861 2025 | `eia861/f8612025.zip` | eia.gov, public domain |
| EIA-930 six-month BALANCE and INTERCHANGE files for the hour's half-year | `eia930/EIA930_BALANCE_<year>_<half>.csv`, `eia930/EIA930_INTERCHANGE_<year>_<half>.csv` | eia.gov (Hourly Electric Grid Monitor downloads), public domain |
| Census Gazetteer counties 2024 | `census/2024_Gaz_counties_national.zip` | census.gov, public domain |
| Census county population estimates, Vintage 2024 (optional for a build, which then weights by substations; the published verdict needs it, see "Verification") | `census/co-est2024-alldata.csv` | census.gov, public domain; credit the U.S. Census Bureau |
| PUDL `out_ferc1__yearly_transmission_lines_sched422.parquet` (optional for a build, which then keeps typical ratings; the published figures need it) | `pudl/` | Catalyst Cooperative's public PUDL data, CC-BY-4.0 |

From the repository root:

```
uv sync --package chatlmp-market-ercot
uv run --package chatlmp-market-ercot python -m chatlmp_market_ercot inputs     # what is missing, where it goes, where to get it
uv run --package chatlmp-market-ercot python -m chatlmp_market_ercot outline cb_2025_us_state_500k.zip
uv run --package chatlmp-market-ercot python -m chatlmp_market_ercot build --source ercot-box.osm.pbf   # --hour 2026-10-10T17
uv run --package chatlmp-market-ercot python -m chatlmp_market_ercot verify     # writes $CHATLMP_DATA/markets/verification/ercot.json
uv run --package chatlmp-market-ercot chatlmp dc --case ercot-osm               # or ac, opf
```

The `.osm.pbf` path was run on a box cut from a North America extract of October 2026: reading it took about two
minutes, and the build about 20 s. Later builds reuse the extract (`build` with no `--source`). `chatlmp markets build
ercot --source <file> [--inputs texas.wkb]` builds the same case the way a release asset is built, into the asset's
folder `$CHATLMP_DATA/markets/ercot/`; its `--inputs` is the Texas outline only, and any other file is refused. It
keeps the extract in its build folder, where `verify` finds it; to name it yourself:

```
uv run --package chatlmp-market-ercot python -m chatlmp_market_ercot verify --extract $CHATLMP_DATA/markets/.build-ercot/ercot/extract
```

N1, N3 and N4 need the extract the case was built from: `verify` uses the one the case's build report describes (its
tables' row counts and the outline), looked for beside the build, in that build folder and in this package's folder,
and measures nothing against another; without it those checks are "not measured" and the label is "not matched".

The build writes `case.npz`, `case.json` and `ATTRIBUTION.txt` (its sources and their terms) to
`$CHATLMP_DATA/market-ercot/`, with every file readable by others. The same inputs give the same files, byte for byte.
Those files are a derived database of OpenStreetMap: if you share them, share them under the ODbL with the
attribution, and keep them out of git.

**Which case `ercot-osm` opens.** An installed asset (fetched, or built with `chatlmp markets build ercot`) and this
package's own build can both be there. `ercot-osm` opens whichever was written last, so the build or fetch you ran
last is the case you open; `build` prints which folder it opens, and `inputs` names it too (`ercot_osm_opens`).

**Where `verify` writes.** To `$CHATLMP_DATA/markets/verification/ercot.json`, where the shared verifier writes every
market's, outside the asset's folder: fetching the asset again or `chatlmp markets build ercot` replaces that folder
and leaves the file alone (`--write FILE` writes elsewhere). Every result's notice quotes its label, and only while it
describes the case that is open (the same `case.fingerprint`); after a rebuild at another hour, the notice says the
case was not measured until you run `verify` again.

## Your own ERCOT files

The case itself reads no ERCOT file. P1 reads ERCOT's public price reports that you download yourself, on your
machine (the back-cast and the day-ahead forecast, in the next section, read more of them):

```
uv run --package chatlmp-market-ercot python -m chatlmp_market_ercot verify --prices <DAM SPP csv/zip or yearly xlsx>
```

It reads the DAM Settlement Point Prices (NP4-190-CD, the csv or the zip ERCOT serves it in) or the yearly Historical
DAM Load Zone and Hub Prices (NP4-180-ER workbook), takes the one hour the case is built for, and compares the case's
DC-OPF prices with the published hubs: HB_HOUSTON, HB_NORTH, HB_SOUTH, HB_WEST and HB_PAN. A case hub is the mean
price of its 345 kV buses in the hub's region, drawn by this package's own approximation (`prices.HUB_REGIONS`). It
reports, whatever the result, the correlation over the hubs, whether each hub's spread to HB_NORTH has the published
sign, and the mean absolute difference. It counts distinct hours compared, as the shared bar does (the same hour in
two files, or a repeated row, is one hour), and a file whose prices have no hour is refused. One hour is below the 24
hours the "verified" label needs. The document goes
to `$CHATLMP_DATA/markets/verification/ercot-local.json`, which no case notice quotes. A price file that does not hold
the case's hour is named with the days it does cover.

ERCOT's website Terms of Use (https://www.ercot.com/help/terms, item 5, quoted in the repository's THIRD_PARTY.md)
allow "raw data provided in public portions of this website" to be "used, reproduced, and redistributed in
compilations, charts, and analyses"; "ERCOT does not guarantee the accuracy of any such compilations, charts, or
analyses." A note made when the package was written also says the Data Access Portal's terms allow each report to be
downloaded at most three times in 12 months; that part was not checked against ercot.com, so read the current terms
yourself before you download a report or publish a figure from one. The verification file marks a document with a price result
`publishable: false`, so publishing one is a separate step you take, and nothing here downloads a report for you.

## The DAM back-cast and the day-ahead forecast

The package also carries ERCOT market tools that run on ERCOT's public reports you download yourself, on your machine.
They are Chat LMP's own models, not ERCOT's, and ERCOT has not reviewed or endorsed them; every result they print or
save carries that notice. Put your report files in `$CHATLMP_DATA/market-ercot/reports/` (any layout: each file is
recognised by the report token in the name ERCOT gives it), or name other folders in `CHATLMP_MARKET_ERCOT_REPORTS`.
The full guide, with every report each tool reads, is `markets/ercot/docs/dam.md` in the repository.

```
uv run --package chatlmp-market-ercot python -m chatlmp_market_ercot.backcast reports    # what your folders hold
uv run --package chatlmp-market-ercot python -m chatlmp_market_ercot.backcast flags      # 60-Day DAM Disclosure packages
uv run --package chatlmp-market-ercot python -m chatlmp_market_ercot.backcast day 2026-09-15 --hours 9-10
uv run --package chatlmp-market-ercot python -m chatlmp_market_ercot.backcast run --plan lambda
uv run --package chatlmp-market-ercot python -m chatlmp_market_ercot.backcast score
uv run --package chatlmp-market-ercot python -m chatlmp_market_ercot.forecast build       # first: your price files into tables
uv run --package chatlmp-market-ercot python -m chatlmp_market_ercot.forecast backtest
uv run --package chatlmp-market-ercot python -m chatlmp_market_ercot.forecast day        # the next Operating Day
uv run --package chatlmp-market-ercot python -m chatlmp_market_ercot.forecast constraints-day
uv run --package chatlmp-market-ercot python -m chatlmp_market_ercot.forecast physical   # needs the case built above
```

- **The back-cast** re-clears historical DAM hours from the 60-Day DAM Disclosure (NP3-966-ER) on a copper plate,
  energy and the five ancillary services together, and scores System λ, the clearing prices for capacity and dispatch
  against what ERCOT published, on the shared markets layer's back-cast harness. There is no network in it: a nodal
  re-clear would need ERCOT's binding constraints mapped onto the case's branches, and the case carries no ERCOT
  station or bus identity.
- **The forecast** gives the next DAM day's System λ, hub, load-zone and hub-spread prices from yesterday's and last
  week's prices and a ridge on lagged prices and ERCOT's day-ahead load forecast (EIA-930), every method scored on an
  as-of backtest; which constraints bind and how hard (from your NP4-191-CD history); and a physical simulation of the
  day on this case, at fuel-based costs, read at the hubs by this package's own approximation.
- Every command whose files are missing says which and stops. Every figure stays on your machine and is marked
  `publishable: false`; read ERCOT's current terms (above) before you publish one.
