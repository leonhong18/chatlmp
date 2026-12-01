# Flexible networks: add, remove and set buses, branches, units and loads

*Part of the [Chat LMP documentation](index.md).*

Any grid case (Texas2k, the IEEE cases, an uploaded model, a plug-in's grid case) can be changed element by
element: add a bus, a line or transformer, a generating unit or a load; remove any of them; set any attribute. Every
change is an **edit**: an op in the session's ordered edit log, applied to the case's `pypsa.Network` through PyPSA's
component API, undoable, replayable, and part of the snapshot id and run hash like every other edit. Every solve and
study (DC, AC, OPF, SCOPF, N-1, sensitivities, transfer, hosting, time series, sweeps, tuning) runs on the edited
network, from the CLI, the MCP server and the API alike. In the studio the Build tool (Z) adds and removes elements on
the map ([The Build tool](#the-build-tool)), and a snapshot of an agent's edits opens there too (`chatlmp ui <snapshot>`).

```
chatlmp edit add bus name='Pecos West 345' number=90001 kv=345 sub=1858 --edits-file plan.json
chatlmp edit add line name=pecos-tie from=90001 to=1858 x=0.0083 r=0.0009 b=0.12 rate=1200 --edits-file plan.json
chatlmp edit add gen name=my-ccgt bus=90001 pmax=500 pmin=150 fuel=gas cost=24.5 --edits-file plan.json
chatlmp edit check --case texas2k --edits-file plan.json      # apply without solving: labels, islands, snapshot id
chatlmp opf --case texas2k --edits-file plan.json             # any command takes the same edits
chatlmp dc --case texas2k --edit "remove branch=1855-1858-1" --edit "set gen=12 pmax=400 cost=22"
```

## The model

A session holds two things:

- **The Network**: the case's `pypsa.Network`, shared and never edited, until an edit changes the network; then the
  session's own copy (`Session.net`). Network ops (`add_*`, `remove`, `set` of network attributes, and the older
  `branch_rating`, `branch_impedance`, `constraint_limit`) change it in place: `n.add`, `n.remove` or an assignment on a
  static frame, with the builder's unit conversions (`pypsa_model/build.py`). The kernels run on its array view
  (`pypsa_model/view.py`), rebuilt per network version; PyPSA's solvers run on a copy of it.
- **The working state**: the operating point over the network's elements, as before: branch and unit status,
  dispatch, voltage setpoints, Pmax availability, load scaling by area, zone and bus, transfer injections, the cost
  model (with any cost table the session loaded, by unit name).
  The operating-point ops (`branch_status`, `gen_p`, `gen_v`, `gen_status`, `load_scale`, `transfer`,
  `renewables`, `cost_model`, `restore_branches`) change only it. When an op adds or removes elements, the state
  follows them by name: elements that stay keep their status and dispatch, new ones start from the network's values.

**The edit log is the record.** Replayed on the case, it gives the session exactly (`Session.edit_ops()`, which keeps
every op even past the 200-step undo history). The snapshot id is `digest({case, network fingerprint, edits})` and the
run hash keeps its formula: only the ops are hashed, never their effect, so the same log on the same case gives the
same id.

## Identity and references

An element's identity is its **PyPSA name**. The builder makes it deterministic from the case: buses by external
number (`"5001"`), branches `<from>-<to>-<ckt>` in external numbers (a repeat gets `/2`), units `<bus>-<machine id>`,
loads `L<bus>`, shunts `S<bus>`. An element an edit adds takes the name its `add_*` op gives it (`name=` is
required, unique per kind; a numeric bus name must equal its number; other names may not be all digits).

| kind | an integer | a string |
|---|---|---|
| `bus` | the external bus number | the name, else a number |
| `branch` | its row in the case's branch table (`gs_row`) | the name, else a row, else `from-to[-ckt]` in bus numbers (either direction) |
| `gen` | its row in the case's generator table (`gs_row`) | the name, else a row |
| `load` | the load at that bus number (when it has one) | the name (`L5001`), else a bus number |

Case rows never move: an edit that adds or removes elements leaves `branch=1834` and `gen=12` meaning what they always
meant, and an element an edit added has no case row and is reached by name.

### The rule: what a result names is what an edit takes

**A bare number has one meaning on the agent surface (CLI, MCP, specs, snapshots, selectors), in results and in
edits alike: a bus is its external number, a branch or unit is its case row.** And every result row that names a bus,
branch or unit also carries its **component name**:

| in a result | what it is | feed it back as |
|---|---|---|
| `branch`, `gen` (and `<x>_branch`, such as hosting's `gen_branch`) | the case row; `null` for an element an edit added (or none: a unit outage, an interface) | `branch=<n>`, `gen=<n>`, `--outage <n>`, `branch.p[<n>]` |
| `bus` | the external bus number | `bus=<n>`, `--at bus:<n>`, `bus.lmp[<n>]` |
| `key` beside the row's own element; `<x>_key` beside `<x>_branch` (`max_loading_key`, `gen_key`, `worst_key`) | the component name | any of the above, by name |
| `branches`, `ctg_branches`, `gens`, `ctg_gens` | lists of case rows | with `branch_keys`, `ctg_branch_keys`, `gen_keys`, `ctg_gen_keys` beside them |

So the loop an agent runs most, read a ranked row and act on it, reaches the element it read whatever was added or
removed before:

```
chatlmp dc --case ieee118 --edit "remove branch=3" --limit 1
  top_loaded: [{"branch": 6, "key": "8-9-1", "from": 8, "to": 9, …}]
chatlmp dc --case ieee118 --edit "remove branch=3" --edit "branch_status branch=6 on=false"      # the 8-9 line
chatlmp dc --case ieee118 --edit "remove branch=3" --edit "branch_status branch=8-9-1 on=false"  # the same line
```

The name is the safer of the two: it also reaches an element an edit added (whose case row is `null`), and it is what
`compare`, a sweep's recorded arrays and the UI match elements on. Metric selectors take any of them
(`branch.loading[1834]`, `branch.p[5001-5002-1]`, `gen.p[my-ccgt]`); a selector for an element a scenario removed is
`null` in that scenario, while one naming an element that is neither in the network nor added by the spec's edits is
`invalid_input` before anything is solved (a sweep, a tune, `sens fd`). Time-series `outages` take the same
references. `cases show <id> --elements branch|gen|bus` lists `key` beside each case row, and `--query` finds an
element by its name.

**Where positions live.** The kernels index elements by position in the session's view: elements an edit adds come
after the case's own, so adding never moves a case element, and **removing** one moves the positions after it up.
Positions never reach the agent surface: `base/identity.py` rewrites every frame to the rule above in `ops.evaluate`,
the one place every command, job, sweep scenario and compare state passes through, before it is cached. A new command
gets it for free when its tables name elements in a `branch`, `gen` or `<x>_branch` column (positions) or a `bus`
column (numbers), and its scalar payloads in the fields above; `tests/test_agent_contract.py`
(`test_identity_conformance`) runs every targeted command after removals and additions and checks every id and name
it reports, so a new command must be given inputs there.

**The API is the UI's protocol and stays positional both ways**: the payloads' integers are positions in the frames
the UI holds, the UI's edits are positions too (`refs.positional_op` turns each into the element's case row, or its
name, before the op is logged, so a hand-off replays the same elements), and every ranked row the API returns (N-1
outages, OPF and SCOPF binding rows, transfer limiters, hosting sites and limiters, `summary.max_loading_branch`) also
carries `key`. A view that keeps rows across a network edit (a Δ against the solve before an edit that added or
removed elements, the Build tool) matches them by `key`, never by position.

## The ops

| op | required | optional (defaults) | PyPSA |
|---|---|---|---|
| `add_bus` | `name`, `number`, `kv`, and `lon`+`lat` or `sub` | `sub=<bus>` co-locates (its station, place, area and zone); `area`, `zone` (else the nearest bus's); `vmin` 0.9, `vmax` 1.1 | `n.add("Bus", name, v_nom=kv, x=lon, y=lat, gs_number, gs_area, gs_zone, gs_sub)`, a PQ bus |
| `add_branch` | `name`, `from`, `to`, `x` (pu, not 0) | `r` 0, `b` 0, `rate` 0 (= unrated), `rate_b`, `rate_c`, `tap` 0 (= 1), `shift` 0, `kind` (`line` between equal kV, else `transformer`), `ckt` (the lowest free between the two buses), `on` true | `n.add("Line" or "Transformer", name, bus0, bus1, r, x, b, s_nom, tap_ratio, phase_shift, active)` |
| `add_gen` | `name`, `bus`, `pmax` | `pmin` 0, `p` (= pmin), `v` 1.0, `qmax` pmax/2, `qmin` −qmax, `fuel` unknown, `cost` (the studio fuel table), `c2` 0, `c0` 0, `storage` false, `on` true | `n.add("Generator", name, bus, p_nom, p_min_pu, p_max_pu, p_set, control="PV", marginal_cost, carrier, active, gs_qmin, gs_qmax, gs_vset, gs_c2, gs_c0)` |
| `add_load` | `name`, `bus`, `pd` | `qd` (the bus's own power factor, else 0.2 × pd) | `n.add("Load", name, bus, p_set, q_set)` |
| `remove` | one of `bus`, `branch`, `gen`, `load` | | `n.remove(class, name)`; a bus: everything connected to it first |
| `set` | one of `bus`, `branch`, `gen`, `load`, and attributes | | an assignment on the static frame |

`chatlmp edits` lists every op with its JSON Schema, an example and the PyPSA call, and the `set` attributes:

| kind | attribute (PyPSA name) | changes |
|---|---|---|
| bus | `kv` (`v_nom`), `lon` (`x`), `lat` (`y`), `area`, `zone`, `vmin` (`v_mag_pu_min`), `vmax` (`v_mag_pu_max`), `label` (display name) | the network |
| branch | `rate` (`s_nom`), `rate_b`, `rate_c`, `r`, `x`, `b` (pu on the system base), `r_ohm`, `x_ohm` (a line's ohms), `x_scale` (× the case's x), `tap` (`tap_ratio`), `shift` (`phase_shift`, degrees) | the network |
| branch | `on` (`active`) | the operating point |
| gen | `pmax` (`p_nom`) | both |
| gen | `pmin`, `qmax`, `qmin`, `cost` (`marginal_cost`), `c2`, `c0`, `fuel` (`carrier`) | the network |
| gen | `on` (`active`), `p` (`p_set`), `v` | the operating point |
| load | `pd` (`p_set`), `qd` (`q_set`) | the network |

The grammar is the edits' everywhere: `--edit "<op> key=value …"` (quotes group a value with spaces:
`name='Pecos West 345'`), the same objects as JSON (`--edit '{"op": "add_gen", …}'`), either form in a JSON list in
`--edits-file`, and in sweep and tune specs, where `$name` parameters work in any field (`add_gen … pmax: $size`).

## Units and conventions

- Impedances are per unit on the system base, as in MATPOWER, and converted as the builder converts them: a line's
  `r` and `x` in ohm at its from bus's kV, `b` in siemens; a transformer's per unit on its own `s_nom` (the system base
  when unrated), `model = "pi"`, the tap on the from side.
- Re-rating a transformer rescales its per-unit impedance so its ohms stay; changing a bus's `kv` keeps a line's ohms
  (its per-unit impedance follows) and a shunt's MVAr at nominal voltage.
- An unrated branch (`rate=0`) is `s_nom_extendable` at no cost: no limit in any OPF.
- `pmax` keeps the unit's Pmin in MW; `p` is clipped to the unit's limits, as `gen_p` is, and a new `pmax` or
  `pmin` brings the dispatch inside them (the label gives the old and new dispatch), so no solve runs a unit above its
  maximum.
- `set` of `on`, `p` or `v` alone (a branch's or unit's status, a unit's dispatch and setpoint) changes only the
  operating point, exactly as `branch_status`, `gen_status`, `gen_p` and `gen_v` do: the Network is neither copied nor
  changed, and the op is not among those workers replay.
- A unit added at a load (PQ) bus makes it a PV bus (MATPOWER's convention), and sets the bus's voltage setpoint when
  it is the bus's first unit.
- Load scaling applies on top of `pd`: `load_scale area=7 factor=1.1` scales loads added in area 7 too, and
  `set load=… pd=…` sets the load that scaling multiplies.
- Elements an edit adds carry `gs_tier = "user"` and `gs_source = "user-edit"` (and "user" in a case's own tier
  columns, where it has them), so a view of an element's sources says where it came from.

## Removal, islands and limits

- **Removing a bus** removes its branches, units, loads and shunts first; the label says what went ("Remove bus Mid
  138: 3 branches, 1 unit, 40 MW"). Undo puts every row back where it was.
- **Removing the reference bus is allowed**: each live island picks its reference again (the bus of its largest
  unit), and PyPSA's solves get one slack per live island.
- **An edit that cuts loaded buses off from generation is allowed and reported**: the edit carries
  `islanded: {buses, load_mw}` (in `edit check` and the API's `structure`). Islands stay
  live only with both generation and load; buses outside every live island are left out of every solve, and their
  load is unserved.
- **Validation runs before anything changes**, with the agent error contract: a taken name or bus number is
  `invalid_input` with a free one in `fix`; a branch to a missing bus, or any missing element, is `not_found`;
  `x = 0`, `pmax < pmin` or an attribute the element does not have is `invalid_input`; a tap on a line is
  `invalid_input` (remove it and add a transformer). Should PyPSA itself raise part way through an op, the steps the
  op had taken are undone before the error propagates, so a failed op never leaves a network half edited.
- **Not modelled:** storage is a unit with `pmin = −pmax` and no state of charge; an added unit has no ramp or
  commitment data; renaming an element (its identity) is a remove and an add; a line cannot become a transformer in
  place.

## Undo, redo and replay

Each network op records the steps that undo it, and undo applies them: an add is undone by removing its rows, the
columns it created and the dtypes it widened; a remove by putting the saved rows (static and dynamic) back at their
positions; a set by assigning the old values. The working state before and after each edit is kept (it is small), so
undo restores it exactly; redo applies the op again. When every network edit is undone the session shares the case's
Network again. The Network is never copied per edit: a session copies it once, at its first network edit.

Every network edit gives a new view, so the cached DC factorizations go with the old one, a rating or cost edit's
included (its topology is the same, but the cached solvers hold the old view's arrays). The next solve factors again,
a few milliseconds on Texas2k; reusing the factorization across rating and cost edits is a possible optimisation, not
a correctness matter.

`tests/test_flex_edits.py` holds this to bit-identical frames: every op undone on a hand-built network, a 200-op random
log on Texas2k whose undo stack equals fresh replays of its prefixes, and undo-then-redo.

## Workers

Pool workers (N-1, transfer, hosting, the time series) get the case id and the session's network ops since its last
reset (`case.meta["patch"] = {"edits": [...]}`) and replay them on their own copy of the case's Network
(`engine/parallel.py`), cached by the ops' hash. The worker builds the session's view (`edits.edited_view`, which also
puts the case's row-indexed metadata, such as a route polyline per branch, on the edited rows), so a worker's
case is the session's. An N-1 on an edited Texas2k session therefore includes the outage of
every added branch, solved on the pool.

## The agent surface

- **`chatlmp edit`** (and the MCP tool `edit`, with the same `command` words):
  `edit add <kind> key=value …` (`bus`, `line`, `transformer`, `branch`, `gen` or `unit`, `load`), `edit remove
  <kind>=<ref>`, `edit set <kind>=<ref> attr=value …` print the validated op, its shorthand and a ready `--edit`, and
  append it to `--edits-file` (a JSON list, created if missing; a patch is left alone). They never load a case. `edit list` reads a file back;
  `edit check` applies the edits to a target without solving and reports each edit's label, what it added, removed and
  islanded, the dead load, repeated and overridden edits, the network fingerprint and the snapshot id.
- **`--edits-file`** on every command that takes a target, `edit list` and `edit check` included: the file's edits
  come after the snapshot's and the `--edit`s. The file is a JSON list (what `edit add` writes) or a patch from
  `compare --patch-out` ([compare.md](compare.md)).
- **`cases export <target> --to raw|m|pypsa`** writes the edited network: RAW and MATPOWER through the view's arrays,
  `pypsa` as PyPSA netCDF (`pypsa_model/io.save`) with the operating point written into the frames
  (`Session.export_network`, `pypsa_model/export.py`: status, dispatch, setpoints, Pmax, scaled loads, transfer
  injections as loads `T<bus>`, the cost model), so a user-edited network is a PyPSA network any PyPSA user can open.
  `cases import` opens the file again as an upload, exactly as written while it is unchanged
  ([pypsa.md](pypsa.md#import-and-export)).

## API

`POST /api/sessions/{sid}/edit` takes any op ([api.md](api.md)). Its response, and undo's and redo's, carry
`network_version` and `structure: {added, removed, islanded}`. When `network_version` changes the client re-fetches
`GET …/network`, whose `buses`, `branches` and `gens` carry `key` (the PyPSA name) and `user` (added by an edit),
`loads` lists every load (`key`, `bus` index, `p`, `q`, `on`, `user`), and `removed` lists the case's elements an edit
removed, by kind; a grid case's payload also carries `typical`, what the Build tool proposes for an added line,
transformer or unit ([below](#the-build-tool)). Selections are positions in the current frames, re-resolved by `key`
after a re-fetch. A `reset`'s `structure` lists every element an edit had added as `removed` and every case element an edit had removed as `added`.

## The edit list

The studio's edit list ([Network view](guide/tools/network-view.md#the-edit-list)) reads the session's history, which
carries for each edit (`edit_list.py`, run around every applied op):

- `target`: the element the op acts on, `{kind, key, name, row}` (`name` is how it read when the op applied, which the
  label keeps should a later edit remove it; `row` is its position in the network payload now, -1 once it is gone;
  groups, scenario knobs and transfers have none);
- `values`: each attribute the op set as `[before, after, the case's value]`, in the project's units (a `load_scale` at
  a bus also gives the bus's MW);
- `plain`: a person's label, the element then each attribute from its value before to after, with the share of the
  case's value where one reads naturally ("Raymondville 345 – San Juan 345: rating 1,327 → 1,062 MVA (80%)").

`history.undo` lists every edit the undo history holds (200), in order, and `history.logged` counts the older ones
only the log keeps. Three endpoints serve the list and the inspectors' editors:

- `PUT /api/sessions/{sid}/edits` with `{"version": …, "edits": [...]}` makes those the undo history's edits
  (`Session.rewrite`; older edits only the log keeps stay ahead of them): the edits from the first one that differs
  are undone exactly and the rest applied as new edits, so the redo history goes, as after any edit. `version` is the
  history version the list was read at: if the session has moved on since (an edit, an undo or a redo, from this client
  or another), the answer is 409 and nothing changes. A list equal to the history changes nothing (the redo history
  stays and no socket is told). All or nothing: an op that fails puts the session back as it was and answers 400 or
  404, changing nothing: the redo history, the results (OPF, N-1, SCOPF), both versions and any running job stay as
  they were, so the list read before the refusal still rewrites. A rewrite that stands cancels the running jobs, as an
  edit does. The edits are in the CLI's terms, as the history logs them, so an integer `branch`
  or `gen` is a case row, while `POST …/edit` takes the network payload's positions. The response is an edit's, and
  its `structure` says what now exists that did not, what is gone, and the loaded buses the new list cuts off from
  generation (`islanded`, as an edit's).
- `GET /api/sessions/{sid}/elements?branch=&gen=&bus=` gives every editable attribute of those elements (positions in
  the payload) as `{now, base}`: a branch's status, ratings A to C, r, x, b, tap and shift; a unit's status, dispatch,
  setpoint, Pmax, Pmin and energy cost (`cost_editable` is false under a cost model that keeps its own table); a bus's
  MW and load factor, with each load's MW and MVAr.
- `POST /api/sessions/{sid}/reproduce` with `{"command": "dc"|"ac"|"opf"|"scopf", "options": …}` writes the CLI command
  and the MCP call that run the session's edits on its case: for `scopf`, `options` (a result's `scopf.options`) as
  flags where they differ from their defaults; `--engine` when the session moved that command's engine; and `notes`
  naming any other Lab setting the command will not carry. The MCP call names the command's own tool where a default
  `chatlmp mcp` lists it (`dc`, `ac`, `opf`) and the `run` tool otherwise (`{"name": "run", "arguments": {"command":
  "scopf", "input": {…}}}`). It changes nothing in the session. A cost table the session loaded rides in the MCP
  call as the edit's `costs`; the command names it as a file (`cost_model model=uploaded file=…`), written once per
  table beside the case's agent artefacts (`costs/<hash>.json`).

An edit's response (and an undo's, a redo's, a rewrite's) carries `patch` when the network changed but no element was
added or removed: the network payload's columns the step changed, for the elements it acted on (`branch`: `rate`, `r`,
`x`, `b`, `tap`; `gen`: `pmax`, `pmin`; `load`: `p`, `q`; `bus`: `pd`), with `from` and `to` network versions. A client
writes it into its copy of the payload when `from` is the version it holds (the studio's Outage list and Δ-flow scale
follow a derate this way) and re-fetches `GET …/network` otherwise; after a reset `patch` is null. Each step and its
reply are one hold of the session's lock, so with several steps in flight (two quick undos, an agent's calls beside the
studio's) each reply's `from` → `to` spans only its own step. The readers (`GET …/network`, `…/state`, and a
plug-in's routes that read the session) take the same lock, so a payload is one network version throughout.

## The Build tool

The studio's **Build** tool (key Z; [guide](guide/tools/build.md)) puts these ops on the map: a unit, a load or a bus at
a station (`add_gen`, `add_load`, `add_bus … sub=`), a substation on empty map (`add_bus … lon= lat= area= zone=`), a
line or transformer between two stations (`add_branch … kind= x= r= b= rate=`), and `remove` from the inspectors (a
branch, a unit, a load, or a bus with what goes with it listed). Each is one `POST …/edit` in the API's terms (a branch
or unit is its position in the payload, a bus its number, a load its name), with a name and bus number free in the
network on screen and every value the form shows sent as it shows it, so **Copy as CLI** replays the scenario:
`tests/test_edit_list.py` runs the copied command for a session of structural edits and gets the studio's λ and max
loading, and undoes every edit back to the case's exact state and elements.

- **Typical values.** A grid case's network payload carries `typical` (`model/typical.py`): `lines` per km by kV class
  (r, x in Ω/km, b in µS/km, rating, the conductor, a `source`), `transformers` by pair of classes (bank MVA, X on its
  own base, X/R), and `fuel`, the studio fuel table as data, so the unit form shows the cost it will send. The public
  rows are computed from ACSR conductor data on typical US spacings ([the table](guide/tools/build.md#typical-values)).
  A case offers its own as `case.meta["line_params"] = {"source", "lines": [{kv, r, x, b, rate, label}],
  "transformers": [{hv, lv, mva, x, xr, label}]}`: its rows replace the public ones class by class, and the form names
  its source. No public case sets one.
- **Following the rows.** When a reply's `structure` names an added or removed element, the client fetches the network
  payload before it takes the reply's result, so a new result is never drawn on the old rows; the selection follows its
  element by `key` (and goes with it), and the solve before the edit, the Δ view's baseline, has its flows moved to the
  new rows by `key`, an added branch's at 0 MW (`frontend/src/actions.ts`, `applyEdit`).
- **On the map** an element with `user` has a dashed casing on its branch and a ring on its station in the theme's
  `grid.user` colour (`frontend/src/themes/themes.ts`); what an edit added pulses for two seconds, and the lines switch
  to Δ since last edit. `structure.islanded` is said in the panel ("It islands 1 bus, 150 MW unserved"), with Connect
  from the islanded station.
- **Files:** `frontend/src/tools/build.tsx` (the panel and its forms), `tools/build-api.ts` (state, defaults, each edit
  and its before and after), `ui/edit-forms.tsx` (the inspectors' Remove, Remove bus… and Add here, registered through
  `ui/inspector-registry.ts`), the edit list's `EditItems` and `EditActions` (`ui/edit-list.tsx`), and
  `styles/build.css`. The e2e smoke test's `build` segment (`tests/e2e/smoke.py --build`) checks each interaction in a
  dark and a light theme.

## Design notes

- **Why a Network plus a working state.** The Network is what a case file holds (elements and their attributes); the
  working state is the operating point a study varies thousands of times (status, dispatch, scaling). Keeping the
  operating point as arrays leaves every kernel, tool and study as it was, and its status and dispatch ops cheap; the
  Network carries structure and attributes, where PyPSA's component API is the mechanism.
- **Why inverse steps, not copies.** A copy of a Network per edit costs megabytes on a large case; the recorded
  inverse of an op costs the rows it touched. Exactness is tested, not assumed.
- **Why case rows for integers.** Every existing snapshot, sweep spec and agent habit uses them, and they never move
  under an edit; names cover what an edit adds. Results follow edits (schema 2), not the kernels' positions, because
  an agent feeds what it reads back into the next edit (before, `branch: 5` read after removing
  row 3 opened a different line when fed back).
- Implementation: `pypsa_model/edits.py` (ops → component calls and their undo steps), `pypsa_model/refs.py`
  (references → names, UI positions → references, view positions → case rows and names), `base/identity.py`
  (results → case rows and names), `pypsa_model/vocab.py` (the `set` attributes, import-free),
  `agent/target.py` (the op models), `agent/commands/edit.py` (`edit`), `session.py` (the log, undo, redo and the
  state's remap), `engine/parallel.py` (replay on workers), `api/` (positions, payload).
