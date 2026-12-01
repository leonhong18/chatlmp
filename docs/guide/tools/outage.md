# Outage (O)

*Part of the [Chat LMP documentation](../../index.md).*

> **Engine:** Chat LMP's own kernels solve this by default, on the case's PyPSA Network; `--engine pypsa` (or the Lab panel's engine rows) runs PyPSA's solvers instead, for comparison ([pypsa.md](../../pypsa.md#the-end-state)).

**What it answers:** if this line or transformer opens, where does its flow go, and does anything overload? Click a
branch and the network re-solves in milliseconds with that branch out; the flows animate to the new state and the
lines can show the change since the last edit. It is the hand-switching counterpart of the
[Contingency](contingency.md) tool, which does the same for every branch at once.

![Opening Adrian 1 345 – Crosbyton 345 on Texas2k: the panel lists the open branch, the lines show Δ since last edit, and the inspector lists the LODF of the branches that pick up its flow (Thermal dark)](../../screenshots/thermal-dark-outage.webp)<br><sub>[© OpenStreetMap contributors, ODbL](https://www.openstreetmap.org/copyright)</sub>

An animation of the same action, with ⌘Z restoring the line: [demo-outage.webp](../../screenshots/demo-outage.webp).

## Steps

1. Press **O** to open the Outage panel.
2. Click any line on the map. It opens (or closes, if it was open) and the network re-solves with the method last
   chosen in [Solve](solve.md), which the panel's hint names: AC when the case opens, DC once you press **D** (the
   fastest way to click through outages). The status line names the edit
   ("Open Adrian 1 345 – Crosbyton 345 #1") with the round trip and solve times.
3. Under **Lines show**, pick **Loading** (% of rating) or **Δ since last edit** (where the flow went).
4. **Open branches** lists every branch you have opened, with its kV, kind and rating. Click a row to fly to it,
   **Close** to put it back, or **Restore all** to close them all.
5. ⌘Z undoes the last edit and ⇧⌘Z redoes it; each restores the exact earlier state.

The branch inspector (it opens with the click) shows the branch's flow and an **If this branch trips** list: the
branches that pick up its flow, with their LODF and the time the sensitivities took. It also edits the branch: a
derate instead of an outage is one click on **80%** (or 100, 90, 50% of the case's rating, or a typed MVA), and its
impedance and tap sit under a disclosure ([Network view](network-view.md#the-inspector)). A station's inspector
derates or trips its units and sets its loads the same way.

Every switch and derate lands in the **edit list** (the top bar's Edits button): each change in order with
a plain label, removable one by one, with **Copy as CLI** for the command that runs the whole scenario
([Network view](network-view.md#the-edit-list)).

## Reading the result

- **Δ since last edit** colours each branch by the change in its loading, from −25% (cool) through 0 to +25% of
  its rating (hot). Particles show the new flow direction; their speed is proportional to MW.
- The top bar's **Max loading** and **Violations** update with each click, so an overload shows there at once.
- An LODF is the share of the outaged branch's pre-outage flow that moves onto a branch: post-outage flow = base
  flow + LODF × outaged flow. A magnitude of 100% means the whole flow shifts, either onto a parallel path or off
  a branch in series with the outaged one; the sign follows each branch's from→to direction.

## Caveats

- Opening a branch that islands buses leaves the island live only if it has both generation and load; otherwise
  its buses go dead (the Solve panel counts **Islands** and **Dead buses**).
- A DC re-solve ignores voltages. Switch to AC with **A** to check them after the outage.
- Every open branch is an edit: other tools (OPF, Transfer, Hosting, N-1) run on the network with it open, and an
  edit cancels any N-1, SCOPF, transfer capability or hosting job that is running.

## From an agent

The edit `branch_status` opens a branch for any command; `lodf` gives the distribution factors and the exact DC
post-outage flows without changing the target. Branches are named by row index or `from-to-ckt` in bus numbers.
The studio's other one-click changes are edits too, always with absolute values; on Texas2k, where branch 1834 is
Mathis 115 – Sandia 115 (97.6 MVA) and unit 12 a 497.9 MW gas unit at Freeport (`chatlmp edits` lists these recipes):

```
chatlmp dc --case texas2k --edit "branch_status branch=1834 on=false"     # take a line out
chatlmp dc --case texas2k --edit "set branch=1834 rate=78.1"              # derate it to 80% (rate A, MVA)
chatlmp dc --case texas2k --edit "set gen=12 pmax=398.3"                  # derate a unit to 80% (Pmax, MW)
chatlmp dc --case texas2k --edit "gen_status gen=12 on=false"             # take a unit off
```

Edits combine in order (`--edit` once per edit), and the edit list's **Copy as CLI** writes exactly that command
for whatever you changed in the studio.

```
$ uv run chatlmp dc --case texas2k --edit "branch_status branch=1998-1985-1 on=false" --limit 3 --format table
summary.max_loading           84.5
summary.max_loading_branch    2217
summary.violations.overloads  0
…
branch  from  to    ckt  kv   p       loading  rating  label
------  ----  ----  ---  ---  ------  -------  ------  ---------------------------------------
  2217  1294  1296    1  115  -126.2     84.5   149.4  Quitaque 115 – Silverton 115 #1
…
$ uv run chatlmp lodf --case texas2k --outage 1998-1985-1 --limit 5 --format table
outage.branch   3041
outage.label    Adrian 1 345 – Crosbyton 345 #1
outage.flow     85.5
radial          False

branch  from  to    ckt  lodf  base_flow  post_flow  post_loading  label
------  ----  ----  ---  ----  ---------  ---------  ------------  -------------------------------
  2175  1268  1495    1     1        -86       -0.5           0.3  Adrian 115 – Adrian 3 115 #1
  2176  1268  1998    1    -1       85.5          0             0  Adrian 115 – Adrian 1 345 #1
  2217  1294  1296    1    -1      -40.7     -126.2          84.5  Quitaque 115 – Silverton 115 #1
…
```

Several `--outage` flags give a multi-element outage. References:
[`chatlmp lodf`](../../reference/cli.md#chatlmp-lodf), [`chatlmp dc`](../../reference/cli.md#chatlmp-dc);
MCP tools [`lodf`](../../reference/mcp.md#lodf) and [`dc`](../../reference/mcp.md#dc).

## See also

- [Contingencies](../concepts/contingencies.md): LODF, N-1 and what "a violation it causes" means
- [Edits and snapshots](../concepts/edits-and-snapshots.md): undo, redo and handing a state to an agent
- [Contingency](contingency.md): every outage, ranked, in full AC
- [Sensitivities](../concepts/sensitivities.md): PTDF, LODF and OTDF from one factorization
- [LODF in the glossary](../glossary.md#lodf)
