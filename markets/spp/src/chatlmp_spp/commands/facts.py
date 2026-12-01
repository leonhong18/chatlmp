"""SPP's own statements for an agent: what every market must state, in SPP's values, and what is particular to SPP.

One list, so the op help, MCP tool descriptions, `spp areas`' `must_know` output and the notes on the generic `markets.*` ops
(`OP_NOTES`, through `SppData.notes`) say the same thing. `docs/guide/spp.md`
states the same facts in prose; `tests/test_spp_docs.py` asserts each statement is in the guide and in every `spp.*` op's
help. Change a fact here and in the guide together. What is true of every market (masked offers, terms codes, the
reconstructed network, what `provenance.inferred` means) is not restated here: `commands/spp.py` takes those sentences from
the shared notes. This module imports nothing: op modules read it at registration.
"""
from __future__ import annotations

# (key, statement). The key names the statement in the documentation test.
FACTS: tuple[tuple[str, str], ...] = (
    ("components", "Price components and signs: LMP = MEC + MLC + MCC, each added as published, none flipped. Marginal "
                   "losses are in the price, unlike ERCOT, so an uncongested SPP system still has nodal spread: read the "
                   "published MLC and MCC, never LMP minus MEC. ERCOT's energy component is a system lambda with no loss "
                   "component, so an SPP MEC and an ERCOT lambda are not the same quantity."),
    ("reference", "Reference: a distributed-load reference per balancing area (a weight set), not one bus. SPP does not "
                  "publish the weights, so any use of them is inferred, even when a result's `provenance.basis` is "
                  "`published`."),
    ("two_areas", "Two balancing areas, two MECs: East (BA code SWPP, shown as SPP in files) and West (SWPW) since "
                  "2026-04-01, each with its own energy price. Never quote \"the SPP price\" without the area."),
    ("time_base", "Time base: use the GMT columns (GMTIntervalEnd, GMTHourEnd); the CPT columns are for display only. "
                  "Every interval end here is UTC."),
    ("offer_lag", "Offer-disclosure lag: masked offers post 90 days after the operating day (a rule, not a date)."),
    ("offer_files", "SPP's released offers carry only a masked code and a curve: no unit, company, location, limits, "
                    "start-up costs or commitment."),
    ("vrl", "Shadow prices: real-time shadow prices are often the $1,500/MW VRL, a relaxation price, not a redispatch "
            "cost (in 2025, 54.2 percent of RT intervals had a breached constraint: SPP MMU, 2025 State of the Market)."),
    ("m2m", "Market-to-market flowgates price at MISO's shadow price, an external price, not SPP's redispatch cost."),
    ("terms", "Terms for SPP (`chatlmp markets params --market spp --prefix data.terms.`): non-commercial use with "
              "citation is allowed; commercial use needs SPP's written permission. Cite SPP: every `spp.*` and "
              "`markets.*` result on SPP carries the citation at its top level (`credit`, which table output shows), "
              "and a result read from your SPP files carries it again in `provenance.credit` (`spp.*`) or as the last "
              "market note (`markets.*`)."),
    ("inferred", "Inferred inputs: commitment, resource limits, load-distribution weights and Reserve Zone minimums are "
                 "inferred, and DC-tie limits rest on a nominal split. On a `spp.*` result, `provenance.inferred` also "
                 "lists its medium- or low-confidence parameters."),
    ("portal", "Your files: you download SPP's files yourself and `chatlmp spp import` copies them in; the portal holds "
               "history from 2013, so a missing day is a gap in your files, not lost data."),
    ("scope", "Scope: Markets+ is a different market with a different tariff, not this one. The WEIS imbalance market "
              "ended 2026-03-31; its data is archive only."),
    ("transfer", "East-West transfer is 310 MW today (Miles City and Stegall); Sidney is out of the market, and whether "
                 "it flowed is what your DC-tie files say."),
)

FACT = dict(FACTS)

# What each generic `markets.*` op states about SPP (`SppData.notes`), most important first: its help shows them up to the
# engine's budget and points at `markets guide --market spp` for the rest; its result carries them all.
OP_NOTES: dict[str, tuple[str, ...]] = {
    "markets.list": ("two_areas", "scope"),
    "markets.decompose": ("two_areas", "components", "time_base", "reference"),
    "markets.constraints": ("vrl", "m2m"),
    "markets.losses": ("components",),
    "markets.sf": ("vrl", "m2m"),
    "markets.backcast": ("two_areas", "offer_files", "offer_lag"),
    "markets.params": ("transfer", "two_areas"),
}
# The generic ops that read your SPP files or SPP's documents: each result ends with SPP's citation (`files.CREDIT`).
CITED = frozenset({"markets.list", "markets.decompose", "markets.constraints", "markets.losses", "markets.sf",
                   "markets.backcast", "markets.nodes", "markets.params"})
CREDIT_NOTE = ("Source: Southwest Power Pool (SPP), Integrated Marketplace portal (portal.spp.org); cite SPP wherever "
               "this result is shown.")
# E2's plate takes each area's demand and fixed interchange from the published clearing row, so its cleared generation is
# published demand plus net interchange whatever the commitment: its error measures the published balance and the
# modelled DC-tie flow, never the commitment. The hour model's `balance_metrics` names it, so `markets backcast` scores it
# as `balance:generation:<area>`. Short: help budget.
BALANCE_NOTE = ("E2 balance:generation:<area> is a balance check (published demand plus interchange), not a test of the "
                "inferred commitment.")
# A statement true of one generic op only, so not one of `FACTS` (those are on every `spp.*` op's help and in the guide).
OP_EXTRA: dict[str, tuple[str, ...]] = {
    "markets.backcast": ("E0 and E1 hour classes here cannot see VRL prices; `chatlmp_spp.backcast.run.scoreboard` marks them.",
                         BALANCE_NOTE),
    "markets.constraints": ("`penalty_priced_rows` counts penalty bands only; market-to-market rows (`m2m_rows`) are MISO's "
                            "shadow price, not a penalty. `binding_rows` counts rows, `total` constraints; no hour shown.",),
    "markets.decompose": ("A high hour: `--interval <end> --location <id>` gives its MEC, MLC and MCC. `markets constraints` "
                          "lists that day's constraints but not which bound in that hour; that link is inferred.",),
}
OP_NEXT: dict[str, tuple[str, ...]] = {
    "markets.decompose": ("chatlmp spp areas --day 2026-11-07  # both balancing areas and each one's energy price",
                          "chatlmp markets constraints --market spp --day 2026-11-07  # the day's binding constraints, the "
                          "VRL-priced ones flagged",),
    "markets.constraints": ("chatlmp markets constraints --market spp --source rtbm_lmp_by_location  # real time, where the "
                            "VRL-priced rows are",
                            "chatlmp markets sf --market spp --day 2026-11-07  # shift factors: a constraint's part of a "
                            "location's MCC is shift factor times shadow price",),
    "markets.params": ("chatlmp spp dc-ties --catalogue  # the West DC Ties these limits apply to",),
    "markets.backcast": ("chatlmp markets backcast --market spp --rung E0 --source rtbm_lmp_by_bus  # any of the four price sources",),
}


def help_block() -> str:
    """The statements as one help block, plain text: argparse's `description` and the MCP tool description take it."""
    return "\n".join(f"- {text}" for _, text in FACTS)


def statements() -> list[str]:
    return [text for _, text in FACTS]


def notes_for(op: str) -> list[str]:
    """What generic op `op` states about SPP: `markets.guide` every statement, any other its `OP_EXTRA` (what only this op
    needs, first, so its help keeps it within the engine's budget), its row of `OP_NOTES` and, last, SPP's citation
    (`CREDIT_NOTE`) on every op in `CITED`."""
    if op == "markets.guide":
        return statements()
    return [*OP_EXTRA.get(op, ()), *(FACT[k] for k in OP_NOTES.get(op, ())), *((CREDIT_NOTE,) if op in CITED else ())]
