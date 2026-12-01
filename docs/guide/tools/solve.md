# Solve (S)

*Part of the [Chat LMP documentation](../../index.md).*

> **Engine:** Chat LMP's own kernels solve this by default, on the case's PyPSA Network; `--engine pypsa` (or the Lab panel's engine rows) runs PyPSA's solvers instead, for comparison ([pypsa.md](../../pypsa.md#the-end-state)).

**What it answers:** where does the power flow in this case as it stands, how loaded is each line and
transformer, and what are the bus voltages? Solve runs a DC power flow (linear, lossless, angles only) or a full AC
Newton-Raphson with generator reactive limits, draws the result on the map and sets the scenario that every other
tool works on: wind availability, load by area and the generator cost model.

![Solve on Texas2k after an AC solve: converged in 8 iterations with the mismatch chart, 1,044 MW of losses, 65 Q-limited units, and the voltage contour on the map (Thermal dark)](../../screenshots/thermal-dark-solve.webp)<br><sub>[© OpenStreetMap contributors, ODbL](https://www.openstreetmap.org/copyright)</sub>

## Steps

1. Press **S** to open the Solve panel. A case opens already solved in AC (in DC, with a notice, when its first AC
   solve diverges).
2. Under **Power flow**, pick the **Solution method**: **DC** or **AC Newton**, then press **Solve** (or Enter).
   From anywhere in the Network view, **D** solves DC and **A** solves AC.
3. Read the status line: **Solved** (DC) or **Converged** (AC, with the iteration count), and the solve time.
   An AC solve also draws the Newton-Raphson mismatch per iteration as bars on a log scale (1e0 MW, 1e-4 MW gridlines).
4. Under **Display**, choose what the lines show: **Loading**, **kV class** or **Δ flow** (the change since the
   previous solve). Choose a **Contour**: **Voltage** (AC only), **Angle**, or
   **LMP** (after the [OPF](opf.md) tool has run). **Flow animation** is **On** or **Paused** (F toggles it).
5. Under **Scenario**, drag **Wind availability** (as a % of nameplate), the **Load by area** sliders (× 0.50 to
   × 1.50; units re-dispatch by headroom), or switch **Generator costs** (**Fuel-based** or **Case file**). Each
   change is an [edit](../glossary.md#edit): the network re-solves and ⌘Z undoes it. **Reset case** drops every
   edit.

On an uploaded model an **Imported model** card lists its files, placement, contingencies and monitored set
([Network view](network-view.md#the-imported-model-card)); a plug-in's case can add a card of its own.

## Reading the result

The top bar repeats the headline numbers for the open case: **Load**, **Generation**, **Losses** (MW), **Max
loading** (% of rating; click it to fly to that branch), **Violations** (branch overloads plus buses outside their
voltage limits), and the method with its time. After an OPF the bar switches to the OPF's numbers (Binding, λ).

| Panel stat | Meaning |
|---|---|
| Losses (AC) | generation minus load, MW (DC is lossless) |
| Q-limited units (AC) | generators switched from PV to PQ at a reactive limit |
| Islands, Dead buses | electrical islands, and buses with no path to generation (amber when non-zero) |
| Factorization (DC), Newton time (AC) | where the solve time went |

Line colours follow the branch loading ramp: 0, 40, 70, 90, 100 and 120% of rate A, cool to hot. The bus voltage
ramp runs from 0.94 to 1.06 pu, with 1.00 at the theme's neutral bus colour. The **Δ flow** ramp runs from −25% to
+25% of rating. Particle speed is proportional to MW; dashed lines are open.

## Caveats

- **AC can fail.** A stressed case (for example Texas2k with wind at 95% or more of nameplate) genuinely diverges with
  reactive limits on. The panel then says **AC did not converge**, keeps the last solution on the map, and suggests
  lowering the stress or solving DC.
- **Results do not depend on the starting point**: reactive limits use PV→PQ switching with back-off.
- **DC ignores voltage and reactive flow.** The lab measured DC loadings up to 37% of a rating off AC on Texas2k
  ([approximations](../../approximations.md)).
- Islands stay live only when they have both generation and load. A dead island's branches carry nothing and its
  buses read 0, in AC as in DC, and a unit that is off (tripped, or in a dead island) gives no MW or MVAr.

## From an agent

`chatlmp dc` and `chatlmp ac` take the same target (case, snapshot, edits) and return the same numbers:

```
$ uv run chatlmp ac --case texas2k --limit 3 --format table
summary.load_mw               49,775.5
summary.gen_mw                50,819.6
summary.losses_mw             1,044
summary.max_loading           83.2
summary.iterations            8
summary.method                newton
…
voltage.min
bus  key  name                        kv   vm      va
---  ---  --------------------------  ---  ------  ------
 34   34  Little Elm 115              115  0.9701  -17.62
969  969  Schertz 115                 115  0.9715  -23.37
…
diagnostics.q_limited         65
```

A scenario slider is an edit: `--edit "renewables fraction=0.8"` or `--edit "load_scale area=7 factor=1.1"`
(`chatlmp edits` lists them all). References: [`chatlmp dc`](../../reference/cli.md#chatlmp-dc),
[`chatlmp ac`](../../reference/cli.md#chatlmp-ac); MCP tools [`dc`](../../reference/mcp.md#dc) and
[`ac`](../../reference/mcp.md#ac).

## See also

- [Power flow](../concepts/power-flow.md): DC against AC, reactive limits, islands
- [Edits and snapshots](../concepts/edits-and-snapshots.md): what a slider change records and how undo works
- [Outage](outage.md): open a line and watch the flow move
- [OPF](opf.md): prices on top of the same network
- [Network view](network-view.md): the inspector, themes and the Imported model card
