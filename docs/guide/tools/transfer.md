# Transfer (T)

*Part of the [Chat LMP documentation](../../index.md).*

> **Engine:** Chat LMP's own kernels solve this, on the case's PyPSA Network ([pypsa.md](../../pypsa.md#the-end-state)).

**What it answers:** if I move power from here to there, which lines carry it, and how many MW can move before
something overloads, in the base case or after any single outage? Transfer gives the
[PTDF](../glossary.md#ptdf) of a source→sink transfer as a heat map, then the transfer capability with
contingencies ([FCITC](../glossary.md#fcitc)) one way or both, with the (element, contingency) pairs that limit it
and an AC check of the worst ones: the transfer-limit (FCITC) study of transmission planning.

![Texas2k, WEST → COAST: FCITC 261 MW, limited by Hockley 115 – Waller 115 after the Houston 27 – Hempstead 1 345 kV outage (AC 424 MW); the map shows that row's post-contingency flows (Transit light)](../../screenshots/transit-light-transfer-fcitc.webp)<br><sub>[© OpenStreetMap contributors, ODbL](https://www.openstreetmap.org/copyright)</sub>

## Steps

1. Press **T**. On a case with areas the tool starts on a west-to-coast transfer (WEST → COAST on Texas2k) and
   computes its PTDF at once.
2. Set the **Source** and **Sink**. Each is an **Area** (pick from the list) or a **Bus**: press **Pick on map**,
   then click a substation ("Click a substation…"); its highest-voltage bus is used. Area transfers are spread over
   the area's online units by capacity. Press **Compute PTDF**.
3. The lines now show **Transfer share |PTDF|** (0 to the largest), and particles show the incremental flow.
   **Base case only** gives the first limit with no contingencies (2,461 MW for WEST → COAST, at Houston 2 345 –
   Houston 12 345), and **Most affected branches** lists the largest PTDFs as signed percentages.
4. Under **Transfer capability with contingencies**, choose **Monitored** (**All**, or a voltage class and up),
   **Contingencies** (**N-1**, **Imported list** on a model that brought a `.con` file, or **None**) and
   **Directions** (**Source → sink** or **Both ways**). Press **Compute FCITC**. It runs as a job ("Screening N of M
   contingencies", with **Cancel**); on Texas2k it takes a few seconds.
5. Click a limiter row. The map frames the element (in the overload colour) and the outage (in the highlight
   colour) and draws every branch's post-contingency flow with the transfer at that row's limit; the top bar shows
   "post-contingency view". Click the row again to return to the solved flows.

## Reading the result

Each direction has a callout with its FCITC in MW (or "unlimited") and an AC chip for the binding pair, then the
ten most limiting rows:

| Field | Meaning |
|---|---|
| element | the monitored branch that reaches its limit |
| "after …" or "base case" | the contingency in force when it does |
| OTDF | MW on the element per MW transferred, after that contingency (the PTDF in the base case) |
| flow / limit MW | the element's pre-transfer flow and its limit (rate A; rate B after a contingency where set) |
| the number on the right | the transfer, in MW, at which this pair reaches its limit; the smallest is the FCITC |
| AC chip | the AC re-solve of that pair: **AC 424 MW** is the AC limit; **AC collapse 380 MW** is the last transfer the power flow solved before it stopped solving; **AC not located: 401–453 MW** (or **over 401 MW**) is where the limit lies when the search ran out of solves before locating it; **AC not reached**, **AC pre-existing** and **AC diverged** say why there is none ([hosting.md](../../hosting.md)) |

The note under a direction counts the pairs already over their limit in the direction the transfer pushes them:
"skipped, not limits".

## Caveats

- **Pre-existing violations are skipped, never limits.** A pair already over its limit on the side the transfer
  pushes it cannot set a capability (it would be negative). It is reported and skipped.
- **Elements moved less than 3% per MW do not count** (min_tdf, SPP's convention; PJM uses 5%). Set
  `--min-tdf 0` from the CLI to count every element.
- **The screen is DC.** Only the most limiting pairs are re-solved in AC (3 per direction in the UI); AC limits on
  Texas2k differ from DC by −30% to +30%. COAST → WEST shows why: DC finds 68 MW, while in AC the limiter is already
  over its limit (**AC pre-existing**).
- **No redispatch.** The transfer moves injections only; units do not respect their own limits, as in a transfer
  study. Outages that island buses are skipped and counted.
- An edit (Outage, a slider) cancels a running scan and makes the result stale: compute it again.

## From an agent

`chatlmp ptdf` is the heat map and base-case limit; `chatlmp atc` is the FCITC with its limiter table. Endpoints
are `kind:id`: `bus:`, `area:`, `zone:`, `buses:` or `system:0`.

```
$ uv run chatlmp atc --case texas2k --source area:5 --sink area:7 --reverse \
    | jq -c '.directions[] | {label, fcitc, pre_existing: .pre_existing.count,
             top: (.limiters[0] | {element, contingency, mw, otdf, p0, limit, ac: .ac.status, ac_mw: .ac.mw})}'
{"label":"WEST → COAST","fcitc":261.0,"pre_existing":4,"top":{"element":"Hockley 115 – Waller 115 #1",
 "contingency":"Houston 27 345 – Hempstead 1 345 #1","mw":261.0,"otdf":-0.0436,"p0":-138.0,"limit":149.4,
 "ac":"converged","ac_mw":424.2}}
{"label":"COAST → WEST","fcitc":68.1,"pre_existing":2,"top":{"element":"Manor 115 – Austin 6 115 #1",
 "contingency":"Manor 1 345 – Austin 27 345 #1","mw":68.1,"otdf":0.0529,"p0":145.8,"limit":149.4,
 "ac":"pre_existing","ac_mw":0.0}}
```

(Lines wrapped. The full result also has `counts`: 3,043 monitored × 2,761 contingencies, 282 islanding outages
skipped. The screen took 0.19 s and the AC checks 2 s: the CLI AC-confirms 5 pairs per direction by default,
`--ac-top`.) References: [`chatlmp ptdf`](../../reference/cli.md#chatlmp-ptdf),
[`chatlmp atc`](../../reference/cli.md#chatlmp-atc), [`chatlmp otdf`](../../reference/cli.md#chatlmp-otdf)
(a transfer after one named outage); MCP tools [`ptdf`](../../reference/mcp.md#ptdf) and
[`atc`](../../reference/mcp.md#atc).

## See also

- [Transfer capability and hosting](../../hosting.md): the definition, the exact computation, validation and speed
- [Sensitivities](../concepts/sensitivities.md): PTDF, LODF and OTDF
- [Hosting](hosting.md): the same question for every bus at once
- [Contingencies](../concepts/contingencies.md)
- [OTDF in the glossary](../glossary.md#otdf)
