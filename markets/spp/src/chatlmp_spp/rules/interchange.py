"""SPP's interchange: Fixed, Dispatchable and Up-To-TUC transactions at External Interface settlement locations.

Sources: IMP Rev 121 §4.2.2.7, §4.2.3.3, §4.2.4 (transaction types; Up-To-TUC is DA only and caps the congestion-plus-
loss spread between source and sink in one BAA; dispatchable offers up to $2,000), §4.5.4.3 (interface prices are
fixed-weight averages of external pnodes), §4.1.8.1 (M2M redispatch with MISO), §4.3.1.1 (parallel-flow forecasts
and RCF firm-flow entitlements in the DA model).

What the shared engine must provide (features F10, F11, F17): interface locations priced from weighted external
pnodes (`Location(kind="interface")` with a fixed `WeightSet`, from the node registry), dispatchable interchange as
price-sensitive injections at those locations, and an Up-To-TUC row: a transaction that clears only while the
source-to-sink congestion-plus-loss spread is below its bid. Implemented: the transaction catalogue. Stubs: the
Up-To-TUC row and the parallel-flow inputs.
"""
from __future__ import annotations

from ..tables import Reader
from . import NotYetSupported


def transaction_types(r: Reader) -> tuple[str, ...]:
    return r.items("interchange.transaction_types")


def settles_at(r: Reader) -> str:
    return r.text("interchange.settles_at")


def up_to_tuc_rows(*_, **__):
    raise NotYetSupported("interchange.up_to_tuc_rows",
                          "a spread-capped transaction row in the DA clearing (chatlmp-markets' clearing core, "
                          "feature F11)")


def parallel_flows(*_, **__):
    raise NotYetSupported("interchange.parallel_flows",
                          "parallel-flow forecasts (not public) and the market-to-market FFE inputs, which no public "
                          "package provides")


__all__ = ["parallel_flows", "settles_at", "transaction_types", "up_to_tuc_rows"]
