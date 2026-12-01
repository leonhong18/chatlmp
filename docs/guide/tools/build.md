# Build (Z)

*Part of the [Chat LMP documentation](../../index.md).*

**What it answers:** what would the grid do with a plant here, a data centre's load there, a new line between two
stations, or without this line, unit or bus? Add or remove an element in a couple of clicks and the network re-solves,
the map shows where the flow moved, and one line reads the price load pays, the most loaded branch and the overloads
before and after.

| A substation added on empty map, connected by a line and given a load (Thermal dark) | Transit light |
|---|---|
| ![The Build panel after a load was added at a new substation: the line it was connected by is drawn with a dashed casing, the new station is ringed, the lines show the change in loading since the edit, the panel reads the load-weighted LMP and max loading before and after, and the substation's inspector lists the new load with its Remove button (Thermal dark)](../../screenshots/thermal-dark-build.webp)<br><sub>[© OpenStreetMap contributors, ODbL](https://www.openstreetmap.org/copyright)</sub> | ![The same in Transit light](../../screenshots/transit-light-build.webp)<br><sub>[© OpenStreetMap contributors, ODbL](https://www.openstreetmap.org/copyright)</sub> |

## Steps

1. Press **Z** to open the Build panel (it opens on any case with a network: Texas2k, the IEEE cases or a model you
   opened). With nothing built yet it says so, and offers **Connect**.
2. **Add at a station.** Click a station: the panel opens **At** that station with **Add unit**, **Add load** and
   **Add bus**, and its inspector opens beside the map. Each form is three fields deep (a unit's name, capacity and
   fuel; a load's name, MW and bus; a bus's voltage and name), with the rest under **More**. **Enter** applies.
   - A unit runs at full output by default (the reference bus balances it; an OPF re-dispatches it), and its energy cost
     comes from the studio fuel table, shown in the form before you apply it. **Battery storage** charges and
     discharges (Pmin = −Pmax); no state of charge is modelled.
   - A load takes its bus's own power factor (0.2 MVAr per MW on a bus without load).
   - A bus is a new voltage level at the station: its place, area and zone are the station's. Connect it with a
     transformer next (the panel offers it).
3. **A new substation.** Click empty map: **New substation here** fills in the point, and the area and zone of the
   nearest station (named, with its distance). Pick its voltage and press Enter. It is not connected yet, and the panel
   says so with **Connect**.
4. **Connect: a line or a transformer.** Press **Connect** (or the panel's Connect after adding a substation or a bus),
   click the station at one end (an anchor is drawn), then the other (a dashed link joins them). The form offers each
   end's buses by voltage. Between equal voltages it is a line: its length starts at the straight-line distance between
   the stations, and r, x, b and the rating come from the typical values for the class (below), named in the form with
   their source. On a case without geography (the IEEE cases, a model placed on a schematic layout) the map has no
   distances, so the length starts empty and is yours to give (or type x under **More**). Between two voltages it is a
   transformer, with a typical bank for the pair of classes; click the same station twice for a transformer between two
   of its own buses. Enter applies; **Esc** steps back through the pick.
5. **Remove.** Select any element and remove it from the inspector: **Remove** beside **Open branch** on a line or
   transformer, **Remove** beside **Trip** on each of a station's units and beside each load, and **Remove bus…** on a
   station, which lists its buses by voltage with what goes with each ("345 kV · Monahans 2 345 #1873 · 5 branches, 1
   unit (400 MW)"). **Add here** on a station's inspector opens the Build panel at that station.
6. ⌘Z undoes any change and ⇧⌘Z redoes it, each to the exact earlier state.

## Reading the result

- **The before/after line** names the change ("Add unit New unit 1 at Monahans 2 345, 400 MW gas") and reads
  `load-weighted LMP $26.38 → $26.39 · max loading 81% → 83% · 2 new overloads`. The price is the DC-OPF's bus LMPs
  averaged with each bus's load as its weight, the mean price the load pays, from an OPF on each side of the change. It
  is not λ: λ is the price at the reference bus, and an edit that removes or empties the reference (its unit, or its
  bus) makes λ another bus's price, so λ before and after can move the wrong way. The OPFs are on by default below 5,000
  buses (on a larger case each takes several seconds, so they start off; the panel's checkbox turns them on or off).
- **Lines show Δ since last edit** after each change, as in [Outage](outage.md): a branch is coloured by the change in
  its loading, and a new line shows its whole flow as the change.
- **What you added pulses** for two seconds, then stays apart from the case's own elements: a dashed casing on a branch,
  a ring on its station, in each theme's own colour (the legend explains it). Removed elements leave the map.
- **Islands are said out loud.** A change that cuts loaded buses off from generation reads "It islands 1 bus, 150 MW
  unserved" with **Connect it back** (Connect, from the islanded station); the panel's status chip says it too. An
  island with its own generation and load stays live.
- **Your changes** is the [edit list](network-view.md#the-edit-list), its added and removed elements first (**All
  edits** shows the derates and outages too), each removable on its own, with **Copy as CLI**, **Copy as MCP** and
  **Save as snapshot**. Under it, the last change as the CLI writes it, which is the grammar an agent uses. An add that a
  later edit uses (a bus a line was drawn to, a unit later derated) is not taken off alone: the list names that edit
  ("Edit 2 (Add line …) uses bus 2008, which this one adds: take edit 2 off first"). Taking an edit off says what it
  islands, as the change itself would.

## Typical values

Every added line or transformer starts from a table of typical values per voltage class, which the form names. A case
can carry its own table (`case.meta["line_params"]`, in the same shape: [flexibility.md](../../flexibility.md#the-build-tool));
its rows replace these class by class, and the form then names that source instead.

Lines: one overhead circuit, 60 Hz, positive sequence, per km of length. The values are computed from the conductor's
data on a phase spacing typical of US designs at the class (x from the bundle's geometric mean radius and the phases'
geometric mean distance, b likewise from its radius), and the rating is the conductor's ampacity × subconductors ×
√3·kV. A voltage between classes takes the nearest class's conductor and spacing, with the rating scaled to its own kV
(the same ampacity: an 86 kV line on the 69 kV row's Drake is rated 108 × 86/69 = 135 MVA); below the lowest class
(69 kV) the form offers no rating and asks for one. ACTIVSg2000's own 345 and 115 kV lines (Texas2k) lie within 10% in
x and b and 15% in rating (`tests/test_typical.py`).

**Sources.** The conductor data (outside diameter, GMR, 60 Hz AC resistance and approximate current-carrying capacity)
are the values tabulated in Glover, Sarma and Overbye, *Power System Analysis and Design*, Table A.4 (ACSR conductor
characteristics). The rest are chosen typical values, not data: which conductor
and bundle each class uses, its phase GMD, the 0.457 m (18 in) bundle spacing, and the transformer banks' size, X and
X/R below.

| kV | Conductor | Phase GMD, m | r, Ω/km | x, Ω/km | b, µS/km | Rating, MVA |
|---|---|---|---|---|---|---|
| 69 | ACSR 795 kcmil (Drake) | 3 | 0.0798 | 0.42 | 3.911 | 108 |
| 115 | ACSR 795 kcmil (Drake) | 4 | 0.0798 | 0.4417 | 3.712 | 181 |
| 138 | ACSR 795 kcmil (Drake) | 4.6 | 0.0798 | 0.4522 | 3.622 | 217 |
| 161 | ACSR 954 kcmil (Cardinal) | 5.5 | 0.0669 | 0.4605 | 3.56 | 278 |
| 230 | ACSR 1272 kcmil (Bittern) | 7 | 0.0505 | 0.471 | 3.486 | 478 |
| 345 | 2 × ACSR 954 kcmil (Cardinal) | 8.5 | 0.03345 | 0.3568 | 4.534 | 1,190 |
| 500 | 3 × ACSR 954 kcmil (Cardinal) | 11.5 | 0.0223 | 0.3342 | 4.81 | 2,588 |
| 765 | 4 × ACSR 954 kcmil (Cardinal) | 14.5 | 0.01673 | 0.3224 | 4.968 | 5,279 |

Transformers: X 0.12 pu on the bank's own base at 300 kV and above (0.10 below), X/R 30, and a bank of 1,500 MVA at
765/345 kV, 1,000-1,200 MVA at 500 kV, 600 MVA at 345/138 and 345/115 kV, 400 MVA at 230/138 kV, 100 MVA at
138/69 kV; the form converts X to the system base. Units' energy costs are the studio fuel table's
([OPF and SCOPF](../concepts/opf-and-scopf.md#what-the-numbers-mean)).

## Caveats

- Typical values sketch a plan; they are not a design. The straight-line length is shorter than a route, so set the
  length you mean.
- A unit added at full output moves the reference bus's dispatch by as much, in a power flow; an OPF re-dispatches.
- Adding a unit at a load bus makes it a voltage-controlled bus (MATPOWER's convention).
- Removing a bus removes its branches, units, loads and shunts; removing the reference bus is allowed (each live island
  picks its own).
- Every change is an edit: other tools run on the network with it, and it cancels any N-1, SCOPF, transfer capability
  or hosting job that is running.

## From an agent

Each change is one of the CLI's ops, with the same names and units ([flexibility.md](../../flexibility.md#the-ops)):

```
chatlmp edit add bus name='Pecos West 345' number=90001 kv=345 lon=-103.5 lat=31.4 --edits-file plan.json
chatlmp edit add line name='Pecos tie' from=90001 to=1858 x=0.0083 r=0.0009 b=0.12 rate=1190 --edits-file plan.json
chatlmp edit add gen name='New unit 1' bus=90001 pmax=500 p=500 fuel=gas cost=24.88 --edits-file plan.json
chatlmp edit remove branch=1855-1873-1 --edits-file plan.json
chatlmp dc --case texas2k --edits-file plan.json
```

**Copy as CLI** writes exactly that for whatever you built in the studio, and **Save as snapshot** hands it to an agent
whole. References: [`chatlmp edit`](../../reference/cli.md#chatlmp-edit), MCP tool [`edit`](../../reference/mcp.md#edit).

## See also

- [Flexible networks](../../flexibility.md): identity, removal, islands and the PyPSA mapping behind every change
- [Edits and snapshots](../concepts/edits-and-snapshots.md): undo, redo and handing a state to an agent
- [Outage](outage.md): opening and closing what is already there
- [Hosting](hosting.md): how much a bus can take before any N-1 violation, before you add it
