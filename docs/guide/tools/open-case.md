# Open case…

*Part of the [Chat LMP documentation](../../index.md).*

**What it answers:** how do you study your own network model? **Open case…** imports a model file from this machine,
shows an import report of what was read, approximated and skipped, and opens it as a case. Every tool then runs
on it: Solve, Outage, Build, Transfer, Hosting, Contingency (with its own contingency list and monitored set), OPF,
Time series and Lab.

![The Open case dialog with a PowerWorld AUX file chosen: the drop zone lists the formats, an optional title, and the notice that uploads stay on this machine (Thermal dark)](../../screenshots/thermal-dark-open-case.webp)<br><sub>[© OpenStreetMap contributors, ODbL](https://www.openstreetmap.org/copyright)</sub>

## Formats

| Upload | Read as |
|---|---|
| `.raw` | PSS/E RAW, revisions 29 to 35, bus-branch or node-breaker |
| `.con` `.mon` `.sub` | PSS/E contingencies, monitored elements and subsystems, alongside a network file |
| `.xml` `.rdf`, or a `.zip` of them | CIM/CGMES 2.4.15 and 3.0 (EQ, TP, SSH, SV, GL profiles) |
| `.m` | MATPOWER v2, with its `gencost` |
| `.aux` | PowerWorld AUX: a whole case, or a companion with substation coordinates, fuels and costs |
| `.nc` (with its `.gs.json.gz` sidecar, when there is one) | a PyPSA network in netCDF (`n.export_to_netcdf`, or `cases export --to pypsa`) |
| `buses.csv`, `lines.csv`, …, or a `.zip` of the folder | a PyPSA CSV folder (`n.export_to_csv_folder`) |
| `.csv` | generator costs (`bus,id,c2,c1,c0` or `bus,id,cost`) |
| `.zip` | any of the above |

The importer picks the network file (RAW, then CIM, then MATPOWER, then a whole-case AUX, then a PyPSA netCDF, then a
PyPSA CSV folder) and applies the rest as companions. A PyPSA network opens as the `pypsa.Network` it is: a network
Chat LMP exported and nobody changed opens exactly as written, and any other is converted with every
approximation listed in the report (the first snapshot only, links as fixed injections, and so on). Record by record, what each format maps to is in [import.md](../../import.md).

## Steps

1. Open the dialog: the upload button beside the case picker, **Open case…** on the welcome view, or `/` then
   "Open case…".
2. Drop the files on the dialog or **choose files…**. A RAW needs its `.con`, `.mon` and `.sub` in the same import if
   you want them; CIM needs every profile. Choosing a file with the same name again replaces it.
3. Give it a **Title** (optional; the model file's name otherwise) and press **Import**. The files go to the local
   API, then the model is read, placed and checked.
4. Read the **import report** (below), then **Open case**. The case joins the picker under **Uploaded**.

**Uploads on this machine** lists earlier imports with their format, size and date: **Open**, **Report** or
**Delete** each one. If an import fails, nothing is kept and the files stay listed for another try.

## The import report

![The import report for Texas2k's PowerWorld AUX file: imported, 2,007 buses and 3,043 branches, read in 1,740 ms; record counts for buses, loads, shunts, generators, transformers and lines; one note that the system base was taken as 100 MVA (Thermal dark)](../../screenshots/thermal-dark-import-report.webp)<br><sub>[© OpenStreetMap contributors, ODbL](https://www.openstreetmap.org/copyright)</sub>

The report gives the format and version, the files, the read time and the number of records of each type. Then:
- **Warnings**, folded by kind with a count and examples: every approximation the importer made (a constant-current
  load converted to constant power, a switched shunt held at its initial setting, remote regulation modelled as local,
  HVDC as fixed injections);
- **Skipped records**, with the reason;
- **Notes**: placement and costs.

Once the case is open, the [Solve](solve.md) panel's **Imported model** card repeats the files, the placement, the
imported contingencies and monitored set, with **Report** and **Delete upload**.

## Placement and costs

Buses are placed from, in order: coordinates in the model (AUX substation data, the CGMES GL profile); a plug-in's
placement, when an installed plug-in recognises the model's buses; or a schematic force-directed layout without a
basemap. Buses without a position of their own sit next to their placed neighbours.

PSS/E and CIM carry no generator costs, so an imported case has up to three cost models: **default** (the studio
fuel table, units of unknown fuel priced as gas units of their size; the OPF panel says so), **case** (the file's
own MATPOWER or AUX costs) and **uploaded** (a CSV, MATPOWER or AUX file, with the model or later through **Load
costs…** in the [OPF](opf.md) panel).

## Where uploads live

An upload is stored in `$CHATLMP_DATA/uploads/<id>/` with case id `upload-<id>`, never in git. Chat LMP
listens on 127.0.0.1 only and makes no outbound requests, so a model never leaves the machine. Everything derived
from it (agent run artefacts included) stays under its upload directory, and **Delete** removes the files.

**Grid operators' own planning and operations models are often restricted (CEII in the US).** Whoever holds a
licence may load one; Chat LMP itself is developed and tested only on public models (the TAMU synthetic cases,
MATPOWER's and PowerModels.jl's PSS/E test files, ENTSO-E's CGMES conformity models). Never fetch, commit or test with
a restricted model.

## From an agent

`cases export` writes any target (a case plus edits, baked in) as PSS/E RAW v33, MATPOWER or a PyPSA netCDF, and `cases import`
imports files exactly as the dialog does. Here IEEE 118 (one area, so the edit scales every load by 10%) goes out as
MATPOWER and comes back as an upload:

```
$ uv run chatlmp cases export --case ieee118 --edit "load_scale area=1 factor=1.1" --to m --path /tmp/ieee118-west.m
{"command": "cases.export", "schema_version": 2, "written": "/tmp/ieee118-west.m", "format": "m",
 "case": "ieee118", "state": "d991cdfef751", "edits": 1, "buses": 118, "branches": 186}

$ uv run chatlmp cases import /tmp/ieee118-west.m --title "IEEE 118, area 1 +10%"
{"command": "cases.import", "schema_version": 2,
 "case": {"id": "upload-3af79f31ec", "title": "IEEE 118, area 1 +10%", "buses": 118, "branches": 186,
          "generators": 54, "load_mw": 4666.2, "geo": false, …},
 "report": {"format": "matpower", "version": null, "counts": {"buses": 118, "generators": 54, "branches": 186},
            "warnings": [], "skipped": [],
            "notes": ["Transformers are classified from terminal kV, taps and phase shifts (MATPOWER has no transformer list).",
                      …], "ms": 315.9},
 "sealed": "the model and everything derived from it stay under …/data/uploads/3af79f31ec",
 "next": ["chatlmp ac --case upload-3af79f31ec"]}
```

The same round trip through PyPSA, which a PyPSA user can open with `pypsa.Network("…/ieee118.nc")`:

```
$ uv run chatlmp cases export --case ieee118 --to pypsa --path /tmp/ieee118.nc
{"command": "cases.export", "schema_version": 2, "written": "/tmp/ieee118.nc", "sidecar": null, "format": "pypsa",
 "case": "ieee118", "state": "7156290f4438", "edits": 0, "buses": 118, "branches": 186, "stamp": "e7bb837ea4d2", …}

$ uv run chatlmp cases import /tmp/ieee118.nc
{"command": "cases.import", "schema_version": 2, "case": {"id": "upload-38ae842cd3", "title": "IEEE 118-bus", …},
 "report": {"format": "pypsa", "version": "1.2.4", …, "notes": ["Read ieee118.nc with PyPSA 1.2.4.",
  "A Chat LMP network (from case 'ieee118'): opened as written, with its gs_ columns, metadata and cost models."], …}, …}
```

The MATPOWER upload's id works with every command (`chatlmp ac --case upload-3af79f31ec` converged in 6 iterations with
4,666 MW of load) and appears in `cases list` as `uploaded`. Both commands are CLI only, not MCP tools, because they
read and write local files. References: [`cases export`](../../reference/cli.md#chatlmp-cases-export),
[`cases import`](../../reference/cli.md#chatlmp-cases-import),
[`cases list`](../../reference/cli.md#chatlmp-cases-list); the dialog's own calls are in the
[HTTP reference](../../reference/http.md#uploads).

## See also

- [import.md](../../import.md): formats, conventions, placement, costs and the verification table
- [Cases](../concepts/cases.md): the built-in cases next to your own
- [Contingency](contingency.md): N-1 on an imported `.con` list and `.mon` set
