"""`markets.mitigation`: run one of a market's forward what-if mitigation cases.

**For forward what-if runs only.** A replay or back-cast reads the published prices, which already carry whatever
mitigation the market applied, so no replay reaches this op: it runs only the synthetic or forward-looking cases a
market package names through `MarketData.mitigation_cases`, and it takes no day.

It lives apart from `commands/markets.py` so the op can be read beside the step it runs (`clearing/mitigation.py`).
"""
from __future__ import annotations

from typing import Any

from pydantic import Field

from chatlmp.agent.errors import AgentError
from chatlmp.agent.ops import Op, Output, register

from ..clearing.mitigation import WHAT_IF_ONLY, MitigationError
from . import common as K
from .markets import GROUP, MarketIn, _day_extra

MEMBER = "mitigation_cases()"


class MitigationIn(MarketIn):
    case: str | None = Field(None, min_length=1, max_length=128,
                             description="the what-if case (default: the market's only one; with several, name one)")


class MitigationOut(K.Out):
    market: str
    currency: str = Field(description="ISO 4217 code of every price in this result: the market's own, never converted")
    case: str
    title: str
    shape: str = Field(description="the mitigation shape: cct_two_step, three_pivotal_supplier, conduct_impact or dcpa")
    what_if_only: str = Field(description="this is a forward what-if: replays read published prices")
    reference_run: str = Field(description="the run the tests read")
    tests: list[dict] = Field(description="each test: the subject (a constraint or an offer), its kind, whether it "
                                          "passed, the reasons and the numbers it read")
    mitigated: list[dict] = Field(description="the offers mitigated: the rule that rewrote each and why")
    offers_changed: list[str] = Field(description="the offers whose curves changed")
    prices: dict[str, dict] = Field(description="per node, per MWh in `currency`: `tested`, the LMP of the run the tests "
                                                "read (`reference_run`; as offered for conduct-impact and the pivotal-"
                                                "supplier test), and `final`, the re-clear's on the mitigated offers. "
                                                "`reference` is `tested` under its earlier name (deprecated): it is not "
                                                "the price at reference levels")
    state: dict = Field(description="what carries to the next interval of the hour: non-competitive rows, mitigated "
                                    "offers")
    cases: list[str] = Field(description="every what-if case the market offers")


def _cases(m, d) -> dict[str, Any]:
    try:
        got = d.mitigation_cases()
    except Exception as e:
        raise AgentError("unavailable", f"market {m.id!r}: its mitigation_cases() failed: {type(e).__name__}: {e}",
                         "report it against the market's package") from None
    if not got:
        raise K.refuse(m, "what-if mitigation cases", MEMBER, WHAT_IF_ONLY)
    return dict(got)


def run_mitigation(inp: MitigationIn, ctx) -> dict:
    m = K.market(inp.market)
    d = K.data(m)
    cases = _cases(m, d)
    names = sorted(cases)
    if inp.case is None and len(cases) > 1:
        raise AgentError("invalid_input", f"market {m.id!r} has several what-if cases: name one",
                         f"--case with one of {', '.join(names)}", {"cases": names})
    key = inp.case if inp.case is not None else names[0]
    if key not in cases:
        raise AgentError("not_found", f"market {m.id!r} has no what-if case {key!r}",
                         f"its cases: {', '.join(names)} (--case)", {"cases": names})
    c = cases[key]
    try:
        res = c.step.run(c.problem)
    except MitigationError as e:
        raise AgentError("unavailable", f"market {m.id!r}, case {key!r}: {e}",
                         "the market's package supplies this step's data") from None
    s = res.summary()
    out = {"market": m.id, "currency": K.market_currency(m), "case": key, "title": c.title, "shape": s["shape"], "what_if_only": s["notice"],
           "reference_run": s["reference_run"], "tests": s["tests"], "mitigated": s["mitigated"],
           "offers_changed": s["offers_changed"], "prices": res.prices(), "state": s["state"], "cases": names}
    out = K.rounded(K.plain(out))
    out["provenance"] = K.provenance(ctx, m, {"case": key, "what_if": True}, K.terms_codes(d, what="mitigation_cases"),
                                     reads=("mitigation_cases",),
                                     inferred=["the whole result: a forward what-if on the package's own case, not a "
                                               "published outcome"])
    return K.plain(out)


register(K.MarketOp("markets.mitigation", "Run a market's forward what-if of its market-power mitigation step: the tests per "
            "constraint or offer, the offers rewritten, prices before and after. For forward what-if runs only; "
            "replays read published prices, so this op takes no day and never replays one. " + K.ALL_NOTES,
            MitigationIn, run_mitigation, output=MitigationOut, group=GROUP, side_effects=False,
            hash_extra=lambda inp: _day_extra(inp, "mitigation_cases", "terms"),
            examples=["chatlmp markets mitigation --market pjm", "chatlmp markets mitigation --market spp --case fca"],
            next=["chatlmp markets constraints --market <id>  (published shadow prices, for what actually happened)",
                  "chatlmp markets params --market <id>  (the thresholds in force)"]))
