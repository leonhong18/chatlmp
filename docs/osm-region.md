# Building a region from OpenStreetMap

A power market's real network model is restricted, so a public study case has to be rebuilt from public data.
`chatlmp.osm_region` does that for any region: it reads OpenStreetMap's power layers from a file you supply, cleans them
into a connected network, gives every line and transformer typical parameters by voltage class, and hands back a studio
case.

```
uv run python -P -m chatlmp.osm_region build REGION.yaml --source FILE.gpkg --out DIR
```

(`-P` keeps the working directory, which may hold downloaded files, off the import path: docs/security.md.)

`DIR` gets `extract/` (a snapshot, re-read on the next run unless you pass `--refresh`), `case.npz`, `case.json` and
`report.json`, which has line kilometres and substations by voltage class, what each rule removed, and a DC power flow.

Nothing derived from OpenStreetMap belongs in git. The map data is © OpenStreetMap contributors under the ODbL 1.0, and
what you build from it carries that licence's attribution and share-alike terms. One explicit exception: the markets'
hand-written build code and their verification files hold a few OSM object ids, names, tag spellings, coordinates and
figures measured on OSM, a small extract kept with the code or check that uses it. Every such place is listed here:

- ERCOT's `network.py` (`markets/ercot/src/chatlmp_market_ercot/`) names 17 OSM object ids, for its DC-tie yards and
  series-capacitor sites, with their OSM names (for example "Laredo VFT North Yard", "Mayberry Substation"); its name
  patterns for those sites include the misspellings OSM's tags carry, and the seed coordinates its island trace starts
  from are positions on OSM's network.
- The shared markets layer (`markets/common/src/chatlmp_markets/network/`):
  - `east.py`'s `KEEP_CONVERTERS` names converter stations by their OSM `name` tags, and its `CURATED` rows match two
    station names.
  - The positions of the DC ties in `east.py`'s `OSM_POSITIONED`, and every end in `west/region.py`'s `DC_LINKS`, are
    OSM station positions, rounded.
  - `regions/operator_rules.csv` (the East) and `west/evidence.py`'s `OPERATOR_TABLE` (the West) hold patterns written
    for the operator tags as OSM spells them, a few misspellings and short forms included.
  - `regions/footprints.yaml` has a few river-border vertices moved so that OSM's substations fall on the side their
    country label gives. `regions/ercot.yaml` passes through the two ERCOT-SPP tie positions, and `west/region.py`'s
    `OUTLINE` has vertices placed just east of each OSM-positioned DC tie on the Western edge.
  - `east_build.py`'s notes explaining the gate's missing neighbour pairs describe what OSM's lines show there.
- The markets' `verification.json` files (`markets/<m>/verification.json`): every figure in them is measured on
  OpenStreetMap or on the network built from it. That includes N1's circuit- or route-km per voltage class on OSM's
  lines in the market's footprint (`raw_osm_km`, beside the network's `network_km`, and SPP's `west_route_km`), the
  case's bus, branch and generator counts, N3's tie counts and its notes on what OSM's lines reach, N4's station counts,
  and the branch and bus rows S1 to S3 list. Each file's `notice` credits OpenStreetMap under the ODbL.

The project treats these places as a small set of facts, kept with the code or check that uses them and credited under
the ODbL's attribution terms (© OpenStreetMap contributors, ODbL 1.0) in the repository's NOTICE and THIRD_PARTY.md
and in the NOTICE of each package that holds them. The list above names every one, so what was taken can be seen. The
release assets, which are databases derived from OSM, are offered under the ODbL in full (docs/markets/data.md). The
market networks' own builders read a GeoPackage with columns this page's builder does not need (`docs/markets/data.md`,
"Building it yourself").

## The source

| `--source` | what it is |
|---|---|
| a `.gpkg` | a GeoPackage with the layers `power_line`, `power_substation_polygon`, `power_substation_point`, `power_plant` and `power_generator_polygon`/`_point` (a layer or column it lacks reads as empty) |
| an `.osm.pbf` or `.osm` | an OpenStreetMap extract, such as one of Geofabrik's, read through GDAL's OSM driver; use a state or region extract, since a continent is slow |

Both are read-only. A GeoPackage is opened with SQLite's `immutable` and `query_only` settings, every read is a `SELECT`,
and no journal or lock file appears beside it.

## The region config

```yaml
name: colorado
polygon: {bbox: [-109.06, 36.99, -102.04, 41.0]}   # or {wkt: ...} or {geojson: path/relative/to/this/file}
kv_classes: [345, 230, 138, 115, 69]               # default: every class in the typical table
min_kv: 60
exclude_operators: "neighbour one|neighbour two"   # a regex on the `operator` tag
exclude_kv: [161]
seeds: [[-104.9, 39.7]]                            # default: the largest connected component
areas:                                             # the first row that answers wins
  - {kind: osm_id, match: 123456, area: NORTH}
  - {kind: operator, match: "example utility", area: NORTH}
  - {kind: polygon, match: {bbox: [-104, 37, -102, 39]}, area: SOUTH}
area_default: OTHER
```

The polygon says where the region is. A way with less than half its length inside it is cut, and a free end outside it
(plus a 3 km margin) is never snapped back in. The areas are a mechanism only: list your strongest evidence first
(published records, then operator tags, then a polygon as a weak prior). A branch whose two ends land in different areas
is a tie, listed with its voltage in `report.json`.

## What the build does

- **Ways** are `line` and `cable` at `min_kv` and up. A way with no voltage tag takes one from the tagged ways it
  continues, where they meet outside any yard, and only if they all agree. Then the cut rules run in order: non-60 Hz and
  DC ways (a `frequency` tag other than 60, or a DC name), the excluded operators and classes, and ways mostly outside
  the polygon. Each way counts under the first rule that cuts it.
- **Stations**: yards near a converter station are not snapped to, so the trace cannot cross a DC tie; yards that touch,
  sit close with different voltages or no name, or share a name nearby are merged into one station.
- **Topology**: way ends take the station they land in, a free end snaps to a station within 1 km or a plant within
  300 m, and an end that lands on another way splits it (a tap). The island is the component holding the `seeds`, or the
  largest; other islands are dropped, dangling chains are pruned, and a free end that would otherwise be lost may be
  snapped up to 4 km to a station already on the island, labelled in `topo_fix`.
- **Branches** come one per circuit (`circuits`, else `cables`/3, else 1), with degree-2 junctions collapsed into one
  branch through them.
- **Keys** follow OpenStreetMap's ids, never the order the source returned its rows in: every table is taken in
  `osm_id` order, a station is `S` and its yards' smallest `osm_id`, a plant tie `G` and the plant's id, and a junction
  `P` (a tap `T`) and the id of a way that ends there with `a` or `b` for its first or last point. Re-extracting the
  same map gives the same network and keys. Buses are one per station and voltage class. Transformers join adjacent voltage levels inside a
  station, one bank per pair unless three or more circuits leave the lower level.

Parameters come from the public typical table (`model/typical.py`): one conductor and bundle per class, and a bank size
and reactance per voltage pair. A way's `wires` tag does not change them.

## What the case is, and is not

OpenStreetMap gives a network's shape, not its operating point. The injections are placeholders and `case.meta["caveats"]`
says so: each plant or stand-alone unit with a stated output is a generator at its nearest bus, and load is a fixed 60% of
that capacity spread equally over the stations. So the DC power flow in `report.json` shows the network solves as one
island. Its angles and overloads say nothing about the real system.

## Building a market on it

`RegionConfig` and `Hooks` (`osm_region/region.py`) are the extension points, and `build_network` takes both. A config
holds the numbers and rules, including your own `Cut` objects and any `Parameters` in place of the typical table. A hook
adds what a map cannot show: voltage evidence for untagged ways (`fill_voltages`), extra elements from public records
(`after_collapse`), series compensation (`compensate`) and your own reports (`finish`). `Extract` is the plain set of
tables a build reads, so a client can feed the pipeline from its own snapshot.
