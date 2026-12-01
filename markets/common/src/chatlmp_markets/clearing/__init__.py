"""The clearing core: the LP/MIP builder on HiGHS, offer-curve semantics, network and aggregate rows with
penalty tables, price assembly, the reserve framework (`reserves`), runs, run chains and fast-start pricing transforms
(`runs`, `fast_start`), the pass graph (`passes`), and multi-interval look-ahead and mitigation steps (`lookahead`,
`mitigation`). docs/interfaces.md, "Clearing core", lists what market packages may rely on.

    from chatlmp_markets.clearing import Problem, AreaSpec, Node, Offer, Curve, Row, SolveOptions, assemble
    from chatlmp_markets.clearing import Chain, FastStartPricing, FastStartUnit, Eligibility, Amortization
"""
from __future__ import annotations

from .constraints import (KV_TIERS_ERCOT, ConstraintError, KvTiers, PenaltyRule, PenaltyTable, Relaxation, Row,
                          bands, branch_rows, external_key, rows_from_matrix)
from .curves import (Curve, CurveError, Cutter, Segment, ThreePart, average_blocks, from_quadratic, steps, uniform)
from .prices import (LMP, PriceError, aggregate, assemble, cap, clip_resplit, fill, identity_residual,
                     intertie_split, lag_day, nearest_energized, price_output, weights)
from .reserves import (DemandCurve, EnergyLimit, RampShare, ReserveError, ReserveOffer, ReserveRequirement,
                       ResourceCap, Scenario, location_nodes, requirements_from_market, single_product)
from .problem import (AreaSpec, Bid, ClearingError, LinkRamp, LinkSpec, Node, Offer, Problem, Solution, SolveOptions,
                      injection_rows_from_market, links_from_market, nisl_row)
from .runs import (AddDemand, Adder, AreaPrices, CapRegime, Chain, ChainResult, ReleaseUnits, RequirementCurves,
                   RunContext, RunError, SetLimits)
from .passes import Carry, Demand, GraphResult, Mitigated, PassContext, PassGraph, PassResult
from .fast_start import (Amortization, Composite, Eligibility, FastStartError, FastStartPricing, FastStartUnit,
                         ProxyOffers, composite, composite_offer)
from .lookahead import (Lookahead, LookaheadChainResult, LookaheadError, LookaheadSolution, Ramp, Rolled, RollResult,
                        Setter, Stage, State, Storage, Terminal, WindowPlan, plan, roll, solve_chain, stages,
                        step_minutes)
from .mitigation import (CCTParams, ConductImpact, DCPAParams, DynamicPathAssessment, HourState, MitigatedOffer,
                         MitigationError, MitigationResult, MitigationStep, StepTest, ThreePivotalSupplier, Threshold,
                         TPSParams, TwoStepSCED, WHAT_IF_ONLY, WhatIfCase)

__all__ = ["Lookahead", "LookaheadChainResult", "LookaheadError", "LookaheadSolution", "Ramp", "Rolled", "RollResult",
           "Setter", "Stage", "State", "Storage", "Terminal", "WindowPlan", "plan", "roll", "solve_chain", "stages",
           "step_minutes",
           "CCTParams", "ConductImpact", "DCPAParams", "DynamicPathAssessment", "HourState", "MitigatedOffer",
           "MitigationError", "MitigationResult", "MitigationStep", "StepTest", "TPSParams", "ThreePivotalSupplier",
           "Threshold", "TwoStepSCED", "WHAT_IF_ONLY", "WhatIfCase",
           "AddDemand", "Adder", "Amortization", "AreaPrices", "AreaSpec", "Bid", "CapRegime", "Carry", "Chain",
           "ChainResult", "ClearingError", "Composite", "ConstraintError", "Curve", "CurveError", "Cutter",
           "Demand", "DemandCurve", "Eligibility", "EnergyLimit", "FastStartError", "FastStartPricing",
           "FastStartUnit", "GraphResult", "KV_TIERS_ERCOT", "KvTiers", "LMP", "LinkRamp", "LinkSpec", "Mitigated",
           "Node", "Offer", "PassContext", "PassGraph", "PassResult",
           "PenaltyRule", "PenaltyTable", "PriceError", "Problem", "ProxyOffers", "RampShare", "Relaxation",
           "ReleaseUnits", "RequirementCurves", "ReserveError", "ReserveOffer", "ReserveRequirement",
           "ResourceCap", "Row", "RunContext", "RunError", "Scenario", "Segment", "SetLimits", "Solution",
           "SolveOptions", "ThreePart", "aggregate", "assemble", "average_blocks", "bands", "branch_rows",
           "cap", "clip_resplit", "composite", "composite_offer", "external_key", "fill", "from_quadratic",
           "identity_residual", "injection_rows_from_market", "intertie_split", "lag_day", "links_from_market", "location_nodes",
           "nearest_energized", "nisl_row", "price_output", "requirements_from_market", "rows_from_matrix",
           "single_product", "steps", "uniform", "weights"]
