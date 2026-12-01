"""Check and read a market's parameter tables from the command line.

    python -m chatlmp_markets.params validate src/chatlmp_pjm/params            # errors and warnings; exit 1 on an error
    python -m chatlmp_markets.params at src/chatlmp_pjm/params 2026-01-09 --prefix reserves.
    python -m chatlmp_markets.params diff src/chatlmp_pjm/params 2025-12-01 2026-02-01

`--json` prints machine-readable output. Nothing is written anywhere. Where the tables carry a notice in their header
(`notice: ...`, IESO's for one), `at` and `diff` print it with the rows: first in text output, and as each row's
`notice` in JSON.
"""
from __future__ import annotations

import argparse
import json
import sys

from .reader import parse_day
from .table import ParamError, load, validate


def _param(p, notice: str | None = None) -> dict:
    out = {"key": p.key, "value": p.value, "unit": p.unit, "effective_from": p.effective_from.isoformat(),
           "effective_to": p.effective_to.isoformat() if p.effective_to else None, "doc": p.cite.doc,
           "version": p.cite.version, "section": p.cite.section, "url": p.cite.url, "confidence": p.confidence,
           "note": p.note}
    if notice:
        out["notice"] = notice
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m chatlmp_markets.params", description=__doc__.split("\n\n")[0])
    ap.add_argument("--json", action="store_true", help="machine-readable output")
    ap.add_argument("--market", default="?", help="the market id the rows belong to (default: ?)")
    sub = ap.add_subparsers(dest="cmd", required=True)
    v = sub.add_parser("validate", help="list every error and warning; exit 1 if there is an error")
    v.add_argument("source", nargs="+", help="a params directory, or CSV files")
    a = sub.add_parser("at", help="the values in force on a day")
    a.add_argument("source")
    a.add_argument("day")
    a.add_argument("--prefix", default="")
    d = sub.add_parser("diff", help="what changed between two days")
    d.add_argument("source")
    d.add_argument("before")
    d.add_argument("after")
    d.add_argument("--prefix", default="")
    args = ap.parse_args(argv)

    if args.cmd == "validate":
        src = args.source[0] if len(args.source) == 1 else args.source
        issues = validate(src, args.market)
        errors = sum(i.level == "error" for i in issues)
        if args.json:
            print(json.dumps({"errors": errors, "warnings": len(issues) - errors,
                              "issues": [i.__dict__ for i in issues]}, indent=1))
        else:
            for i in issues:
                print(i)
            print(f"{errors} error(s), {len(issues) - errors} warning(s)")
        return 1 if errors else 0

    try:
        table = load(args.source, args.market)
    except ParamError as e:
        print(e, file=sys.stderr)
        return 1
    notice = " ".join(table.notices) or None
    if args.cmd == "at":
        snap = table.snapshot(parse_day(args.day), args.prefix)
        if args.json:
            print(json.dumps({k: _param(p, notice) for k, p in snap.items()}, indent=1, default=str))
        else:
            if notice and snap:
                print(f"notice: {notice}")
            for k, p in snap.items():
                print(f"{k} = {p.value!r} {p.unit}  [{p.confidence}; {p.cite}]")
        return 0
    changes = table.diff(parse_day(args.before), parse_day(args.after), args.prefix)
    if args.json:
        print(json.dumps([{"key": c.key, "kind": c.kind, "before": c.before and _param(c.before, notice),
                           "after": c.after and _param(c.after, notice)} for c in changes], indent=1, default=str))
    else:
        if notice and changes:
            print(f"notice: {notice}")
        for c in changes:
            b = "-" if c.before is None else repr(c.before.value)
            f = "-" if c.after is None else repr(c.after.value)
            print(f"{c.kind:8} {c.key}: {b} -> {f}")
        print(f"{len(changes)} change(s)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
