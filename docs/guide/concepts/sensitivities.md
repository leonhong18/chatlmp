# Sensitivities

*Part of the [Chat LMP documentation](../../index.md).*

> **Engine:** Chat LMP's own kernels solve this, on the case's PyPSA Network ([pypsa.md](../../pypsa.md#the-end-state)).

A sensitivity says how much one quantity moves per unit of another. **Shift factors are always solved from the
network in front of you**: every PTDF, LODF and OTDF comes from the target's own topology, so opening a line or
changing an impedance changes the next answer. Nothing is learned from prices.

| Factor | Meaning | Command |
|---|---|---|
| [PTDF](../glossary.md#ptdf) | flow on a branch per MW moved from a source to a sink (bus, area, zone) | `ptdf` |
| [LODF](../glossary.md#lodf) | share of an outaged branch's flow that lands on another branch | `lodf --outage …` |
| [OTDF](../glossary.md#otdf) | the PTDF after an outage | `otdf --outage …` |

Repeat `--outage` for a multi-element outage (a double circuit); it is exact, not a sum of single outages.

```
$ uv run chatlmp ptdf --case texas2k --source area:5 --sink area:7 --limit 5 --format table
limit.mw                  2,461
limit.label               Houston 2 345 – Houston 12 345 #1
…
branch  kv   ptdf     base_flow  rating  label
  2645  345   0.2782      624.7   2,245  Carlsbad G0 – Carlsbad 345 #1
  2802  345   0.2033      399.3   1,327  Donie 345 – Madisonville 345 #1
…
$ uv run chatlmp lodf --case texas2k --outage 2944 --outage 2945 --limit 3 --format table
…
branch  lodf_2944  lodf_2945  base_flow  post_flow  post_loading  label
  2947    -0.7782    -0.7782     -215.9      310.1          45.5  Houston 2 345 – Houston 12 345 #1
  2979      0.746      0.746     -173.6     -677.8          73.7  Houston 43 345 – Houston 45 345 #1
```

(Columns trimmed.) Moving West → Coast, 27.8% of each MW flows through Carlsbad's generator step-up. **`limit` is
the first-limit transfer**: at 2,461 MW Houston 2 – Houston 12 reaches its rating (base case only). With both
Houston 12 – Houston 45 circuits out, 78% of their flow reverses branch 2947 and 75% lands on Houston 43 – Houston 45.

## Prices: `sens dlmp` and `sens fd`

`sens dlmp` splits an LMP into λ and one congestion term (−μ × PTDF) per binding constraint, from the OPF:

```
$ uv run chatlmp sens dlmp --case texas2k --at bus:1891 --limit 3 --format table
lmp.value                  25.78
lmp.lambda                 26.38
…
branch  mu      ptdf     contribution  flow    limit  label
  2947  -1.413  -0.4278       -0.6044  -681.2  681.2  Houston 2 345 – Houston 12 345 #1
```

OPF prices are flat in load until the set of binding constraints and marginal units changes, so the derivative is
0 here. `sens fd` finds where it changes: it differentiates any metric with respect to any edit by real solves,
with an error estimate and a **kink** flag when the left and right slopes differ.

```
$ uv run chatlmp sens fd --case texas2k --command opf --param 'load_scale area=7 factor=$x' \
    --at 1 --step 0.05 --metrics opf.lambda --format table
metrics.opf.lambda.value           26.38
metrics.opf.lambda.left            2.139
metrics.opf.lambda.right           0
metrics.opf.lambda.kink            True
…
```

Read `left` and `right` when `kink` is true: just below today's Coast load, λ moves $2.14 per unit of load factor;
just above, it does not move. On a DC flow `sens fd` recovers the PTDF (0.2782 for branch 2645 above).

**With contingencies**, use FCITC (`atc`, Transfer tool) for a source-sink transfer and `hosting` (Hosting tool)
for every bus at once: both stay within every limit after every N-1 outage ([hosting.md](../../hosting.md)).

## See also

- [The Transfer tool](../tools/transfer.md), [the Hosting tool](../tools/hosting.md) and [hosting.md](../../hosting.md)
- [OPF and SCOPF](opf-and-scopf.md): where μ and λ come from
- CLI: [`ptdf`](../../reference/cli.md#chatlmp-ptdf), [`lodf`](../../reference/cli.md#chatlmp-lodf), [`otdf`](../../reference/cli.md#chatlmp-otdf),
  [`sens dlmp`](../../reference/cli.md#chatlmp-sens-dlmp), [`sens fd`](../../reference/cli.md#chatlmp-sens-fd)
