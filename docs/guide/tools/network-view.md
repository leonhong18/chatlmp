# Network view (N)

*Part of the [Chat LMP documentation](../../index.md).*

**What it is:** the map and the analysis tools for the open case. The top bar picks the case and shows its
headline numbers, the tool rail on the left opens one tool at a time, the map draws the solved network, and the
inspector on the right explains whatever you click. Press **N** to come back to it from the Runs page.

## The welcome view

Chat LMP opens no case on its own. Unless the URL names a case (`?case=`) or a snapshot (`?snapshot=`), it shows a
welcome card. **Start here** offers the two sample cases, **Texas2k** (a small synthetic grid) and **IEEE 118**,
each AC-solved when you pick it; then **Open case…** for your own model, the **Runs** page (R), **Agents** (copies
the line that connects Claude Code to the MCP server) and **Keyboard shortcuts**. **Cases** lists every case with its
description: Texas2k, IEEE 118, IEEE 300 and the models you opened. A case that is not available is greyed out with
the reason (the sample cases come from `scripts/fetch_cases.py`). A plug-in package can add cases and mark one the
default: that case then opens behind the card and leads **Start here**. The Chat LMP logo brings the card back, as
does `/` then "Welcome".

## Opening a case

The case picker in the top bar lists the built-in cases and your uploads, with the bus and branch counts and the
upload button ([Open case…](open-case.md)) beside it. A case that fails to open offers **Retry** or another case.

## The tool rail and the panel

The rail lists the tools the open case supports: Solve S, Outage O, Build Z, Transfer T, Hosting X, Contingency C,
OPF P, Time series J and Lab L (a plug-in's tools join them on the cases they serve). Press a tool's key or click it; press it again (or `[`) to hide the panel. **Flow** at the bottom of the rail pauses the
particle animation (F). The [tools index](index.md) has one page per tool.

## Reading the map

| Element | What it shows |
|---|---|
| Line colour | branch loading as % of its rating, on the theme's ramp with stops at 0, 40, 70, 90, 100 and 120%. A case with no ratings (IEEE 118, 300) shows flow as % of the largest flow instead. |
| Line width | voltage class first; within a class a line widens with loading (about 1.7× as wide at 100% as unloaded) |
| Particles | power flow: they move in the direction of the MW flow, faster for more MW |
| Dashed line | an open (switched-out) branch |
| Hollow outline | a branch whose rating, impedance or tap an edit changed, in the theme's edit colour |
| Dot at a station's upper right | a unit, a load or a bus's load there was edited |
| Bus colour | after an AC solve, the voltage of the substation's highest-voltage bus, 0.94 to 1.06 pu |

**K** cycles the line colouring: **Loading**, **kV class** and **Δ flow** (change since the previous solve, ±25% of
rating). **V** cycles the contour, a surface interpolated between substations: **Voltage** (AC only), **Angle** and
**LMP** (after an [OPF](opf.md)). The Solve panel's **Display** section sets the same options; **0** fits the whole
network. A plug-in's case can add colourings and contours of its own.

The legend in the lower left always says what the current colours mean. Hovering shows a tooltip with the element's
name, kV, MW and loading.

## The inspector

Click a **branch** for its flow and loading, its ends, reactive flow (AC) and, after an OPF, its shadow price, and
edit it in place:
- **Open branch** / **Close branch** takes it out of service or puts it back, in one click.
- **Rating** is rate A in MVA, the limit every tool enforces. Type a value, or a share of the case's rating such as
  `80%`, and press Enter; or click a derate pick: **100%**, **90%**, **80%** or **50%** of the case's rating. **Rate B**
  and **Rate C** follow where the case has them.
- **Impedance** (and **tap** for a transformer) opens under its disclosure: r, x and b in per unit on the system base,
  the tap ratio and the phase shift in degrees. The collapsed line shows r / x / b.

**If this branch trips** lists the six branches that would pick up most of its flow, as [LODFs](../glossary.md#lodf),
each clickable; a radial branch says that opening it islands part of the network.

| A 345 kV line derated to 80% (Thermal dark) | The same edit in Transit light |
|---|---|
| ![The branch inspector after the 80% derate pick: the rating field shows 965.7 MVA with the case's 1,207.1 under it, the line's loading has risen from 14.2% to 17.8%, the impedance disclosure is open, and the map draws the line with the edit outline (Thermal dark)](../../screenshots/thermal-dark-edit-branch.webp)<br><sub>[© OpenStreetMap contributors, ODbL](https://www.openstreetmap.org/copyright)</sub> | ![The same derate in Transit light](../../screenshots/transit-light-edit-branch.webp)<br><sub>[© OpenStreetMap contributors, ODbL](https://www.openstreetmap.org/copyright)</sub> |

Click a **substation** for its buses (number, kV, V pu, angle, load MW and, after an OPF, the LMP; a voltage outside
the bus's limits is highlighted), its generators and its loads:
- each **generator** shows its fuel and dispatch against Pmax, a **Trip** / **Start** button, its **Capacity** (Pmax,
  with the same derate picks against the case's Pmax), its **Dispatch** (MW; the reference bus balances the change),
  **Voltage setpoint** (pu), **Pmin** and **Energy cost** ($/MWh, the price the [OPF](opf.md) puts on it). A pick
  that would fall below the unit's Pmin is disabled and says so. Under the `case` cost model the unit's price comes from
  that model's own table, so its cost field is read-only (switch to studio costs in [Solve](solve.md) to edit it);
- each **load** has its MW and picks at **0%**, **50%**, **90%**, **110%** and **120%** of the case's load. Its MVAr
  follow at the case's power factor.

**Transfer source** and **Transfer sink** send the substation to the [Transfer](transfer.md) tool.

Every change is one edit: it re-solves in the current mode (AC or DC), joins the undo history and the
[edit list](#the-edit-list), and a field the session has moved from the case shows the case's value under it in the
edit colour. Each edit is an op of the CLI's own vocabulary with absolute values (a pick or a typed percent becomes
MW or MVA before it is sent), so the CLI runs exactly the same edit: `set branch=… rate=…`, `set gen=… pmax=…`,
`gen_status gen=… on=false`, `set load=… pd=… qd=…` (`chatlmp edits` lists them, with worked examples).

A plug-in's case can add sections of its own to the inspector. Esc or `]` closes the inspector.

## The edit list

The top bar's **Edits** button (next to undo, with a count of the active edits) opens the list of everything you
changed, in order, each with a plain label:
"Crosbyton 345 – O'Donnell 345: rating 1,207 → 966 MVA (80%)", "Unit 1559-1 at Girvin G3 (wind): off". Click a row to
select its element and fly to it.

- **×** removes one edit on its own: the edits after it are applied again without it and the network re-solves.
  **Put back** returns the edit last removed to its place. (Removing rewrites the history from that edit on, so the
  redo history goes, as after any new edit; ⌘Z then steps back through the edits that remain.) While an edit is on its
  way to the server, × and Put back wait (and the inspector's fields hold still), so changes go one at a time; should
  the list on screen be out of date anyway (another window on the same session edited it), nothing changes, a notice
  says so and the list shows the edits as they are. Past the undo history's 200 edits the older ones still apply, are
  counted under the list and stay as they are; the 200 listed can each be removed.
- **Copy as CLI** copies the command that runs the whole scenario as the map shows it: `chatlmp dc|ac --case <case>
  --edit "…" …` in the current solve mode; `chatlmp opf …` while the map shows the OPF's prices; and while it shows
  the security-constrained mode's prices, `chatlmp scopf …` with the options that run used, each that differs from its
  default as a flag (`--reserves asdc --reference load --monitor-min-kv 345`). The command is also shown under the
  buttons. **Copy as MCP** copies the matching tool call (`{"name": "opf", "arguments": {"case": …, "edits": […]}}`);
  `scopf` is not among the tools a default `chatlmp mcp` lists, so its call goes through the `run` tool it does list,
  `{"name": "run", "arguments": {"command": "scopf", "input": {…}}}`. A Lab engine choice the session changed comes
  along as `--engine`.
- **Save as snapshot** stores the scenario under an optional label; reopen it from the [Runs](runs.md) page (R) or
  its link. A snapshot is its case and edits, so the same scenario saved again is the same snapshot with its first
  label: the list says so when the label typed is not the one kept.

| The edit list over a substation's units (Thermal dark) | Transit light |
|---|---|
| ![The edit list with three edits (a line derated to 80%, a unit derated to 80%, another unit off), Copy as CLI's command under the buttons and a saved snapshot, beside the substation inspector with the derated unit's capacity and dispatch marked as edited (Thermal dark)](../../screenshots/thermal-dark-edit-list.webp)<br><sub>[© OpenStreetMap contributors, ODbL](https://www.openstreetmap.org/copyright)</sub> | ![The same list in Transit light](../../screenshots/transit-light-edit-list.webp)<br><sub>[© OpenStreetMap contributors, ODbL](https://www.openstreetmap.org/copyright)</sub> |

The list sits in a drawer under the top bar, beside the inspector, so it is one click from any tool and never takes
the tool panel's place: an open OPF, Transfer or Contingency panel stays in view and follows each edit as it comes and
goes. In a window narrower than 1,100 px, where the panel, the drawer and the inspector do not fit side by side, it lies
over the inspector instead. The legend explains the map's edit marks and opens the list too. A `reset` (Solve's **Reset case**) clears the
list; the edits before it stay in the undo history.

## The Imported model card

On a model you opened, the [Solve](solve.md) panel has an **Imported model** card: the files, how the buses were
placed, the imported contingencies and monitored set, with **Report** (the import report) and **Delete upload**
([Open case…](open-case.md)). A plug-in's case can add cards of its own to the panel.

## The command palette (/)

Press `/` (or the search icon) and type. It finds substations by name or bus number and branches by name, and runs
commands: switch view, open another case, **Open case…**, **Welcome**, **Keyboard shortcuts**, a theme by name, and
**Light / dark / auto**. ↑ ↓ move, Enter goes; a substation or branch is selected and the map flies to it.

**Edit list** opens the [edit list](#the-edit-list). **Hand this session to an agent** (on a case with a network) saves the session's case and edits as a
[snapshot](../glossary.md#snapshot) and copies the command that runs it, `chatlmp opf --snapshot <id>`, to the
clipboard; a notice shows the id. An agent can also pull the running session itself with
[`chatlmp snapshot pull`](../../reference/cli.md#chatlmp-snapshot-pull).

## The keyboard map (?)

`?` opens every key the app handles, by group: Navigation, Tools (those the open case does not offer are dimmed,
with where they apply), Solve and edit, the open tool's own keys, and View. Besides the tool keys: **A** / **D** solve
AC / DC, **Enter** re-solves, **⌘Z** / **⇧⌘Z** undo and redo (Ctrl on Windows and Linux), **Z** opens the
[Build](build.md) tool, whose panel shows the [edit list](#the-edit-list), **Esc** closes a dialog or clears the
selection, and the map keys (K, V, F, 0, `[`, `]`) and theme keys (Y, M) work as described on this page.

## Undo and redo

Every change to the network is an [edit](../glossary.md#edit): switching a branch, a rating or impedance, a
generator's MW, setpoint, status, capacity, Pmin or cost, a load, a scenario slider, the cost model. ⌘Z undoes the last
one and ⇧⌘Z redoes it; the buttons' tooltips name the edit. The [edit list](#the-edit-list) removes any one of them.
A session keeps the last 200. An edit clears tool results that described the old state (an OPF, an N-1 run);
a transfer's PTDF and an open OPF re-run on their own. See [Edits and snapshots](../concepts/edits-and-snapshots.md).

## Themes

**Y** cycles Live Wire → Transit → Thermal (the default), and **M** cycles Light → Dark → Auto (Auto follows the
system). The theme menu in the top bar does the same. The choice is kept in the browser; `?theme=transit&mode=light`
in the URL sets it for one link.

| | Light | Dark |
|---|---|---|
| **Live Wire**: glow on dark, deep inks on light | ![Texas2k in Live Wire light](../../screenshots/overview-livewire-light.webp)<br><sub>[© OpenStreetMap contributors, ODbL](https://www.openstreetmap.org/copyright)</sub> | ![Texas2k in Live Wire dark](../../screenshots/overview-livewire-dark.webp)<br><sub>[© OpenStreetMap contributors, ODbL](https://www.openstreetmap.org/copyright)</sub> |
| **Transit**: flat tiered lines, station markers | ![Texas2k in Transit light](../../screenshots/overview-transit-light.webp)<br><sub>[© OpenStreetMap contributors, ODbL](https://www.openstreetmap.org/copyright)</sub> | ![Texas2k in Transit dark](../../screenshots/overview-transit-dark.webp)<br><sub>[© OpenStreetMap contributors, ODbL](https://www.openstreetmap.org/copyright)</sub> |
| **Thermal**: sequential ramp, MW-sized plants | ![Texas2k in Thermal light](../../screenshots/overview-thermal-light.webp)<br><sub>[© OpenStreetMap contributors, ODbL](https://www.openstreetmap.org/copyright)</sub> | ![Texas2k in Thermal dark](../../screenshots/overview-thermal-dark.webp)<br><sub>[© OpenStreetMap contributors, ODbL](https://www.openstreetmap.org/copyright)</sub> |

## From an agent

The map has no CLI of its own, but everything on it does. `cases list` is the case picker, and a snapshot is a
session's case plus edits:

```
$ uv run chatlmp cases list | jq -c '.cases[] | {id, title, available, uploaded}'
{"id":"texas2k","title":"Texas2k · ACTIVSg2000","available":true,"uploaded":false}
{"id":"ieee118","title":"IEEE 118-bus","available":true,"uploaded":false}
{"id":"ieee300","title":"IEEE 300-bus","available":true,"uploaded":false}

$ uv run chatlmp snapshot create --case texas2k --edit "branch_status branch=1834 on=false" --label "line 1834 out"
{"command": "snapshot.create", "schema_version": 2, "snapshot": "3d65ca3fe7f6", "case": "texas2k",
 "edits": [{"op": "branch_status", "branch": 1834, "on": false}], "label": "line 1834 out",
 "ui": "http://127.0.0.1:5180/?snapshot=3d65ca3fe7f6", "next": ["chatlmp opf --snapshot 3d65ca3fe7f6", …]}
```

The `ui` link opens the snapshot in the browser. References:
[`cases list`](../../reference/cli.md#chatlmp-cases-list),
[`snapshot create`](../../reference/cli.md#chatlmp-snapshot-create), [`ui`](../../reference/cli.md#chatlmp-ui); MCP
tool [`snapshot_create`](../../reference/mcp.md#snapshot_create).

## See also

- [Getting started](../getting-started.md): a first session, step by step
- [Solve](solve.md): the panel the Imported model card lives in
- [Cases](../concepts/cases.md): what each case is and where it comes from
- [Data and provenance](../concepts/data-and-provenance.md): where the data comes from
- [Edits and snapshots](../concepts/edits-and-snapshots.md): undo, snapshots and handing a session over
