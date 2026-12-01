"""What MISO's ops share: the window of days, refusals with the reason, the vintage of what was read, the provenance."""
from __future__ import annotations

import datetime as dt
from typing import Any

from chatlmp.agent.errors import AgentError
from chatlmp_markets.commands import common as K

from ..backcast.data import MARKET_ID, MisoData
from ..data._meta import TERMS_CODE

CMD = "chatlmp"
INBOX = (f"download the reports yourself in a browser from MISO's public site, under its terms, then `{CMD} miso import "
         "--files <folder>` checks and files them (MISO's terms forbid automated access: nothing downloads MISO's files)")
LIST = f"`{CMD} markets backcast --market miso --rung E0` lists the days without data"


def market():
    return K.market(MARKET_ID)


def data() -> MisoData:
    return K.data(market())  # type: ignore[return-value]


def currency(day: dt.date) -> str:
    """The code a result's money is in on `day`. Nothing is converted."""
    return K.market_currency(market(), day)


def no_archive(d: MisoData, what: str) -> AgentError:
    from ..backcast.ladder import SCORING_SOURCE

    why = d.no_data_reason("prices", source=SCORING_SOURCE)
    return AgentError("unavailable", f"market 'miso' has no {what} yet: {why}",
                      f"{INBOX}; {LIST}", {"market": MARKET_ID, "archive": str(d.root())})


def no_file(d: MisoData, product: str, day: dt.date, why: str = "") -> AgentError:
    return AgentError("unavailable", f"market 'miso' has no {product} file for {day}{': ' + why if why else ''}",
                      f"file it: {INBOX}; {LIST}",
                      {"market": MARKET_ID, "product": product, "day": day.isoformat(), "archive": str(d.root())})


def window(d: MisoData, what: str, day: dt.date | None, days: int, prefer=None) -> list[dt.date]:
    """The price days the op covers: `days` of them, ending at `day` (default: the last day with prices, or the last
    such day `prefer` accepts). Refused when there is no archive, or `day` has no prices."""
    have = sorted(d.price_days())
    if not have:
        raise no_archive(d, what)
    if day is None and prefer is not None:
        day = next((x for x in reversed(have) if prefer(x)), None)
    end = K.price_day(market(), d, day)
    return [x for x in have if x <= end][-days:]


def try_window(d: MisoData, day: dt.date | None, days: int, prefer=None) -> list[dt.date]:
    """`window` for `hash_extra`, which must not refuse: the op itself refuses with the reason."""
    try:
        return window(d, "", day, days, prefer)
    except AgentError:
        return []


def _vintage(d: MisoData, what: str, day: dt.date) -> Any:
    try:
        return d.vintage(what, day)
    except Exception as e:  # noqa: BLE001 - a hash must not refuse: the op itself reports the unreadable file
        return {"unreadable": type(e).__name__}


def stamp(d: MisoData, what: list[str], days: list[dt.date], extra: dict | None = None) -> dict:
    """`hash_extra` of a window op: the market's definition, the days resolved, and every file vintage read."""
    m = market()
    out: dict[str, Any] = {"market": K.market_stamp(m), "params": K.file_stamp(d.params_dir()),
                           "days": [x.isoformat() for x in days], "synthetic": K.synthetic_state(m, "data"),
                           "vintages": {w: {x.isoformat(): _vintage(d, w, x) for x in days} for w in what}}
    return {**out, **(extra or {})}


def job_provenance(what: dict, inferred: list[str], sources: list[str]) -> dict:
    """The `_prov` of a job's result: merged into the provenance block by the core (`ops.provenance`). The engine's mark
    decides `synthetic` and `basis`, and its `ReadFirstOp` wrapper leads the result with the warning. Every MISO file is
    under one set of terms (`data._meta.TERMS_CODE`), whatever `sources` it read."""
    from chatlmp_markets import registry

    del sources
    m = market()
    state = K.synthetic_state(m, "data")
    return K.plain({"market": {"id": m.id, "plugin": registry.owners().get(m.id), "title": m.title}, "read": what,
                    "inferred": inferred, "terms": [TERMS_CODE],
                    **K.synthetic_fields(state), "basis": K.basis_of(inferred, state[0])})


__all__ = ["CMD", "INBOX", "LIST", "currency", "data", "job_provenance", "market", "no_archive", "no_file", "stamp",
           "try_window", "window"]
