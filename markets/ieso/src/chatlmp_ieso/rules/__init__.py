"""IESO's rule modules (the shared rule-module template plus IESO's own rules).

Each module reads its numbers from the dated parameter tables (`chatlmp_markets.params.ParamTable`) by key and
states, in its docstring, the source section and what the shared engine (chatlmp-markets M1 to M4) must provide.
What the frozen interfaces (interface version 2) already support is implemented; the rest raises `NotYet`.

| Module | IESO rule | Status |
|---|---|---|
| `components` | price identity signs from the formula rows | implemented |
| `caps` | price bounds and offer floors | implemented |
| `clipping` | LMP clipping and loss/congestion re-split (App. 7.5 s.23.3.1.3-6) | implemented |
| `losses` | marginal loss factors derived from published components | implemented |
| `penalties` | scheduling-run and pricing-run penalty classes | implemented |
| `reserves` | 10S/10N/30R products, cascaded requirements, demand-curve laminations, reserve price cascade, one row per region | implemented; requirement MW and regions are published series |
| `interchange` | radial intertie zones, limits, NISL row, ICP, wiring onto a clearing problem | implemented; the NISL in force is open (the table holds its normal setting; a what-if assumes one) |
| `passes` | DAM three-pass orchestrator on the shared `PassGraph`, PD and RT (what-if only) | implemented; look-ahead waits for F9 |
| `eligibility` | lamination price-setting eligibility (App. 7.5 s.9.8) | `NotYet` (needs offer laminations, F21) |
| `mitigation` | conduct and impact thresholds (what-if only) | threshold lookup implemented; tests `NotYet` |
| `settlement` | OEMP = DA OZP + LFDA; Global Adjustment outside the market | OEMP and all-in split implemented; LFDA `NotYet` |
| `fast_start` | none: IESO has no fast-start or extended pricing | nothing to apply |
"""


class NotYet(NotImplementedError):
    """A rule the shared engine cannot run yet; the message names the engine feature it waits for."""
