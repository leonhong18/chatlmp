# OPF and SCOPF

*Part of the [Chat LMP documentation](../../index.md).*

> **Engine:** Chat LMP's own kernels solve this by default, on the case's PyPSA Network; `--engine pypsa` (or the Lab panel's engine rows) runs PyPSA's solvers instead, for comparison ([pypsa.md](../../pypsa.md#the-end-state)).

The OPF finds the least-cost dispatch that keeps every branch within its rating and prices each bus. The
**DC-OPF** enforces the base case; the **SCOPF** also keeps every monitored limit after every contingency. Both
are lossless, like ERCOT's prices. In the UI they are the two modes of the OPF tool (P); from an agent, `opf` and
`scopf`.

## What the numbers mean

- **λ** (System λ): the price of energy at the reference bus (the case slack, or load-weighted with
  `--reference load`).
- **LMP** at a bus = λ − Σ μ × shift factor of each binding constraint at that bus. There is no loss component.
- **Shadow price μ** of a binding constraint: what one more MW of its limit would save, in $/MWh.
- **Congestion rent**: Σ μ × |flow| over the binding constraints, in $/h.
- **Costs**: fuel-based "studio" costs by default; Texas2k's own file prices every unit the same, so switch to
  case costs (OPF tool **Cost model**, or `--edit "cost_model model=case"`) only to compare ([data.md](../../data.md)).
- **Offers**: each unit's cost is offered as four equal pieces between Pmin and Pmax, each priced at its midpoint's
  marginal cost. Units with identical offers (the studio table's wind and solar at its $0.1/MWh floor, a unit added
  beside others of its fuel and size) are tie-broken by case row: each later row's pieces cost $0.000001/MWh more,
  so the earlier rows run first and every engine, warm start and re-solve dispatches them the same way.

```
$ uv run chatlmp opf --case texas2k --format table --limit 3
lambda                     26.38
summary.cost_per_h         1,082,488.0
summary.binding            1
summary.congestion_rent    962
…
branch  mu     dir  flow    limit  violation  kv   label
  2947  1.413   -1  -681.2  681.2          0  345  Houston 2 345 – Houston 12 345 #1
…
bus   name            area  zone  kv   lmp
1891  Houston 12 345     7     1  345  25.78
```

One line binds at its 681.2 MVA rating. Its μ is $1.413/MWh, so the rent is 1.413 × 681.2 = $962/h, and Houston 12
sits $0.60 below λ because load there relieves the line ([Sensitivities](sensitivities.md) takes that apart).

## The SCOPF

The security-constrained mode keeps the dispatch within limits after every contingency (N-1, an imported `.con`
list, or none). It adds only the post-contingency rows that bind, and reports **`certified: true`** when nothing
outside them is violated: the answer is then exact for the full N-1 problem. Rows no dispatch can meet are priced
at ERCOT's Att. P penalties ($300k-$1.05M/MWh) and counted as `unenforced_pairs`. `--reserves fixed|asdc`
co-optimises ERCOT's five AS products and reports each MCPC.

```
$ uv run chatlmp scopf --case texas2k --monitor-min-kv 345 --limit 3 --format table
certified       True
lambda          26.6
summary.cost_per_h                1,095,998.7
summary.unenforced_pairs          0
summary.counts.skipped.islanding  282
summary.counts.pairs_checked      2237220
…
element                             contingency                         shadow_price  flow    limit
Houston 43 345 – Richmond 2 345 #1  Houston 43 345 – Houston 46 345 #1         18.08  -794.1  794.1
…
bus   name            kv   lmp    energy  congestion
1967  Richmond 2 345  345  10.98    26.6      -15.62
```

(Columns trimmed.) Staying N-1 secure at 345 kV lifts λ from $26.38 to $26.60 and cost by $13,511/h. A **binding
pair** reads "Houston 43 – Richmond 2 is at its limit if Houston 43 – Houston 46 trips"; its $18.08 shadow price
puts Richmond 2 $15.62 below λ. 282 outages that would island buses were skipped and counted.

Drop `--monitor-min-kv` to monitor every rated branch and the run reports 57 unenforced pairs, λ $23,864.8 and LMPs
up to $1.31M/MWh: 115 kV load pockets the public model cannot secure, not market prices. Monitor 345 kV, or set a
uniform `--penalty`, for a bulk-system study. **Compare LMPs only at buses with load or generation**: identical
rows can split a shadow price, which leaves the price at a bare bus between them non-unique.

The formulation, reserves and validation: [scopf.md](../../scopf.md).

## See also

- [The OPF tool](../tools/opf.md)
- [Sensitivities](sensitivities.md) and [Contingencies](contingencies.md)
- [SCOPF reference](../../scopf.md) and [time series](../../timeseries.md) (one SCOPF per hour)
- CLI: [`chatlmp opf`](../../reference/cli.md#chatlmp-opf), [`chatlmp scopf`](../../reference/cli.md#chatlmp-scopf)
