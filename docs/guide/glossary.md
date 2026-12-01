# Glossary

*Part of the [Chat LMP documentation](../index.md).*

Power-systems and ERCOT market terms as Chat LMP uses them. Network conventions are MATPOWER's; market terms are
ERCOT's.

### AC power flow
The solution of the nonlinear power-balance equations for every bus's voltage magnitude and angle, given P and Q at
load (PQ) buses, P and |V| at generator (PV) buses, and |V|∠θ at the slack. It gives MW and Mvar flows, losses and
voltages, with generators held within their reactive limits. Solve tool `A`, `chatlmp ac`.

### Ancillary services
Capacity held back from energy to balance the system. Chat LMP models ERCOT's five products: Regulation Up
(REGUP), Regulation Down (REGDN), Responsive Reserve (RRS), ERCOT Contingency Reserve Service (ECRS) and
Non-Spinning Reserve (NSPIN). The SCOPF co-optimises them with energy (`reserves fixed` or `asdc`) from studio
capabilities by fuel and a summary of ERCOT's posted 2026 AS Plan (the median hourly quantity of each product);
deliverability across the network is not tested.

### Att. P penalty
The price of violating a network constraint that no dispatch can enforce, from ERCOT Nodal Protocols §22
Attachment P: $350k–$1.05M/MWh in the base case and $300k–$1M/MWh after a contingency, rising with voltage. The
SCOPF and the time series use it by default; `penalty` sets one uniform $/MWh instead.

### Binding constraint
A limit the optimum sits at, so that relaxing it by 1 MW would lower the cost; its [shadow price](#shadow-price) is
non-zero. The OPF lists them with μ; the SCOPF lists binding (element, contingency) pairs.

### Branch
A line or transformer between two buses (a MATPOWER branch row): impedance r, x, b, ratings A/B/C, tap, phase shift
and status. Chat LMP refers to one by its 0-based row (`2839`) or as `from-to-ckt` in external bus numbers.

### Bus
An electrical node, named by its external number from the case file. A bus is PQ, PV or the reference; a
substation on the map groups the buses of one site.

### Case
A network model and its data: buses, branches, generators, loads, costs and positions. Each has an id (`texas2k`,
`ieee118`, `ieee300`, `upload-<id>`, or one a plug-in registers) and a fingerprint, a hash of its tables.

### CEII
Critical Energy/Electric Infrastructure Information: grid data whose release is restricted (ERCOT calls it ECEII).
ERCOT's planning, operations and CRR models are CEII. Chat LMP uses public data only, and an uploaded model, which
may be CEII, stays on the machine.

### Congestion rent
Σ over binding constraints of shadow price × flow, in $/h: in a lossless market, what loads pay above what
generators receive. The OPF summary reports it (`congestion_rent`; $962/h on base-case Texas2k).

### Contingency
The loss of one or more elements: a branch, a unit, or a set of both. [N-1](#n-1) takes every single branch;
imported `.con` lists may hold multi-element outages. A tripped unit's output is picked up by the reference.

### Copper plate
A network with no transmission limits: one price, λ, everywhere.

### DAM
ERCOT's Day-Ahead Market: clears hourly energy and ancillary services for the next Operating Day from offers and
bids, with network constraints. The time series runs one security-constrained dispatch per hour of an Operating
Day ([timeseries.md](../timeseries.md)).

### DC power flow
The linearised power flow: lossless, all voltages 1.0 pu, small angle differences, resistance ignored, so
P = B′θ. Solve tool `D`, `chatlmp dc`.

### Edit
One change to a case: an op and its fields (`branch_status`, `branch_rating`, `load_scale`, `renewables`,
`cost_model`, …). Edits apply in order; every UI action is one, and undo walks them back. `chatlmp edits` lists
them.

### FCITC
First Contingency Incremental Transfer Capability: the largest MW transfer from a source to a sink before any
monitored element exceeds its limit, in the base case or after any contingency in the set (elements with a
distribution factor below `min_tdf`, 3% by default, do not limit). Transfer tool `T`, `chatlmp atc`.

### Flowgate
A monitored element, or set of elements, whose flow is limited. ERCOT publishes a constraint as a (monitored
element, contingency) pair in its SCED and DAM shadow-price reports, as the SCOPF lists its binding pairs.

### Hosting capacity
The MW of new generation (injection) or new load (withdrawal) a bus can take before any N-1 violation, with the
element and contingency that bind it: the FCITC from the bus to the system. Hosting tool `X`, `chatlmp hosting`.

### Island
A part of the network cut off from the rest. Chat LMP keeps an island live only if it has both generation and
load; otherwise its buses are dead (the Solve panel counts both).

### Jacobian
The matrix of partial derivatives of the P and Q mismatches with respect to bus angles and voltage magnitudes.
Each Newton-Raphson iteration solves J Δx = −mismatch.

### Job
A long run (`n1`, `scopf`, `timeseries`, `atc`, `hosting`, a sweep, a tune) with an id (a prefix
and its run hash), a state (`queued`, `running`, `done`, `failed`, `cancelled`, `lost`), progress, cancel and
resume. `chatlmp jobs`.

### LMP
Locational marginal price: the cost of serving one more MW at a bus, in $/MWh. Lossless, as in ERCOT:
LMP_b = λ − Σ_k SF_k,b · μ_k, an energy term and a congestion term. The OPF tool's LMP contour; `bus.lmp`.

### LODF
Line outage distribution factor: the change in flow on element l per MW that branch k carried before it opened,
LODF_l,k = PTDF_l,(k) / (1 − PTDF_k,(k)). `chatlmp lodf`.

### MCPC
Market Clearing Price for Capacity: ERCOT's clearing price of an ancillary service, in $/MW per hour. In the SCOPF
it is the dual of the product's balance row (`reserves.mcpc.RRS`).

### N-1
The criterion that the system stays within limits after the loss of any single element. The Contingency tool `C`
runs full AC over every branch outage, after a DC screen; `chatlmp n1`.

### Newton-Raphson
The iterative AC power-flow method: linearise the mismatch with the [Jacobian](#jacobian), solve, update θ and |V|,
repeat until the mismatch is below tolerance. It converges quadratically near a solution.

### OPF
Optimal power flow: the dispatch that minimises cost subject to power balance and network limits. Chat LMP's is
a DC-OPF, giving λ, LMPs, binding constraints and congestion rent. OPF tool `P`, `chatlmp opf`.

### OTDF
Outage transfer distribution factor: an element's PTDF after a contingency, OTDF = PTDF_e + LODF_e,k · PTDF_k.
SCOPF rows and FCITC are built from them; `chatlmp otdf`.

### PTDF
Power transfer distribution factor: the share of a source-to-sink transfer that flows on an element, in MW/MW, from
the DC network. With the reference bus as sink it is a [shift factor](#shift-factor). Transfer tool `T`,
`chatlmp ptdf`.

### PV→PQ switching
When a generator cannot hold its voltage setpoint within its reactive limits, its bus becomes PQ with Q at the
limit, and returns to PV if its voltage comes back across the setpoint. The Solve panel counts Q-limited units.

### Rate A
A branch's normal rating in MVA (MATPOWER `RATE_A`): the limit every Chat LMP tool enforces and the base of
"loading %". Rate B (emergency) applies after a contingency where the case sets it and the study asks for it.

### RTC+B
Real-Time Co-optimization plus Batteries, live in ERCOT from 5 December 2025. Since then the DAM buys ancillary
services against demand curves, as the SCOPF does with `--reserves asdc` ([scopf.md](../scopf.md)).

### Run hash
The SHA-256 of the engine fingerprint, the case fingerprint, the edits, the command and its inputs. It keys the
result cache and job ids; `provenance.run` shows it.

### SCED
Security-Constrained Economic Dispatch: ERCOT's real-time dispatch, every five minutes, producing base points, LMPs,
System Lambda and shadow prices.

### SCOPF
Security-constrained OPF: an OPF whose dispatch keeps every monitored element within its limit in the base case and
after every contingency in the set. OPF tool, Security-constrained mode; `chatlmp scopf`.

### Shadow price
The dual of a constraint: the change in total cost per MW the constraint is relaxed, in $/MWh. It is non-zero only
when the constraint binds. ERCOT publishes one per (element, contingency) pair; the OPF shows it as μ.

### Shift factor
The change in an element's flow per MW injected at a bus and withdrawn at the reference bus. ERCOT publishes shift
factors for binding constraints. Chat LMP solves them from the topology on every run.

### Slack bus
The reference bus: the angle reference (θ = 0) and, in power flow, the bus that takes up the mismatch and losses.
λ is the price at the reference; the SCOPF's `reference: load` uses a load-weighted distributed reference instead,
as ERCOT does.

### Snapshot
A saved case plus edits, with an id: the first 12 hex digits of a SHA-256 of the case fingerprint and the edit list,
so the same inputs always give the same id. It opens in the UI at `/?snapshot=<id>`; `chatlmp snapshot create`.

### System lambda
The energy component of price, λ: the dual of the power balance, the marginal cost of energy at the reference.
ERCOT publishes SCED and DAM System Lambda; the OPF reports it as `lambda`.

### Target
What a network command acts on: a case, optionally a snapshot, and an ordered list of edits (`--case`,
`--snapshot`, `--edit`).

### Worker pool
The local processes that run long studies in parallel (N-1, hosting, sweep scenarios); `CHATLMP_WORKERS`
sets how many.

## See also

- [Concepts](concepts/index.md)
- [FAQ](faq.md)
- [SCOPF and reserves](../scopf.md)
- [Transfer capability and hosting](../hosting.md)
