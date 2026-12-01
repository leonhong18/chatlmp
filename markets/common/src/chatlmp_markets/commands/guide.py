"""`markets.guide`: what an agent needs to read one market, printed where it can be read without the repository.

Agents cut output with `head -c`, so what is specific to the thing asked about comes first:

- `markets guide --market <id>`: that market's own brief (built from the same records the ops read: its currency, components
  and their signs, each area's reference, its time base, its offer-disclosure lag, its sources' terms codes, what is inferred,
  and the standing limits on masked offers and the network), then the package's own guide, then the shared method;
- `markets guide`: the shared method, and what is loaded;
- `markets guide --authoring`: the part for whoever writes a market package, which an agent reading results never needs
  (`AUTHOR_SECTIONS` of `docs/guide/markets.md`).

**How a package ships its guide.** A package's guide is `docs/guide/<id>.md` (an id's `_` may be written as `-`), and
`package_guide` finds it beside the plug-in's top-level module, so the CLI prints it from an installed wheel, given one line
in the package's `pyproject.toml`:

    [tool.hatch.build.targets.wheel.force-include]
    "docs/guide/pjm.md" = "chatlmp_pjm/docs/guide/pjm.md"

From a checkout the same file is found at the repository's root, so `uv run` works with or without the line. Nothing here is
invented: a market whose package does not state a value says so.
"""
from __future__ import annotations

import importlib
import re
from pathlib import Path
from typing import Any

from pydantic import Field

from chatlmp import brand, plugins
from chatlmp.agent.errors import AgentError
from chatlmp.agent.ops import Input, register

from .. import registry
from . import common as K
from .markets import GROUP, _day_extra

C = brand.COMMAND
PACKAGE_GUIDE = Path(__file__).resolve().parents[1] / "docs" / "guide" / "markets.md"  # as the wheel carries it
SOURCE_GUIDE = Path(__file__).resolve().parents[3] / "docs" / "guide" / "markets.md"   # in a checkout
# The sections of the shared guide that only someone writing a package needs: `--authoring` prints them, nothing else does.
AUTHOR_SECTIONS = ("How a market plugs in", "How a package ships its guide", "Where each module is", "Hardening")
_HEADING = re.compile(r"(?m)^## (.+)$")


def guide_path() -> Path:
    for p in (PACKAGE_GUIDE, SOURCE_GUIDE):
        if p.is_file():
            return p
    raise AgentError("unavailable", "the markets guide is not installed with this package",
                     "reinstall chatlmp-markets (its wheel carries docs/guide/markets.md), or read the op help: "
                     "`chatlmp markets decompose --help`")


def split_guide(text: str) -> tuple[str, str]:
    """(what an agent reading results needs, what only a package's author needs), each in the guide's own order."""
    marks = list(_HEADING.finditer(text))
    if not marks:
        return text, ""
    reader, author = [text[: marks[0].start()]], []
    for i, m in enumerate(marks):
        body = text[m.start(): marks[i + 1].start() if i + 1 < len(marks) else len(text)]
        (author if m[1].strip() in AUTHOR_SECTIONS else reader).append(body)
    return "".join(reader).rstrip() + "\n", "".join(author).rstrip() + "\n"


def package_guide(plugin: str | None, subject_id: str) -> Path | None:
    """The package's own guide (module docstring), or None when its package ships none. Never raises: a package that cannot
    be found costs the guide, not the brief."""
    try:
        p = next(x for x in plugins.loaded() if x.name == plugin)
        top = importlib.import_module(p.module.split(".")[0])
        here = Path(top.__file__).resolve().parent
    except Exception:  # noqa: BLE001 - see the docstring
        return None
    names = dict.fromkeys((f"{subject_id}.md", f"{subject_id.replace('_', '-')}.md"))
    # the wheel's layout, then a flat checkout's (the package folder at the repository's root), then a src-layout one's
    roots = list(dict.fromkeys([here, *here.parents[:2]]))
    return next((r / "docs" / "guide" / n for r in roots for n in names if (r / "docs" / "guide" / n).is_file()), None)


class GuideIn(Input):
    market: str | None = Field(None, max_length=64, description="this market's own brief and its package's guide, first: "
                                                                "components and signs, currency, references, time base, "
                                                                "disclosure lag, terms")
    authoring: bool = Field(False, description="the part for whoever writes a market package instead: how a package plugs "
                                               "in, the module map, hardening")


class GuideOut(K.Out):
    market: dict | None = Field(None, description="with --market, what is true of this market: synthetic (why its archive is "
                                                  "invented test data, or null), currency, components and their signs, references, "
                                                  "time base, offer disclosure, terms codes, inferred, masked, network, "
                                                  "statements (each once) and notes (per op)")
    guide: str | None = Field(None, description="the market's package guide (Markdown), or null when its package ships none")
    loaded: dict | None = Field(None, description="with no --market: the market ids this machine has loaded")
    text: str = Field(description="the shared method (Markdown); with --authoring, the plug-in author's part instead")


def _op_notes(m) -> dict[str, list[str]]:
    """Everything this market's package says about each generic op (`MarketData.notes`), in full."""
    from chatlmp.agent.ops import registry as ops

    found = ((n, K.market_notes(m.id, n)) for n, op in ops().items() if isinstance(op, K.MarketOp))
    return {n: lines for n, lines in found if lines}


def brief(m, d) -> dict[str, Any]:
    disclosure = None
    try:
        disclosure = d.offer_disclosure()
    except AgentError:
        pass
    terms: list[str] = []
    try:
        terms = K.terms_codes(d)
    except AgentError:
        pass
    code = K.market_currency(m)
    notes = _op_notes(m)
    return {"id": m.id, "synthetic": K.synthetic_state(m, "prices")[1],
            "currency": {"code": code, "key": m.currency_key,
                         "note": f"every price and money figure of this market is in {code}; nothing is converted"},
            "components": [{"id": c.id, "sources": dict(c.source_names), "sign": dict(c.sign)} for c in m.components],
            "references": [{"area": a.id, "energy_name": a.energy_name,
                            "day_ahead": {"kind": a.reference_da.kind, "bus": a.reference_da.bus,
                                          "weights": a.reference_da.weights},
                            "real_time": {"kind": a.reference_rt.kind, "bus": a.reference_rt.bus,
                                          "weights": a.reference_rt.weights}} for a in m.areas],
            "time_base": {"canonical": "UTC interval ends", "source_base": m.time_base, "display": m.display_tz,
                          "display_label": K.tz_label(m.display_tz)},
            "offer_disclosure": dict(disclosure) if disclosure else
            {"lag": None, "note": "this market's package does not state its offer-disclosure lag "
                                  "(MarketData.offer_disclosure): do not assume one"},
            "terms": terms or {"note": "this market's package states no terms codes (MarketData.terms): do not assume "
                                       "what its data may be used for; its own guide says under which terms you "
                                       "download its files"},
            "inferred": K.NOTE["inferred"], "masked": K.NOTE["masked"], "network": K.NOTE["network"],
            "statements": list(dict.fromkeys(x for lines in notes.values() for x in lines)),
            "notes": notes}


def _guide_text(inp: GuideIn) -> str:
    reader, author = split_guide(guide_path().read_text(encoding="utf-8"))
    return author if inp.authoring else reader


def _no_guide(market_id: str) -> str:
    return (f"this market's package ships no guide of its own, so its brief in this result is all it states (a package ships "
            f"one as `docs/guide/{market_id}.md`: `{C} markets guide --authoring`)")


def _loaded() -> dict:
    return {"markets": registry.ids()}


def _refuse_mixed(inp: GuideIn) -> None:
    if inp.authoring and inp.market:
        raise AgentError("invalid_input", "give one of --market or --authoring",
                         f"`{C} markets guide --market <id>` or `{C} markets guide --authoring`")


def run_guide(inp: GuideIn, ctx) -> dict:
    _refuse_mixed(inp)
    out: dict[str, Any] = {"market": None, "guide": None, "loaded": None}
    read: dict[str, Any] = {"guide": guide_path().name}
    terms: list[str] = []
    subject = None
    pkg = None
    if inp.market is not None:
        subject = K.market(inp.market)
        out["market"] = K.plain(brief(subject, K.data(subject)))
        terms = list(out["market"]["terms"]) if isinstance(out["market"]["terms"], list) else []
        pkg = package_guide(registry.owners().get(subject.id), subject.id)
    else:
        out["loaded"] = _loaded()
    if subject is not None:
        out["notes"] = [] if pkg is not None else [_no_guide(subject.id)]
        out["guide"] = pkg.read_text(encoding="utf-8") if pkg is not None else None
        read["package_guide"] = pkg.name if pkg is not None else None
    out["text"] = _guide_text(inp)
    # the guide and the brief are real, cited statements, so the result is never marked: the brief's own `synthetic` says
    # whether the subject's archive is invented (docs/guide/markets.md, "What the agent must always keep in mind")
    out["provenance"] = K.provenance(ctx, subject, read, terms, reads=())
    return K.plain(out)


def _guide_extra(inp: GuideIn) -> dict:
    _refuse_mixed(inp)
    out: dict[str, Any] = {"guide": K.file_stamp(guide_path())}
    if inp.market is not None:
        m = K.market(inp.market)
        out.update(_day_extra(inp, "terms"), disclosure=K.plain(K.data(m).offer_disclosure()),
                   brief_synthetic=K.synthetic_state(m, "prices"),
                   package_guide=K.file_stamp(package_guide(registry.owners().get(m.id), m.id)))
    else:
        out["loaded"] = _loaded()
    return out


register(K.MarketOp("markets.guide", "What to read before using a market. `--market <id>` prints that market's own facts first "
            "(components and their signs, references, time base, offer-disclosure lag, terms codes), then its package's guide, "
            "then the shared method. Without it, the shared method and the ids loaded. "
            "`--authoring` is the separate part for whoever writes a package. " + K.ALL_NOTES,
            GuideIn, run_guide, output=GuideOut, group=GROUP, side_effects=False, hash_extra=_guide_extra,
            examples=["chatlmp markets guide", "chatlmp markets guide --market pjm", "chatlmp markets guide --authoring"],
            next=["chatlmp markets list", "chatlmp markets decompose --market <id>", "chatlmp markets params --market <id>"]))

__all__ = ["AUTHOR_SECTIONS", "brief", "guide_path", "package_guide", "split_guide"]
