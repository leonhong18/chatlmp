"""Where a market's verification lives, and the one line every market's case notice quotes from it.

`markets verify` writes `<data>/markets/verification/<market>.json`: outside every release asset, so fetching an asset
again (which replaces its folder) keeps it. A release may also pack a publishable `verification.json` in the asset
folder; `read_verification` prefers the user's own, then the asset's. Every market package's case provider calls
`verification_line`, so the notices word the line one way. A line quoting the user's own run says so, with its date,
its hour and the inputs it read (`own_run`), so it is never read as the published verification.
"""
from __future__ import annotations

import json
from pathlib import Path

# how an input of a verification document is named in a notice
INPUT_NAMES = {"eia860": "EIA-860", "eia861": "EIA-861", "eia930": "EIA-930", "counties": "Census counties",
               "population": "Census population", "pudl_form1": "FERC Form 1 ratings", "network_checks": "N1-N4 report"}


def verification_dir() -> Path:
    """`<data>/markets/verification`, read when called (a test's sandbox applies)."""
    from chatlmp import config

    return Path(config.DATA) / "markets" / "verification"


def verification_path(market: str, local: bool = False) -> Path:
    """Where `markets verify` writes `market`'s document (`<market>-local.json` once it holds a P1 result)."""
    return verification_dir() / (f"{market}-local.json" if local else f"{market}.json")


def read_verification(market: str, asset_dir: str | Path | None = None) -> dict | None:
    """The market's verification: the user's own run (`verification_path`), else the one packed in the release asset
    (`asset_dir/verification.json`), else None. An unreadable file counts as absent."""
    return _read(market, asset_dir)[0]


def _read(market: str, asset_dir: str | Path | None) -> tuple[dict | None, bool]:
    """(the document `read_verification` gives, whether it is the user's own run)."""
    own = verification_path(market)
    for p in (own, Path(asset_dir) / "verification.json" if asset_dir else None):
        if p is None or not p.is_file():
            continue
        try:
            doc = json.loads(p.read_text())
        except (OSError, ValueError):
            continue
        if isinstance(doc, dict) and doc.get("market") in (None, market):
            return doc, p == own
    return None, False


def own_run(doc: dict) -> str:
    """How a notice names the user's own run: its date, hour and inputs, and that it is not the published one."""
    built = str(doc.get("built") or "")[:10] or "an unrecorded date"
    hour = doc.get("hour")
    inputs = doc.get("inputs") if isinstance(doc.get("inputs"), dict) else {}
    read = [name for k, name in INPUT_NAMES.items() if k in inputs] + [k for k in inputs if k not in INPUT_NAMES]
    lacks = [INPUT_NAMES[k] for k in ("pudl_form1", "network_checks") if k not in inputs] if read else []
    parts = [f"hour {hour}" if hour else "no hour", "inputs: " + (", ".join(read) if read else "not recorded")]
    if lacks:
        parts.append("without " + " or ".join(lacks))
    return f"your own local run of {built} ({'; '.join(parts)}), not the published verification"


def verification_line(market: str, asset_dir: str | Path | None = None) -> str:
    """The line a case notice quotes: the label, what blocks it, and what the label means and does not mean; or that
    the market was not measured. A line from the user's own run names it (`own_run`)."""
    doc, own = _read(market, asset_dir)
    if doc is None:
        return "Verification: not measured."
    summary = doc.get("summary")
    if not summary:
        lab = doc.get("labels") or {}
        if not lab.get("label"):
            return "Verification: see verification.json."
        blocking = lab.get("blocking") or []
        summary = lab["label"] + (f" (blocking: {', '.join(blocking)})" if blocking else "")
        if doc.get("label_meaning"):
            summary += f". {doc['label_meaning']}"
    head = f"Verification, from {own_run(doc)}:" if own else "Verification:"
    return f"{head} {str(summary).rstrip('.')}."


__all__ = ["verification_dir", "verification_path", "read_verification", "verification_line", "own_run"]
