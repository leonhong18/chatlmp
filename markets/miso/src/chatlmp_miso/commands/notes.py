"""What every MISO help text and guide must tell an agent, in one place.

`MISO_OWN` is what only this package can say; `ALL_MARKETS` is what holds for every market, which the `markets`
plug-in's help states itself; `STATEMENTS` is both. `block()` is the text `--help` shows on a `miso.*` op, which is this
package's alone: as comment lines of its first example (`shlex` drops them, so the example still parses), which is also
what its MCP tool description shows.

A generic op belongs to the `markets` plug-in, which reads what MISO says about it from `MarketData.notes` and
`next_steps` (`backcast.data.MisoData`), so this package never edits one. `statements_for(op)` is every statement of
`MISO_OWN`, the ones bearing on that op first: help and the MCP description show them up to the engine's budget and then
point at `markets guide --market miso`, and the op's result (`market_notes`) and that guide carry all of them. `NEXT_STEPS`
is each op's `--market miso` command. `tests/test_docs.py` holds every statement in the guide and in every op's result.
"""
from __future__ import annotations

from ..data._meta import TERMS_CODE

MISO_OWN: tuple[tuple[str, str], ...] = (
    ("components", "LMP = MEC + MLC + MCC at every node, every sign +1. The files publish LMP, MLC and MCC; MEC is "
                   "their residual, one value per interval across CPNodes. MLC = -MLSF x MEC."),
    ("reference", "MEC is the price at a load-weighted reference bus: MEC is not lambda (not a system lambda) and "
                  "not a hub price."),
    ("ercot", "Never read MEC as an ERCOT system lambda: ERCOT's lambda carries no losses, while a MISO price has its own "
              "loss component against the load-weighted reference, so compare like with like."),
    ("time", "Hours are hour-ending EST all year: no DST, no repeated hour. `interval_end` in results is UTC."),
    ("settlement", "Ex-post (ELMP) prices settle; ex-ante prices are the dispatch run. Never score an ex-ante "
                   "back-cast against ex-post prices."),
    ("structure", "Day-ahead SCUC and SCED are separate stages, and real-time dispatch is one five-minute interval "
                  "with no dispatch look-ahead."),
    ("reserves", "Reserve MCPs are cumulative: Reg includes the Spin and Operating Reserve scarcity duals."),
    ("rdt", "RDT duals sit inside every node's MCC (the North/Central-South transfer limit), so congestion is not "
            "only the binding transmission constraints."),
    ("shortage", "Shortage parameters changed on 2025-09-30 (VOLL, ORDC, circuit breakers): switch sets on that date."),
    ("offers", "Offer-disclosure lag: masked cleared offers post three months late, and carry the region only."),
    ("limits", "No op names the unit that set a price, its owner, its offer, or which side of the RDT a node is on: say so "
               "rather than estimate."),
    ("terms", f"Terms code {TERMS_CODE}: MISO's terms forbid automated access, redistribution and derivative works, "
              "so nothing downloads MISO's files: a person saves them by hand and files them with `chatlmp miso import "
              "--files <folder>`. Never paste raw MISO files or rows into anything shared, and never publish a "
              "comparison of MISO's prices."),
    ("inferred-miso", "Inferred for MISO: the North/Central weight behind regional prices (from published load) and "
                      "E2's commitment; parameters mark theirs in `confidence` and `note`."),
)

# The markets plug-in's help says these for every market; only a miso.* op has to say them itself.
ALL_MARKETS: tuple[tuple[str, str], ...] = (
    ("masked", "Masked offers are never attributed to a unit or a location: no node, owner or unit type."),
    ("network", "The network is reconstructed from OpenStreetMap; the real model is CEII and must never be requested."),
    ("inferred", "Inferred inputs are marked: `provenance.inferred` on these results."),
)

STATEMENTS = (*MISO_OWN, *ALL_MARKETS)


def block(statements: tuple[tuple[str, str], ...] = STATEMENTS) -> str:
    """The statements as comment lines, for a help text's examples."""
    lines = ["  # MISO, read before using any number:"]
    lines += [f"  # - {text}" for _, text in statements]
    return "\n".join(lines)


# The statements a generic op's numbers depend on most, by key of `MISO_OWN`; help shows these first (module docstring).
_FIRST = {
    "markets.list": ("components", "time"),
    "markets.guide": ("terms", "components"),
    "markets.decompose": ("components", "reference", "time"),
    "markets.constraints": ("rdt", "shortage", "time"),
    "markets.losses": ("components", "reference"),
    "markets.sf": ("rdt", "components"),
    "markets.nodes": ("reference", "time"),
    "markets.backcast": ("settlement", "structure", "shortage"),
    "markets.params": ("shortage", "reserves"),
    "markets.mitigation": ("offers", "components"),
}


def statements_for(op: str) -> tuple[str, ...]:
    """Every statement of `MISO_OWN` for one generic op, the ones in `_FIRST` first; nothing for any other op."""
    if op not in _FIRST:
        return ()
    own = dict(MISO_OWN)
    return (*(own[k] for k in _FIRST[op]), *(text for key, text in MISO_OWN if key not in _FIRST[op]))


# Each generic op's `--market miso` command (and, where one fits, the MISO op that goes further).
NEXT_STEPS = {
    "markets.list": ("chatlmp markets list --market miso",),
    "markets.guide": ("chatlmp markets guide --market miso",),
    "markets.decompose": ("chatlmp markets decompose --market miso --limit 50",
                          "chatlmp markets decompose --market miso --interval 7 --location HUB: hour-ending 8, because "
                          "--interval counts from 0 (hour-ending minus 1); or give the UTC end (EST + 5 h)",
                          "chatlmp miso elmp-effect --day <day>: ex-post minus ex-ante on the same day",
                          "chatlmp miso rdt --day <day>: to explain a high hour, first compare its energy with "
                          "`energy_series` (the rest of the day), then split MCC into `rdt_in_mcc` and the rest"),
    "markets.constraints": ("chatlmp markets constraints --market miso: the day-ahead report only, totals per constraint; "
                            "binding_rows counts constraint-intervals (one constraint bound in one hour is one)",
                            "chatlmp miso rdt --day <day>: the RDT's duals by direction, which sit inside every MCC"),
    "markets.losses": ("chatlmp markets losses --market miso --limit 100",),
    "markets.sf": ("chatlmp markets sf --market miso",),
    "markets.nodes": ("chatlmp markets nodes --market miso --q HUB",),
    "markets.backcast": ("chatlmp markets backcast --market miso --rung E0 --days 7",),
    "markets.params": ("chatlmp markets params --market miso --prefix voll. --since 2025-09-01 --at 2025-10-01",),
}


def with_notes(example: str, statements: tuple[tuple[str, str], ...] = STATEMENTS) -> str:
    """`example` followed by the statements: what an op's last example is."""
    return f"{example}\n{block(statements)}"


__all__ = ["ALL_MARKETS", "MISO_OWN", "NEXT_STEPS", "STATEMENTS", "TERMS_CODE", "block", "statements_for",
           "with_notes"]
