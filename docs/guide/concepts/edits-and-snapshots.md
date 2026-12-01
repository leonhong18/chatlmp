# Edits and snapshots

*Part of the [Chat LMP documentation](../../index.md).*

Every network command acts on a **target**: a case, optionally a snapshot, and an ordered list of edits. The case
file never changes. Edits build a working state over it, the command solves that state, and a **snapshot** stores
case + edits under a content hash so you, an agent or the UI can come back to exactly the same network.

```
--case texas2k                    a case id (required unless --snapshot is given)
--snapshot 1a7bd35f40d7           a saved case + edits (replaces --case)
--edit "<op> key=value …"         an edit, applied in order after the snapshot's own (repeatable)
```

Over MCP the same three fields are `case`, `snapshot` and `edits`.

## The edit vocabulary

The UI's edits, extended for agents. `chatlmp edits` lists them with a JSON Schema each:

```
$ uv run chatlmp edits --format table
…
op                description                                                                                              example
----------------  -------------------------------------------------------------------------------------------------------  ------…
add_bus           add a bus at a place or at a station (sub=<bus>)                                                         --edit…
add_branch        add a line or transformer between two buses (impedances per unit on the system base)                     --edit…
add_gen           add a generating unit (or storage, without state of charge) at a bus                                     --edit…
add_load          add a load at a bus                                                                                      --edit…
remove            remove a bus (with everything connected to it), branch, unit or load                                     --edit…
set               set attributes of one bus, branch, unit or load (our names or PyPSA's)                                   --edit…
branch_status     open or close a branch                                                                                   --edit…
branch_rating     set a branch rating (rate A is enforced by every tool)                                                   --edit…
branch_impedance  set r, x, b or scale x (a new factorization)                                                             --edit…
constraint_limit  the limit of an imported interface, or a branch's rate A                                                 --edit…
load_scale        scale P and Q load in an area, zone, at a bus or everywhere; redispatched over online units by headroom  --edit…
transfer          inject MW at a source group and withdraw it at a sink group (no unit limits)                             --edit…
gen_p             one unit's MW                                                                                            --edit…
gen_v             one unit's voltage setpoint (pu)                                                                         --edit…
gen_status        start or trip a unit                                                                                     --edit…
renewables        wind and solar availability as a share of nameplate                                                      --edit…
cost_model        studio or case costs, or a table of your own (costs=, or file= with a JSON table)                        --edit…
reset             back to the case                                                                                         --edit…
restore_branches  close every branch opened by an edit                                                                     --edit…
```

The fields: `branch_status` takes `branch` and `on` (omit `on` to toggle); `branch_rating` takes `branch`, `mva` and
`which` (`a`, `b` or `c`; default `a`, the rating every tool enforces); `branch_impedance` takes `r`, `x`, `b` or
`x_scale`; `load_scale` takes exactly one of `area`, `zone` or `bus` and a `factor` from 0 to 3; `transfer` takes
`source`, `sink` (groups such as `area:5`, `bus:1891`, `buses:1,2,3`, `system:0`), `mw` and `basis`; `gen_p`,
`gen_v` and `gen_status` take `gen` and `mw`, `pu` or `on`; `renewables` takes `fraction` from 0 to 1. See
[Cases](cases.md#naming-elements) for how branches, buses and units are named.

The first six change the network itself: add a bus, branch, unit or load, remove one, or set any attribute. They are
edits like the rest (undoable, replayed, part of the snapshot id), and [flexibility.md](../../flexibility.md) has their
fields and how references behave after a removal. [`compare`](../../compare.md) runs two states of one case side by
side and returns the edit list between them as a patch, which any targeted command applies with `--edits-file`.

## Two forms, one edit

An edit is a shorthand string or a JSON object. In the shorthand each value is read as JSON where it parses
(`1.1`, `false`) and as a string otherwise, and `kind:id` becomes a group. Both forms are validated against the
schema and normalised before anything is solved, so these are the same edit:

```
--edit "load_scale area=5 factor=1.1"
--edit '{"op": "load_scale", "area": 5, "factor": 1.1}'
```

A bad op or field fails at once with exit 2 and a `fix` line listing the fields. An edit that is well formed but
names something the case lacks fails with exit 3 and says what is missing: `edit 1 (load_scale): no area 9 in this
case`, or `no branch 99999 (row 99999 is not in this network: out of range, or removed by an edit)`.

## Order of application

Edits apply one at a time, the snapshot's first, then each `--edit` in the order given.

- **Each edit sets a value, it does not accumulate.** A second `load_scale area=5 factor=1.2` replaces 1.1; it does
  not make 1.32. Area, zone and bus factors multiply each other.
- **Redispatch happens at each edit.** `load_scale` and `renewables` spread the MW change over online units by their
  headroom at that moment, so a later `gen_p` overrides what an earlier redispatch gave that unit, and a later
  `load_scale` may move a unit you set.
- `reset` returns to the case, and the edits after it start from there. `restore_branches` closes every branch an
  edit opened and leaves the rest alone.
- A case without a network (a plug-in's PTDF-form case, say) takes no edits, and every network command refuses it.

## Snapshots

`snapshot create` applies the edits to check they work, then stores the target. The id is the first 12 hex digits of the SHA-256
of the canonical JSON of the case id, the case fingerprint and the normalised edits, so the same inputs always give
the same id. Running the same request twice, once in shorthand and once in JSON:

```
$ uv run chatlmp snapshot create --case texas2k --edit "load_scale area=5 factor=1.1" \
    --edit "branch_status branch=2947 on=false" --label "west +10%, 2947 open"
{"command": "snapshot.create", "schema_version": 2, "snapshot": "1a7bd35f40d7", "case": "texas2k",
 "edits": [{"op": "load_scale", "factor": 1.1, "area": 5}, {"op": "branch_status", "branch": 2947, "on": false}],
 "label": "west +10%, 2947 open", "ui": "http://127.0.0.1:5190/?snapshot=1a7bd35f40d7", …}
$ uv run chatlmp snapshot create --case texas2k --edit '{"op": "load_scale", "area": 5, "factor": 1.1}' \
    --edit '{"op": "branch_status", "branch": 2947, "on": false}'
{"command": "snapshot.create", "schema_version": 2, "snapshot": "1a7bd35f40d7", … "label": "west +10%, 2947 open", …}
```

The first label stored stays. Branch references are stored as written, so `branch=1968-1891-1` (the same line as
2947) gives a different id (`5c1ff95eb863`) for the same network: pick one style and keep to it.

- `snapshot show <id>` prints the case, its fingerprint, the edits, the label and the parent snapshot.
- `snapshot list` lists them, newest first.
- `--snapshot <id>` uses one; further `--edit`s apply on top, and a snapshot made that way records its parent.
- A snapshot made before the case was rebuilt refuses to run (exit 4, "made on another build"), because its edits
  were checked against the old fingerprint. Re-create it from the edits that `snapshot show` prints.

Snapshots live in `snapshots/` under `$CHATLMP_DATA` (or `$CHATLMP_AGENT_DATA`); those of an uploaded case
stay under that upload and are deleted with it.

## From an agent to the UI, and back

`chatlmp ui <id>` prints the link that opens a snapshot in the UI:

```
$ uv run chatlmp ui 1a7bd35f40d7
{"command": "ui", "schema_version": 2, "url": "http://127.0.0.1:5190/?snapshot=1a7bd35f40d7", "snapshot": "1a7bd35f40d7",
 "case": "texas2k", "ui_running": false, "next": ["start the UI with `scripts/dev`, then open the url"]}
```

The port follows `CHATLMP_UI_PORT` (5180 by default; these docs were run on 5190). The UI opens the snapshot's
case and applies each edit as an ordinary edit, so every one is in the undo history: ⌘Z steps back through them
and ⇧⌘Z forward. If the snapshot cannot open, the usual case opens instead.

The other way: **Hand this session to an agent** in the command palette (`/`) saves the session on screen as a
snapshot and copies a ready-to-run command (`chatlmp opf --snapshot <id>`). It takes the edits in the undo
history, not the ones you undid. `chatlmp snapshot pull` does the same from the CLI: it asks the running API on
127.0.0.1 for its most recently used session (`--session` picks another). It needs `scripts/dev` running, so its
output is not shown here.

The UI keeps up to 200 edits of history; past that, hand-off refuses (reset, or re-create the edits). Any edit
cancels a running N-1, SCOPF, transfer or hosting run in that session, since its network no longer matches.

## The edit list

The studio lists the session's edits in its **edit list** (the top bar's Edits button;
[Network view](../tools/network-view.md#the-edit-list)): every edit since the last `reset`, in order, each with a
plain label that says what changed from what to what ("rating 1,207 → 966 MVA (80%)"). Three things make it the same
target the CLI takes:

- each edit the inspectors make is an op of this vocabulary with absolute values, so `--edit` replays it exactly (a
  derate pick sends `set branch=2921 rate=965.66`, not "80%");
- **Copy as CLI** writes the target as a command, `chatlmp dc --case texas2k --edit "…" --edit "…"` (`ac`, `opf`, or
  `scopf` with the security-constrained run's options as flags, to match what the map shows), and **Copy as MCP** the
  same target as a tool call; `tests/test_edit_list.py` runs the copied commands and checks they give the studio's max
  loading, its AC losses, its OPF's lambda and the security-constrained lambda and binding pairs;
- **Save as snapshot** stores it, as hand-off does, under a label.

Removing an edit from the list applies the later edits again without it, all or nothing: if one of them no longer
applies (a line added by the removed edit, say), nothing changes and a notice says why. The edit last removed can be
put back where it was.

![The Outage tool after opening one 345 kV line: the open branch is listed with Restore all, and the edit is in the undo history (Thermal dark)](../../screenshots/thermal-dark-outage.webp)<br><sub>[© OpenStreetMap contributors, ODbL](https://www.openstreetmap.org/copyright)</sub>

## See also

- [Cases](cases.md): element references
- [Power flow](power-flow.md): what a solve of the target returns
- [Network view](../tools/network-view.md): undo, the command palette and the inspector
- [Sweeps and tuning](sweeps-and-tune.md): edits with parameters, a snapshot per scenario
- CLI: [`snapshot create`](../../reference/cli.md#chatlmp-snapshot-create), [`edits`](../../reference/cli.md#chatlmp-edits), [`ui`](../../reference/cli.md#chatlmp-ui); MCP: [`snapshot_create`](../../reference/mcp.md#snapshot_create)
