# Contingency (C)

*Part of the [Chat LMP documentation](../../index.md).*

> **Engine:** Chat LMP's own kernels solve this, on the case's PyPSA Network ([pypsa.md](../../pypsa.md#the-end-state)).

**What it answers:** which single outages (N-1) overload a line or transformer, push a voltage outside its limits,
or leave the power flow with no solution? Contingency outages every in-service branch in turn and ranks them by the
violations they cause and the load they cut off. It is full AC by default: a DC screen ranks the outages at once, then AC results stream in,
worst DC outages first, while the rest of the studio stays usable ([how](../concepts/contingencies.md)). On a model
that brought its own contingency list (`.con`), it runs that list instead.

![Full AC N-1 on Texas2k: 3,043 outages, AC on all of them in 3.9 s; 149 with violations, 12 AC unsolvable, 32 with voltage violations, and the Waco 2 345/115 kV outage selected as a likely voltage collapse (Live Wire dark)](../../screenshots/livewire-dark-contingency.webp)<br><sub>[© OpenStreetMap contributors, ODbL](https://www.openstreetmap.org/copyright)</sub>

## Steps

1. Press **C**. The panel shows the outage count and an estimate, e.g. "3,043 outages · about 5.2 s on 10 workers
   (14.7 ms per outage solve)".
2. Pick the **Method**: **Full AC** (the default, exact), **Top 25** (a labelled fast screen) or **DC only** (the
   LODF screen alone, well under a second).
3. On an uploaded model with a `.con` file, choose **N-1 · every branch** or **Imported list**; with a `.mon` file,
   tick **Monitored set** to count violations on the monitored elements only.
4. Press **Run N-1** (**Run the list** for an imported list). The DC screen lands first, then a progress bar
   ("AC *solved* / *outages* · *time* left") while AC results stream into **Ranked outages (updating)**. **Cancel** keeps
   what is solved.
5. Click an outage. The map frames it and its overloads, and for a single-branch outage draws every branch's
   post-outage loading; the top bar shows "post-contingency view". The row expands to list the overloaded
   branches (% of rating), any interfaces, and the buses outside voltage limits (pu). **Clear** returns to the base
   case.

## Reading the result

| Stat | Meaning |
|---|---|
| Outages screened | every outage in the set (contingencies, for an imported list) |
| With violations | outages that leave at least one overload or voltage violation |
| With new violations | shown instead when the base case has violations of its own: outages that *cause* one the base case does not have |
| AC unsolvable | outages after which Newton-Raphson does not converge: likely voltage collapse |
| Voltage violations | outages with a bus outside its voltage limits |
| DC screen, AC × N | the time each stage took |

Each ranked row gives the outage, its kV, whether it islands buses and, if so, the load and generation it cuts off
("cuts off 281.1 MW of load · 12.0 MW of generation"), **AC**, **DC** or **DC, AC pending**, the counts of overloads
(**DC overloads** for an AC unsolvable outage: the DC screen's), interfaces and voltage violations, and its worst loading in % of
rating (amber above 100%; ✕ for an AC unsolvable outage, which ranks first). The load an outage cuts off counts in its
severity, 1 MW as 1 point of overload, so an islanding outage ranks above one that only loads a line slightly more;
ties go to the load cut off, then the generation. **base only** marks an outage whose violations all exist in the base
case.

## Caveats

- An outage that islands buses is screened as opening it leaves the network: a part with both generation and load
  stays live with its own reference, and a part without both goes dead with its load and units. The row's islanded
  count is the buses that go dead; "splits the network" means none do.
- **Top 25 is a labelled fast screen, not N-1.** It AC-checks only the 25 worst DC outages. The lab measured it
  missing 83% of the outages that violate limits in AC on Texas2k, including voltage collapses DC cannot see. On the
  run below it finds 2 unsolvable outages and 1 voltage violation where full AC finds 12 and 32.
- **DC only** is blind to voltage and reactive limits.
- **An edit cancels a running N-1 job** (its snapshot no longer matches the network) and clears the result.
- **A cancelled run keeps its AC results.** The worst DC outages were solved first; the rest keep their DC result
  and are marked **DC**.
- Post-outage flows on the map use DC sensitivities on the current flows, and are drawn for single-branch outages
  only (a list contingency that opens several branches or trips units is highlighted instead).

## From an agent

```
$ uv run chatlmp n1 --case texas2k --limit 15 \
    | jq -c '{screened, ac_confirmed, with_violations, with_new_violations, diverged, voltage_violations, timings}'
{"screened":3043,"ac_confirmed":3043,"with_violations":149,"with_new_violations":149,"diverged":12,"voltage_violations":32,"timings":{"dc_ms":114.2,"ac_ms":5930.9,"total_ms":6045.1}}
$ uv run chatlmp n1 --case texas2k --limit 15 \
    | jq -c '.worst[12:15][] | {rank, label, ac_max: .ac.max_loading, overloads: (.ac.overloads|length), voltage: (.ac.voltage|length)}'
{"rank":13,"label":"Mckinney 3 345 – Blue Ridge 345 #1","ac_max":303.1,"overloads":8,"voltage":0}
{"rank":14,"label":"Anna 115 – Blue Ridge 115 #1","ac_max":115.0,"overloads":1,"voltage":6}
{"rank":15,"label":"Loving 345 – Olney 2 345 #1","ac_max":257.9,"overloads":5,"voltage":8}
$ uv run chatlmp n1 --case texas2k --ac-top-k 25 --limit 3 | jq -c '{mode, ac_confirmed, with_violations, diverged, voltage_violations}'
{"mode":"top","ac_confirmed":25,"with_violations":91,"diverged":2,"voltage_violations":1}
```

Ranks 1 to 12 are the AC-unsolvable outages. `n1` runs as a job (`n1-…`; `--detach`, then `chatlmp jobs status`
and `jobs results`); `--ac-top-k 0` is DC only and `--source imported` runs a model's `.con` list. References:
[`chatlmp n1`](../../reference/cli.md#chatlmp-n1); MCP tool [`n1`](../../reference/mcp.md#n1).

## See also

- [Contingencies](../concepts/contingencies.md): N-1, LODF, and why a violation is scored by what it causes
- [Outage](outage.md): one outage by hand
- [Lab](lab.md): the measured cost of the Top 25 shortcut ([approximations](../../approximations.md))
- [OPF](opf.md): a dispatch kept secure against the same outages
- [N-1 in the glossary](../glossary.md#n-1)
