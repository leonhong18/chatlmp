# Transfer capability and the hosting heatmap

*Part of the [Chat LMP documentation](index.md).*

> **Engine:** Chat LMP's own kernels solve this, on the case's PyPSA Network ([pypsa.md](pypsa.md#the-end-state)).

Two studies on one engine, both N-1:

- **Transfer capability (FCITC).** How much power can move from a source to a sink before something overloads, in
  the base case or after any outage, and what limits it. The Transfer tool (T), the `atc` command and
  `POST .../atc`: the transfer-limit (FCITC) study of transmission planning.
- **Hosting.** For every candidate bus, how much new generation (injection) or new load (withdrawal) it can take
  before any N-1 violation, and the element and outage that bind it. The Hosting tool (X), the `hosting` command
  and `POST .../hosting`: a hosting-capacity heatmap of the kind FERC Order 2023 asks transmission providers to
  publish, live on any snapshot or edit instead of pre-computed.

Every run solves its shift factors from the loaded network's topology. **Nothing is learned** (a design rule).

## The definition

The FCITC of a transfer is the largest t ≥ 0 such that, for every monitored element e and every contingency c of
the set (and the base case),

    P0(e, c) + t · D(e, c)  ≤  limit(e, c)          whenever |D(e, c)| ≥ min_tdf

- **P0** is the element's pre-transfer flow: the DC flow of the current working state, before or after c.
- **D** is its transfer distribution factor: flow on e per MW transferred. It is the PTDF in the base case and the
  OTDF (PTDF + LODF · PTDF of the outaged branches) after c.
- **The limit** is rate A, or rate B after a contingency where the case sets it (`rating`).
- **min_tdf** (3% by default) is the distribution factor below which an element is not limited by the transfer. SPP's
  deliverability study uses 3% and PJM 5%. Set it to 0 for every element.
- **Pre-existing violations.** An element already over its limit, on the side the transfer pushes it towards,
  cannot set a capability (it would be negative). It is skipped and reported. A transfer that relieves it is
  unaffected and may still meet its opposite limit later.

Hosting at bus b is the FCITC of b → the balancing group (injection) and of the balancing group → b (withdrawal).
The balancing group is either the online units in proportion to capacity (`balance="gen"`, the default: a new unit
displaces the fleet, a new load is served by it; DC ties are fixed schedules and do not take part) or the loads in proportion to MW (`balance="load"`).
Endpoints for FCITC are a bus (a POI), a bus set, an area, a zone or the whole system (`system:0`). Areas, zones and
the system are weighted by unit capacity (`basis="gen"`) or by load.

## How FCITC is computed (`engine/transfer.py`)

It reuses the SCOPF engine's post-contingency machinery (`scopf.PostFlows`, [scopf.md](scopf.md)):

1. One block of LODF columns per 1,024 outages, from the topology's single LU factor.
2. Each block is applied to the pre-transfer flows and to the flows with 1 MW transferred. D is the difference,
   which is exact because DC flows are linear in the injections.

Every contingency kind the SCOPF handles is therefore handled here the same way: single branches, islanding
singles (`islanding="include"`), and `.con` entries with tripped units or islands. Several directions share each
LODF block. The limiter table keeps the `limiters` smallest transfer limits per direction. Each row has the element,
the contingency, D (OTDF) and the base-case PTDF, the pre-transfer flow, the limit, the headroom, and a status:
`binding` (it sets the FCITC), `limiting` or `pre_existing`.

**AC confirmation** (`ac_transfer_limit`) takes the `ac_top` most limiting rows. For each, it searches the transfer
at which that element's full AC flow after that contingency reaches its limit. A branch's flow is the larger end's
|S| in MVA; an interface's is the signed weighted MW. The search starts from the DC answer and takes secant steps,
safeguarded by bisection. Each step is a Newton-Raphson solve with reactive limits, warm-started from the last one.
The transfer is applied as in a transfer study: bus injections change, units do not, and the slack picks up losses.
The result is one of:

- `converged`: the AC limit, in MW;
- `collapse`: the power flow stops solving first; the reported MW is the last solved point, within the tolerance of
  the first transfer that does not solve;
- `not_located`: the search ran out of solves before it located either within the tolerance; the reported MW is the
  largest transfer a solve found within the limit, with that solve's flow and the `bracket` [lo, hi] the limit lies
  in (hi a transfer past the limit or one that did not solve; null when no solve has gone past the limit yet);
- `not_reached`: still within the limit at the search's ceiling;
- `pre_existing`;
- `base_diverged`.

This is PowerWorld's "iterated linear, then full contingency" for the pairs that matter. It is not an AC re-screen
of every pair, so an AC-only limiter that the DC screen ranks low is not looked for.

## How the hosting screen is computed (`engine/hosting.py`)

Running FCITC bus by bus would cost elements × contingencies × buses: 3,043 × 2,761 × 1,725 on Texas2k at 115 kV and
up, and it grows with the cube of a case's size. The screen reaches the same numbers from three facts.

1. **Distribution factors factor.** Let F[l, b] be the flow on branch l per MW injected at b and withdrawn by the
   balancing group. It takes one LU solve per candidate bus. Then
   D_b(e, k) = F[e, b] + L(e, k) · F[k, b]. L(e, ·) for every contingency comes from one transposed solve (e's PTDF
   row), so each monitored element is independent. The elements are processed in blocks on the worker pool, with
   F in shared memory, read-only.
2. **Candidates by threshold.** D_b(e, k) can reach min_tdf only where |F[e, b]| ≥ min_tdf/2 or
   |L(e, k)| · |F[k, b]| ≥ min_tdf/2; for a list entry over branches C, D = F[e, b] + Σ Lv_j F[C_j, b], so some
   |Lv_j| · |C| · |F[C_j, b]| ≥ min_tdf/2. The rows of F thresholded at min_tdf/2, sorted by magnitude, give each
   pair's candidate buses without touching the rest (one `searchsorted` per pair) wherever the coefficient (|L|, or
   |Lv_j| · |C|) is at most 1, which holds for single outages of a branch on a network of positive reactances: a
   unit source-to-sink flow carries at most 1 on any branch, before or after an outage. A larger coefficient (a list
   entry such as two parallel circuits, an interface, a negative reactance) reads that row of F whole, and the index
   holds any |F|.
3. **Far contingencies are bounded together.** For the contingencies with |L(e, k)| < ε (most of them), D lies in
   F[e, b] ± ε · max_k |F[k, b]|. The whole family is bounded below by its smallest headroom over that interval.
   Only where that bound falls under the bus's best limit so far (base case, near pairs, capped at `max_mw`) is the
   family evaluated exactly, at O(contingencies) per (element, bus).

So every capability is exact under the definition above, capped at `max_mw` and shown as "≥ max_mw" there. ε is a
speed knob (`near`, as a share of min_tdf), not an accuracy one. Islanding outages, single or listed, are skipped
and counted: an injection inside the island would be lost with it. Equal limits, such as parallel circuits, go to
the lower element, then the lower contingency, so the pool's result is identical to a serial run.

AC confirmation re-solves the binding pair of the `ac_top` best sites per side, on the pool.

## Using it

- **UI, Transfer (T).** Pick a source and a sink (an area, or a bus on the map). **Transfer capability with
  contingencies** computes FCITC one way or both ways. It shows the limiter table with OTDF, flow and limit, and the
  AC check. Clicking a row marks the element in the overload colour and the outage in the highlight colour, and draws
  the post-contingency flows at that row's transfer limit. The base-case first limit stays below it.
- **UI, Hosting (X).** The screen runs as a job when the tool opens: 138 kV and up by default, N-1, balanced by the
  units. Options: sites, monitored voltage, contingency set, balancing group. The heatmap is a contour of each
  station's best candidate. It uses the theme's price ramp reversed, so scarce capacity is hot, and its legend steps
  are in MW. **Generation / Load** switches the side. Clicking a station or a listed site shows its capability, the
  limiting element and outage, the distribution factor, flow, limit and headroom, and the AC check (in the API's
  site rows, `kv` is the site's own voltage and `limiter_kv` its limiter's). The map draws
  the post-contingency flows with the site at that capability, framed to show the site and its limiter. An edit
  makes the result stale; run it again.
- **CLI / MCP.**

  ```
  chatlmp atc --case texas2k --source area:5 --sink area:7 --reverse --limit 5
  chatlmp atc --case texas2k --directions 'area:1>area:3' --directions 'bus:1834>system:0'
  chatlmp hosting --case texas2k                                     # every 138 kV+ bus (Texas2k: 225 at 345 kV)
  chatlmp hosting --case texas2k --min-kv 115 --balance load --format table
  chatlmp hosting --case texas2k --min-kv 115 --format parquet --out /tmp/hosting   # bus.parquet: every site
  ```

  Both commands are jobs (`atc-…`, `ho-…`) with progress and cancel, cached by run hash. Frames keep full precision.
  - Sweep metrics: `atc.fcitc` (the first direction), `direction.fcitc[1]`, `min(limiter.mw)`,
    `bus.gen_mw[<bus>]`, `max(bus.load_mw)` and `summary.gen_median`.
  - The `bus` table has every site's `gen_mw`, `load_mw`, limiter element, branch, contingency and distribution
    factor, and its AC check.
- **API.** `POST .../atc`, `POST .../atc/jobs`, `GET|DELETE .../atc/jobs/current`, `GET .../atc/flows/{d}/{rank}`;
  `POST .../hosting`, `POST .../hosting/jobs`, `GET|DELETE .../hosting/jobs/current`, `GET .../hosting/site/{i}`
  ([api.md](api.md)).

## Validation

`tests/test_transfer.py`, `tests/test_hosting.py`, `tests/test_agent_transfer.py`, `tests/test_api_transfer.py`,
and the lab (`docs/approximations.md`, id `fcitc_brute`):

| Check | Reference | Result |
|---|---|---|
| FCITC, Texas2k, three area directions, N-1 at 345 kV | brute force: every post-contingency network re-factorized, the transfer ramped with real DC solves (bisection, then the exact crossing between the last two solved points) | equal to 1e-6 MW; the named limiter sits at its limit to 1e-6 MW in its own re-factorized network |
| FCITC, Texas2k, West ⇄ Coast, full N-1 (2,761 × 3,043) | the same brute force (117,778 DC solves) | within 4e-10 MW; 0.16 s against 25 s |
| AC confirmation | an independent AC solve at the reported transfer | the element at its limit to 0.2% |
| Hosting, Texas2k 115 kV+ (1,725 sites), default and far-family-heavy settings, an imported list with a two-branch, a branch + unit and a unit-only entry, both balancing groups | `fcitc(bus → system)` and back at sampled buses | equal to 1e-6 MW, the same limiter |
| Hosting on the pool | the serial run | identical values, elements and contingencies |

## Speed (one 16-core machine, 10 workers)

| Study | Size | Time |
|---|---|---|
| FCITC, Texas2k, both directions in one scan | 2,761 contingencies × 3,043 monitored | 0.18 s (+ about 0.07 s per AC-confirmed limiter) |
| Hosting, Texas2k, 225 sites at 345 kV | 2,761 × 3,043 | 0.5 s |
| Hosting, Texas2k, 1,725 sites at 115 kV+ | 2,761 × 3,043 | 1.4 s (serial) |

## Caveats

- **The screen is DC.** Losses, reactive flows and voltage limits enter only through the AC confirmation of the best
  sites and the most limiting pairs. On Texas2k, AC limits differ from DC by −30% to +30%: MVA includes reactive
  flow, and the injection changes voltages.
- **No redispatch.** A transfer or a new site moves injections only (the balancing group). Units do not re-commit or
  respect their own limits, as in a transfer study.
- **Inherited violations.** Texas2k at rate A has pre-existing N-1 violations (about 60 pairs that no dispatch can
  hold secure, [scopf.md](scopf.md)). Pairs already over their limit are skipped. A site whose
  injection relieves one is unaffected.
- **min_tdf matters.** A site with a large injection limited only by elements it moves by less than min_tdf shows a
  high capability. That is the industry convention; set `min_tdf` lower to count them.
