# Hosting (X)

*Part of the [Chat LMP documentation](../../index.md).*

> **Engine:** Chat LMP's own kernels solve this, on the case's PyPSA Network ([pypsa.md](../../pypsa.md#the-end-state)).

**What it answers:** how much new generation (or new load, such as a data centre) can each bus take before any line
or transformer exceeds its rating, in the base case or after any single outage, and what binds it? Hosting answers
for every candidate bus at once and draws the answer as a heatmap. Each site's number is its FCITC from the bus to
the system, computed exactly ([how](../../hosting.md)): a hosting-capacity heatmap of the kind FERC Order 2023 asks
transmission providers to publish, live on any edit.

## Steps

1. Press **X**. The screen starts as a job at once with the defaults: sites at 138 kV and up, every rated branch
   monitored, N-1, balanced by the units. While it runs the panel shows "Screening N of M elements" with **Cancel**.
2. Under **Show**, pick **Generation** (injection capability) or **Load** (load hosting). Both are computed in the
   same run, so switching is instant.
3. To change the study, set **Sites** (the candidate voltage, e.g. **≥ 138 kV**), **Monitored** (**All** or a
   voltage class and up), **Contingencies** (**N-1**, **Imported list** on a model with a `.con` file, or **None**)
   and **Balanced by** (**Units**: a new unit displaces the online fleet by capacity and a new load is served by it;
   **Loads**: system load in proportion to MW). Press **Run hosting**.
4. Click a substation on the map, or a row under **Best sites for generation** (or **for load**). The site card
   opens, the map frames the site with its limiting element and outage, and draws every branch's post-contingency
   flow with the site at its capability: the limiter in the overload colour, the outage in the highlight colour.
   **Clear** returns to the heatmap.

![A Texas2k site: Throckmorton 345 takes 2,240 MW of new generation before Troy 115 – Bruceville 115 overloads after the Donie – Madisonville 345 kV outage; AC puts it at 1,260 MW (Thermal dark)](../../screenshots/thermal-dark-hosting-site.webp)<br><sub>[© OpenStreetMap contributors, ODbL](https://www.openstreetmap.org/copyright)</sub>

## Reading the result

- **The heatmap** is a contour of each station's best candidate bus, in MW with N-1. It uses the theme's price ramp
  reversed, so scarce capacity is hot; the legend steps run 0, 50, 100, 200, 300, 500, 750, 1,000, 1,500, 2,000 MW.
- **Median site**, **Best site** (MW), **≥ 3,000 MW** (sites that reach the study cap) and **Contingencies**
  summarise the side shown.
- **The site card** gives the capability ("≥" when it reaches the cap), the AC check of its binding pair, and:
  **Limited by** (the element), **After** (the contingency, or "base case"), **Distribution factor** (% of each MW
  injected that lands on the element), and **Flow before / limit** with the headroom, in MW.
- The footer counts sites × monitored × contingencies, skipped islanding outages and the (element, contingency)
  pairs already over their limit, which are skipped.

## Caveats

- **The screen is DC; the AC check covers the best sites only** (10 per side in the UI). On Texas2k AC limits
  differ from DC by −30% to +30%, as at Throckmorton above (2,240 MW DC, 1,260 MW AC).
- **min_tdf matters.** Elements moved by less than 3% of each MW cannot limit a site, the industry convention. A
  site limited only by such elements shows a high capability; lower `--min-tdf` to count them.
- **Pre-existing violations are skipped, never limits.** A case can carry (element, contingency) pairs already over
  their limit (138 on Texas2k: `pre_existing` in the run below); a site that relieves one is unaffected.
- **No redispatch:** the injection moves only the balancing group. Outages that island buses are skipped and counted.
- **An edit makes the result stale** and cancels a running screen: run it again.

## From an agent

```
$ uv run chatlmp hosting --case texas2k --min-kv 345 --limit 3 \
    | jq -c '.summary | {candidates, contingencies, pre_existing, gen_median, load_median, ms: .timings.total_ms}'
{"candidates":225,"contingencies":2761,"pre_existing":138,"gen_median":267.2,"load_median":414.5,"ms":2734.0}
$ uv run chatlmp hosting --case texas2k --min-kv 345 --limit 3 \
    | jq -c '.gen[] | {name, mw, element, contingency, tdf, ac: .ac.mw}'
{"name":"Throckmorton 345","mw":2239.6,"element":"Troy 115 – Bruceville 115 #1","contingency":"Donie 345 – Madisonville 345 #1","tdf":-0.0421,"ac":1259.5}
{"name":"Fort Worth 10 345","mw":2149.8,"element":"Troy 115 – Bruceville 115 #1","contingency":"Donie 345 – Madisonville 345 #1","tdf":-0.0439,"ac":1216.8}
{"name":"Fort Worth 12 345","mw":2138.0,"element":"Troy 115 – Bruceville 115 #1","contingency":"Donie 345 – Madisonville 345 #1","tdf":-0.0441,"ac":1211.2}
```

The second call returns the cached run. The `load` list has the same fields for load hosting.
`--format parquet --out <dir>` writes every site to `bus.parquet`; `--balance load`, `--buses` and `--max-mw` match
the panel's options. `chatlmp atc --case <case> --source bus:<bus> --sink system:0` gives one site in full detail. References:
[`chatlmp hosting`](../../reference/cli.md#chatlmp-hosting); MCP tool [`hosting`](../../reference/mcp.md#hosting).

## See also

- [Transfer capability and hosting](../../hosting.md): the definition, the exact pruned screen and its validation
- [Transfer](transfer.md): FCITC between any source and sink
- [Sensitivities](../concepts/sensitivities.md)
- [Contingencies](../concepts/contingencies.md)
- [FCITC in the glossary](../glossary.md#fcitc)
