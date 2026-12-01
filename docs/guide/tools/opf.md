# OPF (P)

*Part of the [Chat LMP documentation](../../index.md).*

> **Engine:** Chat LMP's own kernels solve this by default, on the case's PyPSA Network; `--engine pypsa` (or the Lab panel's engine rows) runs PyPSA's solvers instead, for comparison ([pypsa.md](../../pypsa.md#the-end-state)).

**What it answers:** what is the least-cost dispatch within every branch limit, what does energy cost at each bus,
and which constraints set those prices? The OPF tool solves a lossless DC optimal power flow for λ, every bus
[LMP](../glossary.md#lmp) and the binding constraints with their shadow prices, and draws the LMPs as a contour. Its
second mode, **Security-constrained**, keeps the same dispatch within every limit after every N-1 (or imported)
contingency ([SCOPF](../glossary.md#scopf)), with ERCOT's five AS products co-optimised if you ask.

![The base-case OPF on Texas2k with Wind availability moved from the 40% it opens at to 80%: λ $25.99/MWh, LMPs $2.43 to $28.78, six binding constraints led by Adrian 115 – Adrian 3 115 at $27.56/MWh, and the LMP contour (Transit light)](../../screenshots/transit-light-opf.webp)<br><sub>[© OpenStreetMap contributors, ODbL](https://www.openstreetmap.org/copyright)</sub>

The picture is Texas2k with **Wind availability** moved to 80% (step 2 below; the CLI's `--edit "renewables
fraction=0.8"`). At the 40% Texas2k opens at, λ is $26.38/MWh with one binding constraint, as in
[From an agent](#from-an-agent).

## Steps

1. Press **P**. The base-case OPF runs on open: the lines switch to the price view and the
   **LMP** contour appears.
2. Set the scenario if you need to: **Wind availability** (on cases with wind), **Costs** (**Fuel-based** or **Case
   file**), or **Load costs…** to read generator costs from a CSV (`bus,id,c2,c1,c0` or `bus,id,cost`), a MATPOWER
   `.m` or a PowerWorld `.aux`. Each is an edit; press **Run OPF** after it.
3. For the security-constrained dispatch, switch **Mode** to **Security-constrained** (it runs at once), then set:
   - **Monitored**: **All** rated branches, or a voltage class and up (**≥ 345 kV**);
   - **Contingencies**: **N-1**, **Imported list** (an uploaded `.con`), or **None**;
   - **Reserves**: **Off**, **Fixed** (the 2026 AS Plan median, scaled to the case load) or **Demand curves**
     (ERCOT's AS demand curves, NP 4.4.12);
   - **λ reference**: **Slack bus**, or **Load** (load-weighted, as ERCOT uses; LMPs do not change);
   - **Violation price**: **Att. P** (DAM penalties by kV, $300k to $1.05M/MWh) or **$5,000**.
4. Press **Run SCOPF**. Iterations stream in ("Iteration N · rows · violated", with **Cancel**); Texas2k takes
   under a second.
5. Click a binding pair. The map marks the monitored element in the overload colour and the contingency in the
   highlight colour, and draws the post-contingency flows at the SCOPF dispatch. Click it again for the dispatch's
   own flows.

![Security-constrained mode at 345 kV with AS demand curves, still at 80% wind: the reserve table (MCPC, cleared and plan MW) and the Throckmorton – Knox City 345 kV pair drawn after its contingency (Transit light)](../../screenshots/transit-light-scopf-pair.webp)<br><sub>[© OpenStreetMap contributors, ODbL](https://www.openstreetmap.org/copyright)</sub>

## Reading the result

| Stat | Meaning |
|---|---|
| System λ ($/MWh) | the energy price at the reference (λ (load reference) in that mode) |
| Load-weighted LMP | the average price load pays |
| LMP range | lowest and highest bus LMP |
| Production cost ($/h) | the dispatch's offer cost |
| Congestion rent ($/h, base case) | what congestion collects across the binding limits |
| Binding / Binding pairs | constraints (or element, contingency pairs) with a shadow price |
| Iterations (SCOPF) | constraint-generation rounds; ✓ when certified |

LMP = λ − Σ shift factor × shadow price: each binding row's shadow price ($/MWh) is the cost saved per MW of extra
limit. Rows list the element, "after" its contingency (or "base case"), kV and |flow| / limit in MW; an
unenforceable pair carries an "over N MW" chip. In the price view, binding branches use the theme's highlight
colour and the rest are coloured by loading; the LMP ramp runs from the lowest to the highest LMP.

## Caveats

- **DC and lossless**, like ERCOT's LMPs: no loss component, no voltages. AC OPF is not in this release.
- **Unit cost curves are piecewise linear**: 4 segments per unit (`--segments` changes it).
- **Unenforceable pairs set penalty prices.** On Texas2k at rate A, about 60 pairs (mostly 345/115 kV transformer
  outages feeding 115 kV pockets) bind whatever the dispatch. A banner counts them, and with Att. P their buses price
  in the hundreds of thousands of $/MWh. Monitoring **≥ 345 kV** or a **$5,000** violation price gives a clean study
  of the bulk system.
- **Not certified** means the run stopped (by Cancel or the iteration limit) with rows outside the LP still violated:
  the banner gives the worst violation in MW.
- Where identical rows split a shadow price (series elements, equivalent outages), the LMP at a bus with no load or
  generation between them is not unique. Compare prices at buses with load or generation.
- An edit cancels a running SCOPF.

## From an agent

```
$ uv run chatlmp opf --case texas2k --limit 3 --format table
command                    opf
schema_version             2
status                     Optimal
lambda                     26.38
summary.cost_per_h         1,082,488.0
summary.lambda             26.38
summary.lmp_min            25.78
summary.lmp_max            26.86
summary.lmp_load_weighted  26.34
summary.binding            1
summary.relaxed_limits     0
summary.relaxed_mw         0
summary.congestion_rent    962
…
binding
branch  key          mu     dir  flow    limit  violation  kv   label
------  -----------  -----  ---  ------  -----  ---------  ---  ---------------------------------
  2947  1968-1891-1  1.413   -1  -681.2  681.2          0  345  Houston 2 345 – Houston 12 345 #1
$ uv run chatlmp opf --case ieee118 --edit "branch_rating branch=10 mva=1" --limit 2 --format table
command                    opf
schema_version             2
status                     Optimal (1 limit relaxed at penalty)
lambda                     35.82
…
summary.relaxed_limits     1
summary.relaxed_mw         1.1
…
binding
branch  key     mu     dir  flow  limit  violation  kv   label
------  ------  -----  ---  ----  -----  ---------  ---  ------------------------------
    10  5-11-1  5,000    1   2.1      1       1.09  138  Olive     V2 – SouthBnd  V2 #1
$ uv run chatlmp scopf --case texas2k --monitor-min-kv 345 --reserves asdc --reference load --limit 3 \
    | jq -c '{certified, lambda, binding: .summary.binding_pairs, unenforced: .summary.unenforced_pairs, mcpc: .reserves.mcpc},
             (.pairs[] | {element, contingency, shadow_price, flow, limit})'
{"certified":true,"lambda":26.29,"binding":4,"unenforced":0,"mcpc":{"REGUP":4.4922,"REGDN":2.2069,"RRS":3.5535,"ECRS":2.5113,"NSPIN":1.5197}}
{"element":"Houston 43 345 – Richmond 2 345 #1","contingency":"Houston 43 345 – Houston 46 345 #1","shadow_price":18.1001,"flow":-794.1,"limit":794.1}
{"element":"Houston 12 345 – Houston 45 345 #1","contingency":"Houston 12 345 – Houston 45 345 #2","shadow_price":2.4548,"flow":-681.2,"limit":681.2}
{"element":"Houston 2 345 – Houston 12 345 #1","contingency":"Houston 43 345 – Stafford 345 #1","shadow_price":0.6207,"flow":-681.2,"limit":681.2}
$ uv run chatlmp scopf --case texas2k \
    | jq -c '{status, certified, lambda, unenforced: .summary.unenforced_pairs, binding: .summary.binding_pairs,
             lmp_lw: .summary.lmp_load_weighted, iterations: .summary.counts.iterations, ms: .summary.timings.total_ms}'
{"status":"Optimal (57 limits relaxed at penalty)","certified":true,"lambda":23864.808,"unenforced":57,"binding":86,"lmp_lw":131564.3934,"iterations":5,"ms":314.9}
```

The second run (IEEE 118 with one branch rated 1 MVA) balances only by relaxing that limit at its penalty, and its
`status` says so: its prices carry the penalty. The table form prints `status` alone; the JSON form also has
`solver_status` (HiGHS's own "Optimal"), the field a program tests. The last run monitors every rated branch with Att. P
penalties: 57 unenforceable pairs lift λ to $23,865/MWh, and its status counts them. `scopf`
runs as a job (`sc-…`); `chatlmp schema scopf` lists every option. References:
[`chatlmp opf`](../../reference/cli.md#chatlmp-opf), [`chatlmp scopf`](../../reference/cli.md#chatlmp-scopf);
MCP tools [`opf`](../../reference/mcp.md#opf) and [`scopf`](../../reference/mcp.md#scopf).

## See also

- [OPF and SCOPF](../concepts/opf-and-scopf.md): prices, shadow prices and constraint generation
- [scopf.md](../../scopf.md): the model, reserves, penalties and validation against brute force
- [Time series](timeseries.md): one SCOPF per hour of a day
- [Contingency](contingency.md): the same N-1 set, as a ranking
- [Shadow price in the glossary](../glossary.md#shadow-price)
