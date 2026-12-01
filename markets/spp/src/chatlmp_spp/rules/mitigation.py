"""SPP's market power mitigation: conduct and impact, applied inside the pricing solution. Forward simulation only.

Sources: IMP Rev 121 §8.2.2 (conduct and impact), §8.2.2.3(2) (conduct thresholds: +17.5% inside a Frequently
Constrained Area, +25% outside, for offers of $25/MWh or more), §8.2.2.7 (local market power: FCA, Resource-to-Load
Distribution factor at or below -5%, a binding Reserve Zone, a Local Reliability Issue commitment), §8.2.2.9 (impact
test per BAA: an LMP or MCP rise of $25 or a make-whole rise of $25), §8.2.4 (virtual divergence); Tariff Attachment
AE §3.3.1 (mitigation in the pricing solution).

A historical replay cannot reproduce mitigation: the Mitigated Energy Offers are confidential. Its effect is small
(applied in under 0.75% of cases in 2025, `obs.mitigation_frequency_max`).

What the shared engine must provide (feature F15): a mitigation step on a pass (`Pass.mitigation`), which re-solves
the pricing run with mitigated offers and compares prices (the impact test), and the network sensitivities behind the
local-market-power screen (F14). Implemented: the conduct test. Stubs: the local-market-power screen and the impact
test.
"""
from __future__ import annotations

from ..tables import Reader
from . import NotYetSupported

STEP = "spp.mitigation.conduct_impact"  # the Pass.mitigation name of the DA Market and RTBM passes


def applies_in(r: Reader) -> str:
    """Which solution mitigation runs in (`mitigation.applied_in`: pricing_solution)."""
    if r.text("mitigation.framework") != "conduct_and_impact":
        raise ValueError(f"spp tables on {r.day}: mitigation.framework is {r.value('mitigation.framework')!r}")
    return r.text("mitigation.applied_in")


def conduct_fails(r: Reader, offer: float, reference: float, *, in_fca: bool) -> bool:
    """The conduct test on one energy-offer price against its Mitigated Energy Offer."""
    if offer < r.number("mitigation.min_offer_price_tested"):
        return False
    pct = r.number("mitigation.conduct_threshold_fca_pct" if in_fca else "mitigation.conduct_threshold_other_pct")
    return offer > reference * (1 + pct / 100.0)


def local_market_power(*_, **__):
    raise NotYetSupported("mitigation.local_market_power",
                          "Resource-to-Load Distribution factors on binding constraints (network inference, F14) "
                          "and located supply, which SPP's masked offers do not give")


def impact_test(*_, **__):
    raise NotYetSupported("mitigation.impact_test",
                          "the engine's mitigation step: re-solving the pricing run with mitigated offers per BAA "
                          "(chatlmp-markets' runs, feature F15)")


__all__ = ["STEP", "applies_in", "conduct_fails", "impact_test", "local_market_power"]
