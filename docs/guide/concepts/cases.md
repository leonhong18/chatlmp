# Cases

*Part of the [Chat LMP documentation](../../index.md).*

A **case** is one network: buses, branches, generators and costs, plus what the studio needs to draw and name
them. Every tool and every command acts on a case (through a [target](edits-and-snapshots.md)), and a case never
changes underneath you: edits go to a working state over it.

## What a case holds

A case is the network's buses, branches (lines and transformers, with circuit ids), generators and costs, plus
names, coordinates (real, or a schematic layout), areas and zones, and metadata: the source file and its terms, the
cost models, renewable nameplate, caveats and, for an imported model, its contingency list and monitored set. A case
comes from a provider that says whether it is available ([docs/extending.md](../../extending.md) adds one).

## The cases

| Id | What it is | Good for | Caveats |
|---|---|---|---|
| `texas2k` (a sample) | Texas A&M's synthetic ACTIVSg2000 on the ERCOT footprint: 2,007 buses, 3,043 branches (562 transformers), 282 units, 49,775.5 MW of load, 8 areas | AC, N-1, OPF and SCOPF at realistic size in milliseconds to seconds; most examples in these docs | Synthetic, not the real grid. The file's costs are placeholders, so fuel-based "studio" costs are the default. Wind Pmax is the case dispatch (about 40% of nameplate); `renewables` raises it. |
| `ieee118`, `ieee300` | MATPOWER's test systems on a schematic layout | Checking the engine against PYPOWER and pandapower; fast experiments | No ratings: loading is null and lists rank by flow; one area and one zone |
| `upload-<id>` | A model you opened with **Open case…** or `cases import`: PSS/E RAW, CIM/CGMES, MATPOWER, PowerWorld AUX or a PyPSA network, your own or one of the public test models `scripts/fetch_test_models.py` downloads | Your own planning case, with its `.con` and `.mon` lists | Stays on this machine under `$CHATLMP_DATA/uploads/<id>/`; the MCP server refuses it unless started with `--allow-uploads` |

None of them opens on its own: the welcome view lists them, and every network command needs `--case`. A plug-in package
can register more cases ([extending.md, "Plug-ins"](../../extending.md#plug-ins)); `cases list` names the `plugin`
behind each one (`core` for the three samples).

## Availability

`cases list` says which cases this machine can open, and why not when it cannot:

```
$ uv run chatlmp cases list --format table
…
cases
id       title                  available  reason  uploaded  description                                …  plugin
-------  ---------------------  ---------  ------  --------  -------------------------------------------…  ------
texas2k  Texas2k · ACTIVSg2000  True       –       False     Texas A&M synthetic 2,000-bus grid on the …  core
ieee118  IEEE 118-bus           True       –       False     IEEE 118-bus test system (MATPOWER). Schem…  core
ieee300  IEEE 300-bus           True       –       False     IEEE 300-bus test system (MATPOWER). Schem…  core
```

A command on a missing case exits with code 4 (`unavailable`), and `reason` names the step that fetches or builds it:
`uv run python scripts/fetch_cases.py` for Texas2k and the IEEE cases. An id no provider registers exits with code 3
(`unknown case 'texas3k'`), and its `fix` lists the cases there are.

`cases show` gives the size, areas, zones, cost models and any caveats the case carries:

```
$ uv run chatlmp cases show texas2k
{"command": "cases.show", "schema_version": 2,
 "case": {"id": "texas2k", "name": "Texas2k · ACTIVSg2000", "buses": 2007, "branches": 3043, "lines": 2481,
          "transformers": 562, "generators": 282, "load_mw": 49775.5, "areas": 8, "geo": true, "base_mva": 100.0},
 "kind": "grid",
 "areas": {"1": "NCENT", "2": "NORTH", "3": "EAST", "4": "SCENT", "5": "WEST", "6": "FWEST", "7": "COAST", "8": "SOUTH"},
 "zones": {"1": "1"}, "cost_models": ["case", "studio"], "renewables": true, "contingency_list": null, "caveats": null}
```

## Naming elements

- A **branch** is its row index (0-based, `2947`) or `from-to[-ckt]` in external bus numbers (`1968-1891-1`). The
  circuit id is needed where circuits run in parallel: `1891-1915` matches two, and the edit fails with
  `add the circuit id, e.g. 1891-1915-1` (exit 2).
- A **bus** is its external number, as in the source file.
- A **generator** is its row index.
- **Areas** and **zones** are their numbers.

Find them with `cases show <id> --elements bus|branch|gen|area|zone --query <text>` (case-insensitive, on name,
label, fuel or number):

```
$ uv run chatlmp cases show texas2k --elements branch --query "houston 12 345" --format table
…
branch  key          label                               from  to    ckt  kv   kind         rating
------  -----------  ----------------------------------  ----  ----  ---  ---  -----------  ------
  1114  638-1891-1   Houston 12 115 – Houston 12 345 #1   638  1891    1  345  transformer   1,000
  2944  1891-1915-1  Houston 12 345 – Houston 45 345 #1  1891  1915    1  345  line          681.2
  2945  1891-1915-2  Houston 12 345 – Houston 45 345 #2  1891  1915    2  345  line          681.2
  2946  1891-1962-1  Houston 12 345 – Houston 27 345 #1  1891  1962    1  345  line          598.2
  2947  1968-1891-1  Houston 2 345 – Houston 12 345 #1   1968  1891    1  345  line          681.2
```

Results use the same convention: `branch` is the row index, `key` the element's name (on Texas2k a branch's
`from-to-ckt`; for an element an edit added, the name its add op gave it), `from` and `to` are external bus numbers,
`kv` is the higher side of a transformer and `rating` is rate A in MVA.

## Areas and zones

Areas and zones are what `load_scale`, transfers and the summaries group by, and their meaning depends on the case:

| Case | Areas | Zones |
|---|---|---|
| `texas2k` | 8 areas named after ERCOT's weather zones (NCENT, NORTH, EAST, SCENT, WEST, FWEST, COAST, SOUTH) | one zone |
| IEEE | Area 1 | Zone 1 |
| an upload | the model's own areas and zones | |

`cases show texas2k --elements area` lists each area's bus count and load (COAST: 304 buses, 14,420.7 MW).

![The welcome view lists every case with its description and opens one with a click (Thermal dark)](../../screenshots/thermal-dark-welcome.webp)<br><sub>[© OpenStreetMap contributors, ODbL](https://www.openstreetmap.org/copyright)</sub>

## See also

- [Edits and snapshots](edits-and-snapshots.md): acting on a case
- [Open case…](../tools/open-case.md) and [docs/import.md](../../import.md): your own model
- [Data, sources and terms](../../data.md)
- CLI: [`cases list`](../../reference/cli.md#chatlmp-cases-list), [`cases show`](../../reference/cli.md#chatlmp-cases-show); MCP: [`cases_show`](../../reference/mcp.md#cases_show)
