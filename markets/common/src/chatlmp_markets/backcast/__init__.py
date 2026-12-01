"""The back-cast harness and the exactness ladder (docs/interfaces.md "Back-cast harness" and "The
exactness ladder: E0 and E1").

- `harness`: the `HourModel` protocol a market implements, and `Harness`, which plans, stamps, stores and resumes.
- `stamps`, `store`: the row stamps and the crash-safe result store with locks.
- `plans`, `scoreboard`: run plans, and scores by rung and hour class against the ladder's bars.
- `e0`, `e1`: rungs E0 (exact decomposition) and E1 (the network at the point, on `chatlmp_markets.infer`).
- `masked`, `commitment`, `e2`: the masked, unlocated supply stack, commitment inference against published aggregates,
  and rung E2, the copper plate, for located and masked markets.
- `fundamental`: a reference-price stack for markets whose offers are never public.
"""
from __future__ import annotations

from .stamps import canonical, content_hash, module_sources, package_data, source_hash, stamp
from .store import ResultStore, StoreError, locked, write_atomic, write_json
from .harness import Harness, HarnessError, HourModel, Plan, check_model
from .plans import full, merge, sample_days, select
from .scoreboard import (ALL, HOUR_CLASSES, Bar, BarResult, HourClassifier, Scoreboard, bars_from_ladder, error_stats,
                         from_rows, score)
from .e0 import (Aggregate, AggregateResult, E0Report, E0Spec, aggregates_from_params, check_e0, decompose, e0_spec,
                 ieso_clip_resplit, recompute)
from .e1 import E1Report, E1Spec, check_e1, e1_spec
from .masked import (POOL, AggregateSupply, FleetUnit, MaskedDay, MaskedError, MaskedOffer, Placement, SupplyMap,
                     aggregate_curve, code_days, place_fleet)
from .commitment import (InferenceOptions, InferredCommitment, Recovery, check_aggregates, classify_hours,
                         infer_commitment, recovery, score_aggregates)
from .e2 import MISSING_INPUT, E2Hour, E2Model, E2Options, E2Source, copper_plate, missing_inputs
from .fundamental import (FundamentalError, FundamentalResult, FundamentalStack, IntertieModel, PublishedOutput, Sourced,
                          StackPiece, ThermalTranche, build_stack, inferred, published)

__all__ = ["FundamentalError", "FundamentalResult", "FundamentalStack", "IntertieModel", "PublishedOutput", "Sourced",
           "StackPiece", "ThermalTranche", "build_stack", "inferred", "published",
           "ALL", "Aggregate", "AggregateResult", "AggregateSupply", "Bar", "BarResult", "E0Report", "E0Spec",
           "E1Report", "E1Spec", "E2Hour", "E2Model", "E2Options", "E2Source", "FleetUnit", "HOUR_CLASSES", "Harness",
           "HarnessError", "HourClassifier", "HourModel", "InferenceOptions", "InferredCommitment", "MISSING_INPUT",
           "MaskedDay", "MaskedError", "MaskedOffer", "POOL", "Placement", "Plan", "Recovery", "ResultStore", "Scoreboard",
           "StoreError", "SupplyMap", "aggregate_curve", "aggregates_from_params", "bars_from_ladder", "canonical",
           "check_aggregates", "check_e0", "check_e1", "check_model", "classify_hours", "code_days", "content_hash",
           "copper_plate", "decompose", "e0_spec", "e1_spec", "error_stats", "full", "from_rows", "ieso_clip_resplit",
           "infer_commitment", "locked", "merge", "missing_inputs", "module_sources", "package_data", "place_fleet",
           "recompute", "recovery", "sample_days", "score", "score_aggregates", "select", "source_hash", "stamp",
           "write_atomic", "write_json"]
