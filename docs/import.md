# Importing network models

*Part of the [Chat LMP documentation](index.md).*

Chat LMP's solver works on any network model you upload, in the formats ERCOT and the commercial tools use:
PSS/E RAW (versions 29-35, bus-branch or node-breaker) with its contingency, monitored-element and subsystem
files, CIM/CGMES, MATPOWER and PowerWorld AUX, and PyPSA's netCDF and CSV-folder networks. **Open case…** (top bar, the command palette or the welcome view)
takes the files, shows an import report and opens the model as a session case. Every tool runs on it: Solve,
Outage, Transfer, Contingency (with the imported list and monitored set, full AC by default) and OPF.

**Uploaded models stay on this machine.** A licensed ERCOT case is confidential (CEII, under NDA). Uploads go to
`$CHATLMP_DATA/uploads/<id>/`, never into git, and the app listens on 127.0.0.1 only and makes no outbound
requests; the API refuses other web pages' state changes and WebSockets, and any host but this machine's
([security.md](security.md)). The upload list and the imported-case card have a Delete control that removes the files.

Chat LMP is developed and tested **only on public models**: the TAMU synthetic Texas cases, MATPOWER's and
PowerModels.jl's PSS/E test files, VeraGrid's node-breaker files, ENTSO-E's public CGMES conformity models and PyPSA's
example networks. It never fetches, contains or tests with a restricted model.

## What ERCOT distributes, and in which format

ERCOT's network models are restricted: the planning cases, the Network Operations Model and the CRR network
model are ERCOT Critical Energy Infrastructure Information (ECEII), available to market participants through
the MIS Secure or Certified Area. No legitimate public copy exists. What the public documents say about their
formats (researched 2026-10-12):

| Model | Format, from public sources | Distribution |
|---|---|---|
| **SSWG planning cases** | **PSS/E v35.** "On August 7, 2023, the Steady State Working Group (SSWG) will transition to PSS/E version 35 node-breaker format" ([W-A070723-01](https://www.ercot.com/services/comm/mkt_notices/W-A070723-01), 2023-07-07). The October 2023 cases were v35 bus-branch, and from June 2024 all cases are v35 node-breaker; users need PSS/E 35.4 or later ([W-A070723-03](https://www.ercot.com/services/comm/mkt_notices/W-A070723-03)). Branches carry 4 of the 12 v34+ ratings, Rate 4 being the relay loadability limit ([SSWG Procedure Manual](https://www.ercot.com/files/docs/2018/11/01/13.__SSWG_Procedure_Manual_10312018.docx) §4.4, 2018). Bus numbers span 1-999,997 (§4.1). | MIS, ECEII. Planning Model on the MIS Secure Area ([Nodal Protocols](https://www.ercot.com/files/docs/2026/05/29/June-1-2026-Nodal-Protocols.pdf) §3.10.2) |
| SSWG companion files | Contingency files: "ERCOT will post the list on the MIS website along with the contingency files created for use with MUST, PSS®E, PowerWorld, UPLAN and VSAT" (SSWG manual §5.2). The public documents name no extensions; `.con`, `.mon` and `.sub` are PSS/E's own formats for these, which is what Chat LMP reads. | as above |
| **Network Operations Model** | **CIM/XML.** "Since 2005, ERCOT has used the CIM 10 standard - along with numerous extensions" and plans a Q1 2027 cutover after which "All models will be posted in CIM16 format" ([CIM16 FAQ](https://www.ercot.com/files/docs/2025/08/18/CIM16-FAQ-Questions.pdf), 2025-09-18). Schema spreadsheets for CIM10 and CIM16 are on [ercot.com/gridinfo/modeling](https://www.ercot.com/gridinfo/modeling). A daily PSS/E export with contingency definitions and mapping CSVs also exists (Protocols §4.2.4(1)(f)-(g)); its RAW version is not public. | Redacted model on the MIS Secure Area; unredacted and NOMCRs to TSPs only (Protocols §3.10.1(8), §3.10.4(9), §4.2.4) |
| **CRR network model** | "CIM and web based XML communications or PSS/E format" (Protocols §3.10.3(4)); "must be based on, but is not the same as, the Network Operations Model" (§7.5.1(2)). Market notices name the RAW file, a "Monitored Lines and Transformers" file, mapping documents, contingencies and a sources-and-sinks file ([M-A080725-01](https://www.ercot.com/services/comm/mkt_notices/M-A080725-01), [M-E072525-01](https://www.ercot.com/services/comm/mkt_notices/M-E072525-01)). The RAW version is not public. | MIS Secure Area before each auction (§7.5.3) |

So a PSS/E v35 node-breaker reader with `.con`/`.mon`/`.sub` covers the planning cases, and a CIM reader covers the
operations model once it is CIM16 (ERCOT's CIM10 dialect is not CGMES and is refused, see below).

Not confirmed from public sources: the exact companion-file set for SSWG cases, the RAW version of the daily
operations-model and CRR exports, ERCOT's CIM profile and namespaces, and the official PSS/E keyword grammar for
`.mon` interfaces and `.sub` files (the PSS/E manual is not public; see the parser notes below).

## Formats Chat LMP reads

| Upload | Read as | Module |
|---|---|---|
| `.raw` | PSS/E RAW v29-35, bus-branch and node-breaker | `importers/psse.py` |
| `.con` `.mon` `.sub` | PSS/E contingencies, monitored elements, subsystems (with a RAW or any other network file) | `importers/psse_aux.py` |
| `.xml` `.rdf`, or a `.zip` of them | CIM/CGMES 2.4.15 (CIM16) and 3.0: EQ, TP, SSH, SV, GL profiles | `importers/cgmes.py` |
| `.m` | MATPOWER v2 case (its `gencost` too) | `model/matpower.py` |
| `.aux` | PowerWorld AUX: a whole case, or a companion with substation coordinates, fuels and costs | `importers/aux_case.py` |
| `.csv` | generator costs: `bus,id,c2,c1,c0` or `bus,id,cost` (or `gen` = row number from 1) | `model/costs.py` |
| `.nc` with netCDF's signature (and its `.gs.json.gz` sidecar, when there is one) | a PyPSA network in netCDF (`n.export_to_netcdf`, or `chatlmp cases export --to pypsa`); PyPSA's `.h5` and Excel files are refused | `importers/pypsa_net.py` |
| `buses.csv`, `lines.csv`, … (`network.csv`, `snapshots.csv`, `meta.json`, `<list>-<attr>.csv`), or a `.zip` of the folder | a PyPSA CSV folder (`n.export_to_csv_folder`, PyPSA's own examples) | `importers/pypsa_net.py` |
| `.zip` | any of the above; expanded flat, nested zips one level | `importers/build.py` |

`importers/build.py` assembles a case from the files: it picks the network file (RAW, then CIM, then MATPOWER, then
a whole-case AUX, then a PyPSA netCDF, then a PyPSA CSV folder; a RAW or CIM model of another format beside the
one it picks is a warning naming it, never read), applies companions, adds cost models and places the
buses ([Placement](#placement)). A PyPSA network is the exception: it opens as the `pypsa.Network` it is (the case
model since the PyPSA rebuild, [pypsa.md](pypsa.md)), so companions are listed as skipped and no plug-in's placement
runs on it. The result is a
normal `Case` with an `ImportReport`: counts per record type, warnings folded by kind with a count and examples,
skipped records with reasons, and notes. The report is stored next to the upload and shown before the case opens.

### PSS/E RAW

`importers/psse.py` reads revisions 29-35 by the revision's own section order. When the `END OF X DATA, BEGIN Y
DATA` comments are present they win, with a warning if they disagree with the order. Within a revision, the file's
`@!` column headers tell its layouts apart: PSS/E 34.8 writes a unit's NREG and a winding's NOD last, where v35
puts them after IREG and CONT. Without headers, a v34 record is read by its field count: a unit of 30 fields or
more, or a winding line of 27 or more, takes v35's positions (PSS/E 34 and 35 always write the headers). RAW, `.con`, `.mon` and
`.sub` files are read as UTF-8, with or without the byte-order mark Windows editors put first, else as latin-1.
A file that stops without Q before the end of its revision's last section is warned as truncated (louder when it stops
before the transformer data), since an interrupted copy or download would otherwise import as a plausible smaller
network. Every record type is counted, and every approximation is reported. The conventions, with the full detail in the module docstring:

| Record | How it maps |
|---|---|
| Buses | Number, name, base kV, type, area, zone and voltage. v33+ normal limits NVHI/NVLO become VMAX/VMIN. Isolated buses (IDE=4) are kept as type NONE: their branches (with those branches' line shunts and magnetizing admittance) and units are out of service, and their own loads and shunts stay on the dead bus. |
| Loads | Constant power as is. Constant admittance goes into the bus shunt, exact at any voltage. Constant current becomes constant power at 1 pu, with a warning. |
| Shunts | Fixed shunts, v29-30 bus shunts, line shunts and transformer magnetizing admittance all go into the bus shunt. Switched shunts go in at BINIT; with MODSW 1 or 2, their band, controlled bus and the admittances their blocks can make go to `meta["controls"]`, and AC solves switch them to hold that band ([voltage-controls.md](voltage-controls.md)). Other modes are a warning. Every in-service switched shunt keeps its control fields (MODSW, ADJM, VSWHI, VSWLO, SWREM, NREG, RMPCT, RMIDNT and the blocks) in `meta["psse"]["shunts"]`. |
| Generators | P, Q, limits, setpoint, MBASE and status, keeping every machine id, in v35's layout and in PSS/E 34.8's (NREG last). Remote regulation is modelled as local, with a warning. WMOD and WPF are not read: every unit holds its voltage setpoint within QT/QB. |
| Branches | R, X, B and ratings: RATEA/B/C, or RATE1-3 of v34+'s twelve. Multi-section lines keep their sections, and `&1` ids resolve to them. A branch with R = X = 0 gets X = THRSHZ (PSS/E's zero-impedance threshold; a nonzero X below it is kept as given). Ratings are compared with MVA flows: XFRRAT/NXFRAT are not applied (with NXFRAT 1, PSS/E compares current at 1 p.u. voltage, so its loading is higher by 1/\|V\|). |
| Two-winding transformers | CW 1/2/3 ratio codes (a blank WINDV is 1 p.u., or the bus base kV for CW 2), CZ 1/2/3 impedance codes and CM 1/2 magnetizing codes, winding MVA bases, NOMV, the ratio t1/t2, the phase shift, Z·t2² as in PSS/E's model, and impedance-correction tables at the present ratio or angle (v34+ tables read as PSS/E writes them: complex factors in triplets over as many lines as the table needs, closed by 0, 0, 0 on its last line). A COD 1 winding's tap changer (controlled bus, band, RMA/RMI, NTP) goes to `meta["controls"]`, as do those of three-winding legs, and AC solves move it to hold its band ([voltage-controls.md](voltage-controls.md)). COD 2-5 are a warning, and a negative COD (control off) a note. |
| Three-winding transformers | A star bus numbered as MATPOWER and PowerModels number it. Each star leg comes from Z12/Z23/Z31 on a common base and carries its winding's ratio, angle and ratings. The legs stay one element for contingencies. |
| Areas, zones, owners | Names kept; owner names in `meta["owners"]`, and each bus's OWNER in `meta["bus_owner"]` (one per bus row; a star bus takes winding 1's), which `OWNER` in `.con`, `.mon` and `.sub` files selects. |
| Two-terminal DC, VSC, FACTS (series) | Fixed P injections at their terminals (and Q for FACTS), one warning per device: converter reactive power is not modelled. A VSC line with a converter out of service (TYPE 0) is skipped. A FACTS device that is shunt-only or in a mode other than 1 is skipped with a warning, its series path with it. Multi-terminal DC and GNE devices are skipped with a warning, induction machines in the report's skipped list. |
| v35 node-breaker | Substations, nodes, switching devices and terminals set the buses, as PowSyBl's and VeraGrid's PSS/E readers do. In-service nodes joined by closed switching devices are one bus, and each terminal puts its equipment end on its node's bus: loads, units, shunts, branches, transformers, and DC, VSC and FACTS devices (terminals of induction machines and multi-terminal DC, which are skipped, are ignored). Each BUS DATA bus keeps the part holding most of its own equipment (then most of its nodes), so its number stays with its equipment; its equipment without a terminal record stays there too. **An open switching device or a node at STATUS 0 changes the network**: equipment it cuts off is out of service (a unit behind an open breaker, a load on an out-of-service node, a line whose breaker is open at one end, a DC converter), a bus whose nodes are all out of service is isolated as with IDE=4, and a part of a bus that open devices split off becomes a bus of its own (numbered after the file's buses) when branches still meet there. A closed switch joining nodes of different buses merges those buses, with a warning if their base kV or the units' voltage setpoints differ; equipment on a node of another bus, or on one closed onto another bus's part, moves to that bus. Each change is a warning in the import report, with examples. Bus-to-bus system switching devices stay switchable branches at the zero-impedance threshold. Each substation's number, name, latitude and longitude (null when both are 0) and its nodes (number, name, the bus it ends up on, status) are kept in `meta["psse"]["substations"]`; placement does not use the coordinates yet. Contingency, monitor and subsystem files keep naming elements by the RAW file's bus numbers: merged buses (`bus_alias`), moved equipment (`file_ends`) and split buses (`split_buses`) resolve through `meta["psse"]`. |

`importers/psse_write.py` writes a case back as RAW v33 at full precision, so a case from another format can be
exported for tools that read RAW. It writes the network, not the costs or fuels; names are cut to 12 characters and
circuit and machine ids to 2, a three-winding transformer goes out as its star bus and three legs, and bus numbers
are written as they are (PSS/E takes up to 999,997).

### Contingencies, monitored elements and subsystems

`.con`, `.mon` and `.sub` are parsed, resolved against the imported case and can be written back (a round trip
holds for everything the parser understands). The Contingency tool then offers **N-1 · every branch** or the
**imported list**, and applies the imported **monitored set**, with the same machinery as N-1: a DC screen, then
full AC Newton-Raphson on every contingency across the worker pool, worst first.

- **Contingencies** open any set of branches and trip any set of units (`OPEN/TRIP/DISCONNECT BRANCH`, 3-winding
  `FROM BUS i TO BUS j TO BUS k`, multi-section `CKT &1`, `REMOVE/TRIP MACHINE|UNIT`, `DISCONNECT BUS`). Tripped
  generation is picked up by the slack, as in PSS/E's default. Single-branch contingencies use the exact LODF
  screen; the rest re-solve the DC network without their elements. Load and shunt changes (`SET/CHANGE/MOVE ...
  LOAD`, `REMOVE LOAD/SHUNT`) are parsed and listed but not simulated: a contingency that holds some runs without
  them, and its N-1 row says *partly simulated* and lists what it left out (`not_simulated`). A contingency with
  nothing left to simulate is dropped with a warning.
  After `OPEN`, `TRIP`, `DISCONNECT` or `REMOVE` the element word comes first: `TRIP GENERATOR 1 AT BUS 6` (not a
  PSS/E keyword) is listed as not simulated, never read as an outage of bus 6.
- **Automatic forms**: `SINGLE BRANCH IN SUBSYSTEM`, `SINGLE TIE FROM`, `DOUBLE BRANCH` (capped at 20,000 pairs),
  `PARALLEL BRANCHES`, `SINGLE MACHINE|UNIT`. A branch is *in* a subsystem when every terminal is in it; a *tie* has
  terminals both in and out. Names are descriptive (`SINGLE BRANCH 101-102(1)`). A `SKIP` block (`SKIP` /
  `101 TO 102 CKT 1` / `END`) lists branches no automatic form takes out; its `END` closes only the block (one
  without its `END` closes at the next statement, with a warning).
- **Monitored sets**: `MONITOR BRANCHES IN SUBSYSTEM [KVRANGE]`, `MONITOR TIES FROM`, explicit branches,
  `MONITOR VOLTAGE RANGE SUBSYSTEM|ALL BUSES [KV kv] lo hi [lo hi]` (the first pair, post-contingency, is the
  limit), interfaces (`INTERFACE 'NAME' [rating]` ... `END`, with signed member weights; a member not in the case
  is a warning, and the interface, summed over the rest, is marked partial in the N-1 rows) and a `SKIP` block of
  branches left unmonitored. Only monitored branches and buses count as violations; an interface over its rating is
  one. Without branch monitors every rated branch is monitored; without voltage ranges, every bus at its own limits.
  Monitors that select nothing (a `.mon` naming a subsystem whose `.sub` was not uploaded) fall back to the same
  defaults with a warning, rather than monitoring nothing and showing every contingency as clean. The Contingency
  tool shows how many branches the monitored set holds. Voltage-deviation monitors are read but not checked (a
  warning): N-1 counts voltage ranges only.
- **Subsystems**: `BUS`, `BUSES a TO b`, `AREA(S)`, `ZONE(S)`, `OWNER(S)`, `KV kv`, `KV`/`KVRANGE lo hi`,
  `JOIN ... END`, and `SKIP n` for a bus left out.

The PSS/E Program Operation Manual is not public, so `importers/psse_aux.py` marks which forms public sources
confirm (user-forum posts, PowerWorld's help, Sienna's parser) and which are best-effort.

### CIM / CGMES

`importers/cgmes.py` reads IEC 61970-552 CIM/XML as ENTSO-E's CGMES 2.4.15 (CIM16) and 3.0 profile it: EQ, TP,
SSH, SV and GL, boundary sets included, from separate files or zips. It merges them into one object graph by mRID
and parses with ElementTree. It refuses:
- any file with a DOCTYPE, so no entity is ever declared (expat's own DOCTYPE handler checks, so a comment or
  processing instruction before it does not hide it);
- CIM before CGMES (CIM14 and older), whose transformers are TransformerWindings, which are not read. It is known
  by its namespace number or, whatever the namespace is called, by its TransformerWindings. ERCOT's operations
  model is CIM10 with ERCOT extensions, so it is refused until its 2027 move to CIM16; expect warnings for
  ERCOT-specific classes then, until a public schema can be tested;
- two versions of one profile of one model (two hours, or a model's variants): the same profile and
  modelingAuthoritySet in two headers, or two files of one profile setting the same object, even when the two
  files share a name (one folder or zip per hour). The later file would overwrite the earlier one's values. Merged
  IGMs from different TSOs are fine, and a file given twice (one boundary set zipped with each IGM) is read once,
  with a note, as is a copy that differs only in its line endings (one saved on Windows).

Rows follow a fixed class order, then file order, so a model imports with the same rows in every process (N-1
pool workers re-import an upload and use the parent's row numbers).

- **Topology**: buses are TopologicalNodes (TP), merged through closed retained switches. Without TP,
  ConnectivityNodes collapse through closed switches. The report says which path was used.
- **Equipment**:
  - ACLineSegment (ohms and siemens to pu; PATL/TATL limits to RATE_A/B/C);
  - 2- and 3-winding PowerTransformers (3-winding through a star bus), with ratio tap changers and phase tap
    changers (linear, symmetrical, asymmetrical, tabular, with their reactance curves) at their SSH step;
  - SeriesCompensator, EquivalentBranch, loads (EnergyConsumer, ConformLoad, NonConformLoad);
  - linear and non-linear shunt compensators at their SSH sections;
  - SynchronousMachine with its GeneratingUnit (fuel from the subclass) and regulating control;
  - ExternalNetworkInjection, EquivalentInjection, StaticVarCompensator, EnergySource.
- **Merged IGMs**: an EquivalentInjection at an X-node that both models' lines reach is out of service, with a note,
  because each side's lines replace the other side's equivalent there.
- **HVDC converters** become fixed P/Q at their AC terminal, with a warning.
- **Incomplete inputs**, each with a warning: without SSH every unit is at 0 MW and the rest takes EQ defaults; a
  unit without an SSH `p` is at 0 MW (one model of a merged upload may lack its SSH); a terminal whose
  TopologicalNode no file defines takes its ConnectivityNode's node; a transformer end without ratedU takes its
  base voltage, and a transformer with no voltage on an end at all is skipped.
- **Coordinates**: the GL profile gives substation coordinates when it uses WGS84.
- **Conventions**, chosen against the models' own solved states:
  - the phase-shift sign;
  - transformer magnetizing susceptance split across the branch;
  - line `gch` and transformer magnetizing `g` as shunt conductance on the buses (half on each end of a line, all
    on a transformer's end-1 bus). It stays connected when the branch is out, since the case model has no branch
    conductance. Real models have `gch = 0` (RealGrid: 0 of 7,561 lines);
  - the vector-group clock shift ignored, as the exporters' SV solutions ignore it.
- **Not modelled as controls**: tap changers, switched shunts and SVC slope hold their SSH (or, with
  `state="sv"`, solved) positions.
- **Not modelled at all**: remote voltage regulation, voltage-dependent loads and difference models (each with a
  warning).

### MATPOWER and PowerWorld AUX

A MATPOWER `.m` file imports as is, `gencost` included, with two exceptions, each a warning in the report: an
in-service `mpc.dcline` becomes fixed P injections as a RAW two-terminal DC line does (PF drawn at the from bus, PT
injected at the to bus; converter reactive power and set points are not modelled), and a bus type outside 1 to 4 is
read as PQ. A PowerWorld AUX file is either a whole case (Bus, Load, Gen,
Shunt, Branch, Area, Zone and Substation blocks) or a companion to another file. The reader takes the blocks
PowerWorld's AUX export writes, `DATA (Object, [fields])` with one value per field in order; it does not read the
concise header form (`Object (fields)`), AUXCSV, comments inside a record or `SUBDATA` sections (a Gen block with a
`SUBDATA BidCurve` fails a whole-case import, and only warns in a companion). As a companion it supplies substation
coordinates (`Bus.SubNum` to `Substation.Latitude/Longitude`), fuel types and generator costs. Its cubic input-output
curve times the fuel cost, plus variable O&M, is kept to its quadratic part. On Texas2k the whole-case AUX reader
agrees with the MATPOWER file to the AUX's print precision: Ybus within 1.2e-5 pu and the AC solution within 1.5e-4
pu, because the AUX export writes impedances to six decimals. A block ends at a line starting with `}` (indented or
not), or at `{}` on one line; a block that does not close before the next `DATA (` header or the end of the file (a
truncated file) is refused with its line number, whether the AUX is the model, a companion (a warning) or a cost
file. In a whole-case AUX a branch with R = X = 0 (a breaker or jumper) gets
X = 1e-4 p.u. with a `zero-z` warning, the zero-impedance threshold the PSS/E reader applies, so AC can solve it.
Line shunts and transformer magnetizing admittance go into the bus shunts at their ends for closed branches only (an
open branch's are off with it). Without `BranchDeviceType` in the file, branches are told apart as a MATPOWER file's
are (terminal kV, taps and phase shifts), not all taken as lines.

### PyPSA networks

A netCDF file or a CSV folder, as PyPSA writes them (`importers/pypsa_net.py`).

- **A network Chat LMP wrote** (`chatlmp cases export --to pypsa`, `pypsa_model.io.save`) has `n.meta["gs"]`, its
  `gs_` columns and a stamp: the network fingerprint as written. Unchanged (the stamp matches, one snapshot, no time
  series, no component Chat LMP does not read), it opens exactly as written: only the case id and name become the
  upload's, and `exported_from` records the case it came from. A netCDF round trip gives equal frames, bit for bit,
  on every case tested (the table below names them; metadata too large for the netCDF's attributes, such as a long
  contingency list, travels in a `.gs.json.gz` sidecar beside it: upload both; a sidecar that does not belong is
  refused by checksum). **Changed in PyPSA since** (a link or storage unit added, `s_max_pu` set,
  time series, new buses or lines), it keeps its `gs_` columns and metadata, goes through the conversions below
  (which fill in what new elements lack: bus numbers, circuits, areas, and a cost under every cost model, from the
  unit's own marginal cost or the studio fuel table's, so an added unit is never free) and the report says it
  changed and names the units it costed. A CSV folder
  keeps the columns and metadata but PyPSA reads its numbers back to about 1e-15 (relative), so it is treated the
  same way and the report says so: use netCDF to move a case exactly.
- **Any other PyPSA network** is made into one the array view reads exactly, and every approximation is in the
  report:

| PyPSA | Chat LMP | Report |
|---|---|---|
| snapshots | the first; each time-varying input (`p_max_pu`, `p_set`, `q_set`, …) takes its value there | skipped: the other snapshots |
| `investment_periods`, `GlobalConstraint`, `Store`, `Process` | not read | skipped with counts |
| a bus whose carrier is not AC (DC, heat, H2, …) | removed with every element on it | skipped with counts |
| `Link` | fixed injections at its AC ports: loads `<link>:0`, `<link>:1`, … at `p_set` (port k at −efficiency_k · p_set; 0 where no `p_set`), `gs_link` names the link | warning |
| `StorageUnit` | a unit with Pmin = `p_min_pu` · `p_nom` (−Pmax by default) at its `p_set`; no state of charge or inflow (`gs_storage`) | warning |
| standard line and transformer types | resolved into `r`, `x`, `b` by PyPSA's own `apply_line_types` and `apply_transformer_types`; the type name is kept in `gs_std_type` | note |
| `s_max_pu` ≠ 1 | folded into `s_nom` (a transformer's per-unit impedances rescaled to keep the physical ones) | note |
| line or transformer conductance `g` | dropped (a MATPOWER branch has none) | warning |
| a transformer tapped on bus1 (`tap_side = 1`) | the same transformer turned round: bus0 ↔ bus1, the phase shift reversed (`gs_turned`); its `p0` is now the other end's | warning |
| PyPSA's T model | solved as π (MATPOWER's model): identical without magnetising admittance, otherwise a difference of order \|z·y\|/4 | warning when it differs |
| a unit with `sign = −1`, a load with `sign = +1` | ordinary ones with `p_set` (and the `p_*_pu` range) negated | warning |
| `marginal_cost_quadratic` | `gs_c2` (the OPF stays a piecewise-linear LP) | note |
| `committable`, `p_nom_extendable`, `s_nom_extendable` | dispatched continuously; Pmax = `p_nom` · `p_max_pu` as written; extendable branches unrated | warning or note |
| bus names | kept as the elements' ids; bus numbers from the name where it is a unique positive integer, else numbered on | note |
| parallel branches | circuits 1, 2, … per pair of buses (ids already there kept), so `<from>-<to>-<ckt>` finds each | note |
| a line without `s_nom` (PyPSA's default 0) | unrated: no limit in the OPF (PyPSA's own `optimize` would hold it at zero flow) | warning |
| `country` | areas, one per country | note |
| no voltage limits (PyPSA's 0 and ∞) | 0.9-1.1 pu for reporting AC voltages | note |
| no reactive limits (PyPSA generators have none) | ±9,999 MVAr | note |
| coordinates | `x`, `y` in EPSG:4326 give a map; none give a schematic layout | note |
| no costs | the studio fuel table, as for every upload | note and the OPF panel's notice |

PyPSA's own example `ac-dc-meshed` (a CSV folder in its repository, kept as `tests/fixtures/pypsa/`) opens with
three DC buses and their lines skipped, the four links as fixed injections, nine snapshots skipped and the first
one's wind and load read, and solves `dc`, `ac` and `opf` with both engines agreeing to solver precision
(`chatlmp pypsa check`). Its `storage-hvdc` example (also a fixture) and `scigrid-de` (585 buses, standard line
types, 96 transformers, 38 storage units; `scripts/fetch_test_models.py pypsa`) open too, and their DC solves and
OPFs agree between the engines (scigrid-de's OPF at a non-unique optimum, [pypsa.md](pypsa.md#chatlmp-pypsa-check)).
Neither carries a dispatch, so scigrid-de's AC diverges on both engines, as it does in PyPSA without an LOPF first,
and storage-hvdc's OPF is infeasible without capacity expansion: properties of the files, which the solves report
(`pypsa check` exits 5 when both engines fail).

**What is refused, and the caps.** Only a `.nc` file with netCDF's own signature is read, and only as netCDF
(`import_from_netcdf`: PyPSA's `Network(path)` would pick a reader from the file name, and its HDF5 reader unpickles
PyTables object columns). PyPSA's HDF5 (`.h5`, `.hdf5`) and Excel files are refused with a message before any reader
sees them (an `.xlsx` is a zip, and is refused by name rather than expanded); a netCDF under another name is not
recognised, and a damaged one is refused as "not a readable netCDF file". Before PyPSA reads a netCDF, its declared sizes are checked
(5 million rows along any dimension, 4 GB of data, read lazily with xarray); a sidecar may inflate to 64 MB; a CSV
folder's files may hold 1 GB together. Zips have one budget per upload (4 GB
expanded and 20,000 files, nested zips included), no member may expand past the 2 GB a single uploaded file may
have, and a zip inside a nested zip is kept as a file, not expanded.

**One folder per upload, built once.** Zips (every format) and a PyPSA CSV folder are expanded into a folder under
`uploads/<id>/work/` that is built in a temporary folder and renamed into place in one step, keyed by the files'
names, sizes and times (`importers/build.built_dir`). Every process that loads the upload (the API, the CLI and each
N-1 pool worker, which re-imports it by id) reads that finished folder; a process that loses the race to build it
uses the winner's, and no load ever deletes one. Only an import clears `work/`, and an import that fails leaves
nothing expanded behind.

## Placement

`importers/placement.py` places an imported case's buses, in this order:

1. **Coordinates in the model**: AUX substation data, or the CGMES GL profile.
2. **A plug-in's placement** (`Plugin.placement`, [extending.md](extending.md#plug-ins)): every installed plug-in's
   runs on every import, after 1 and in load order, and is told whether the model placed itself. One that recognises
   the model's buses (by their PSS/E numbers and names against a market's published bus list, say) can put them at
   positions it knows, and any of them can record what it matched in `case.meta` under a key of its own, even when the
   model placed itself. The first that places the buses wins, and its answer is the case's `placement`. A placement
   that fails is a warning in the report, never a failed import. The core alone has none.
3. **Schematic**: a force-directed layout without a basemap, Kamada-Kawai up to 800 buses and Fruchterman-Reingold
   above. An upload's layout is cached in its own `work/` (`model/layout.cache_path`), never in the shared `cache/`,
   so it goes when the upload is deleted or re-imported.

In 1 and 2, buses without a position of their own sit next to their placed neighbours. A PyPSA network keeps its own
`x`, `y` or gets the schematic layout; no plug-in's placement runs on it.

## Costs

PSS/E and CIM files carry no generator costs. An imported case therefore gets three cost models:

- **default**: the studio fuel table, with units of unknown fuel priced as gas units of their size ($24-60/MWh,
  larger units cheaper). The OPF panel shows a notice while it is in use.
- **case**: the file's own costs, from MATPOWER `gencost` or a whole-case AUX.
- **uploaded**: costs from a CSV, a MATPOWER file or an AUX file, uploaded with the model or loaded later with
  **Load costs…** in the OPF panel.

A cost file loaded later is parsed before anything is kept: one that fails is refused with the reason and stored
nowhere. One that parses becomes the session's `uploaded` model, recorded in its edit log as a table by unit name
(`cost_model` with `costs`), so undo, an export, a snapshot and Copy as CLI carry it and no other session sees it. On an
uploaded case it is also kept with the upload, in its own `costs/` folder (it replaces the one loaded before), so the
costs come back whenever the case is opened. Every process that loads the upload, the API included, then loads it with
those costs as its `uploaded` model, so the case's fingerprint (and the snapshots and cached runs that carry it) is the
same everywhere. A kept file is only ever read as costs: a `.m` cost file next to a MATPOWER model, or one named like
the model's own file, never stands in for the network. A cost file uploaded with the model that cannot be read is a
warning in the import report, not a failed import. A PyPSA upload keeps its own costs: a cost file is listed as not
applied.

## What an imported case keeps

An imported case keeps what a later study of it needs, in `case.meta`:

- the topology and ratings (RATE_A/B/C);
- the resolved contingency list (`contingencies`: branches and units per contingency, and the actions each leaves
  out);
- the monitored set (`monitor`: branch and bus masks, voltage limits, interfaces);
- subsystem membership (`subsystems`);
- the PSS/E identities (`gen_ids`, `psse.xfmr3`, `psse.multisection`, and for node-breaker files `psse.bus_alias`,
  `psse.file_ends` and `psse.split_buses`) to map outage and constraint names written against the file's bus numbers
  back onto elements;
- how its buses were placed (`placement`), and whatever a plug-in's placement recorded.

So a study can take the case, apply an outage schedule as branch status, set loads and units from public data, and
run the SCOPF with the contingency list as its security constraints.

## Verification

`uv run pytest` runs every row (`tests/test_import_*.py`). The public test files come from
`uv run python -I scripts/fetch_test_models.py`, which pins every file's sha256; tests skip when the data is absent.

| Check | Reference | Result |
|---|---|---|
| Texas2k RAW (v32) vs the MATPOWER file of the same release | the published `.m` | Counts, types, kV, taps, shifts, shunts, ratings and statuses are identical. R/X/B agree within the two files' printed digits (the RAW prints 5 decimals, the `.m` 6). That leaves a Ybus difference of up to 35 pu, at a 0.00074-pu reactance printed as 0.000743 in the `.m`, and the AC solutions differ by \|ΔV\| 1.65e-4 pu and Δθ 0.02°. Taking the shared digits from one file makes Ybus and AC identical (0.0). |
| Texas2k, IEEE 118, IEEE 300: written as RAW at full precision and read back | the MATPOWER cases | **Ybus identical; AC \|ΔV\| and Δθ below 1e-8**, with and without reactive limits |
| MATPOWER's PSS/E test files (v29, v30, v33) | MATPOWER `psse2mpc` expected results | Bus, generator and branch tables within the `.m` print precision (5e-6) and Ybus within 1e-9, once MATPOWER's documented omissions are undone (magnetizing admittance, impedance correction, DC injections). AC within 1e-8 for `t_psse_case2`. Star-bus numbers match. |
| PowerModels.jl PSS/E v33 files | their MATPOWER equivalents | case24 and frankenstein_00: Ybus and AC identical. case14 and case30: identical once two differences in their data are neutralized. 3-winding legs, magnetizing values and transformer statuses match its unit expectations. |
| VeraGrid v35 node-breaker IEEE 14 files (written by PSS/E 35.3) | — | 16 substations, 93 nodes, 74 switching devices and 76 terminals collapse to the bus-branch model and solve. Opening the unit breaker at bus 2 takes its 319 MW unit out (the slack picks it up), opening line 4-5's breaker at bus 4 takes the line out, and a node at STATUS 0 drops its 21.7 MW load |
| Hand-written v29/v30/v31/v33/v34/v35 fixtures | values computed by hand | per-revision layouts (PSS/E 34.8's trailing NREG and NOD by its headers), CW/CZ/CM 2 and 3, impedance-correction tables (closed on their last line, as PSS/E writes them), DC/FACTS warnings, node-breaker merges, open breakers, out-of-service nodes, a split bus and contingencies named by the file's bus numbers; closing every device gives the BUS DATA's network back |
| ENTSO-E CGMES conformity models | each model's own solved state (SV) | MicroGrid BE/NL/BE+NL: \|ΔV\| ≤ 1.2e-4 pu, Δθ ≤ 0.015°. MiniGrid (3-winding): 9e-5 pu. SmallGrid: 1.4e-4 pu. CGMES 3.0 MicroGrid: ≤ 8.7e-5 pu. CGMES 3.0 MiniGrid, phase-shifter types 1-3 and PowerFlow: ≤ 1.5e-6 pu. Larger deviations elsewhere trace to the models: RealGrid's SVCs absorb in SV what SSH sets to zero, 3.0 SmallGrid's SV energizes lines its SSH has out, and MicroGrid T4's SV is not a solution of its SSH. |
| `.con`/`.mon`/`.sub` | parse → write → parse | round trip equal; resolution checked on synthetic cases; an IEEE 118 N-1 file resolves to exactly every in-service branch |
| Imported contingency lists through the N-1 engine | direct AC solves | identical loadings for multi-branch outages and unit trips; single-branch lists match N-1 outage by outage |
| Upload flow (API) | — | MATPOWER, whole-case AUX, RAW + AUX + `.con`, and `.m` + AUX + `.con/.mon/.sub` (the imported list as a background full-AC job on the worker pool): every tool runs, costs load from CSV, delete closes sessions |
| PyPSA netCDF: IEEE 118, Texas2k, two RAW uploads and an edited Texas2k session, exported and opened again; a network whose metadata needs the sidecar | the network that was written | **every component's frame identical, bit for bit**; the same metadata; the same DC solution (`tests/test_pypsa_io.py`) |
| PyPSA CSV folder of IEEE 118 | the network that was written | the same case to 1e-12; the report says the CSV is not exact |
| PyPSA's `ac-dc-meshed` example (CSV folder, and zipped) | — | the report's counts, skips and warnings; `dc`, `ac` and `opf` agree between the engines (`pypsa check`) |
| PyPSA's `storage-hvdc` and `scigrid-de` examples | — | `dc` agrees (and scigrid-de's `opf`); storage-hvdc's `opf` is infeasible on both engines (exit 5), scigrid-de's AC diverges on both and `pypsa check` says so |
| `cases export --to pypsa` of an edited Texas2k session (an outage, a unit off, a dispatch change, scaled load, a transfer, the other cost model), imported | the session | the same status, dispatch, loads and costs; DC flows within 1e-9 MW |
| IEEE 118 exported, then changed in PyPSA (a link, a storage unit, `s_max_pu`, three snapshots, a new line, a new bus with a load) | — | each is reported as changed and converted; `pypsa check` agrees on every one |
| A cost file that fails to parse, a `.m` cost file on a MATPOWER upload, a cost file named like the model's file; a re-import whose files no longer build; a process holding the case from before a re-import | — | nothing kept, the costs reload in a fresh process, the model is never replaced; the sessions stay open and the case lists as unavailable with the reason (opening it is 404, not 500); the old process loads the new model |
| One upload loaded by four processes at once, three times each (a CSV folder, a zipped CSV folder, a zipped RAW) | — | twelve complete, identical loads |
| A netCDF named `.h5`, `.hdf5`, `.xlsx` or `.bin`, a `.nc` that is not netCDF, a sidecar inflating past the cap, declared sizes past the cap | — | refused with a message; no PyPSA reader runs |
| A real `.xlsx` (a zip), a damaged `.nc`; three nested 6 MB zips under an 8 MB budget; a zip member larger than a file may be | — | refused by what they are, without server paths; the budget is the upload's; nothing is left in `work/` |
| A unit added in PyPSA (one at 500 $/MWh, one with no cost) to an exported two-model network | — | a cost row under each model (its own, or the fuel table's); the OPF does not dispatch the 500 $/MWh unit |
| PyPSA's two example networks and a converted foreign network, imported, exported and imported again | the export | opens as written, equal frames |
| A PyPSA network with every conversion above (types, tap on bus1, T model, `s_max_pu`, links, storage, `sign`, conductance, a DC bus, three snapshots) | PyPSA's own `pf` of the file at its first snapshot | \|V\| and θ within 1e-10 of the imported network's `pf`; both engines agree on it |

**Texas7k** (TAMU, 6,717 buses) was not tested: its download sits behind TAMU's email form, and this project
fills in no forms. The same importer reads it once whoever obtains the file uploads it.

## API

See [api.md](api.md#uploads) and `packages/server/src/chatlmp/api/uploads.py` (the import itself is the solver's
`importers/build.import_upload`): `POST /api/uploads`, then
`PUT /api/uploads/{id}/files/{name}` per file (raw body), `POST /api/uploads/{id}/import`, then
`POST /api/sessions {case: "upload-<id>"}`. Delete with `DELETE /api/uploads/{id}`. Costs:
`PUT /api/sessions/{sid}/costs/{name}`.

**Importing again.** `POST /api/uploads/{id}/import` on an upload already imported (after adding files) builds the
case first and swaps it in only when the build succeeds: the case's open sessions then close, and every process
still holding the old model (an N-1 pool worker) loads the new one on its next task, because each import carries a
new stamp. A build that fails changes nothing that is open: the sessions keep their case, and the upload lists as
unavailable ("import failed: …") until an import succeeds, since its files no longer build a model. To recover,
remove the file that broke it with `DELETE /api/uploads/{id}/files/{name}` and import again; the same works for a
first import that failed. Adding or removing a file changes the model only at the next import: each import builds
from a snapshot of the upload's files (hard links in `uploads/<id>/imported/<stamp>/`), and every process that loads
the case afterwards (an N-1 pool worker, the CLI, the API after a restart) reads that snapshot, so it loads the model
the open sessions hold, under their stamp.

**From the CLI.** `cases import <files…>` makes an upload the same way. An import that fails removes the
upload it made (the CLI has no remove command), and two inputs with the same file name are refused before anything is
made, since one would overwrite the other. A file name over 120 characters is shortened before its extension.
