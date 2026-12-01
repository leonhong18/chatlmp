"""`python -m chatlmp_market_ercot.backcast …`: the DAM back-cast from your own ERCOT public reports.

    reports                     which report families your folders hold (no paths printed)
    cache [--since D --until D] parse the 60-Day DAM Disclosure packages into the cache
    flags                       infer each resource's inclusive/exclusive AS headroom from every package
    asplan WORKBOOK             turn ERCOT's yearly AS quantities workbook (NP3-783-M) into the AS plan table
    day DATE [--hours 9-10]     re-clear one Operating Day (stored; printed as a table)
    run [--plan sample|lambda|agree|all] [--variant V] [--since D --until D]
    score [--variant V]         the scoreboard of the stored rows, written under <data>/market-ercot/backcast/

Every command reads your report files (CHATLMP_MARKET_ERCOT_REPORTS, default <data>/market-ercot/reports); one whose
files are missing says which and stops. Run `flags` before `run` for the default variant.
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import sys


def _hours(s: str | None) -> list[int]:
    if not s:
        return list(range(1, 25))
    out: list[int] = []
    for part in s.split(","):
        a, _, b = part.partition("-")
        out += list(range(int(a), int(b or a) + 1))
    if any(h < 1 or h > 24 for h in out):
        raise SystemExit("hours are hour endings 1..24")
    return sorted(set(out))


def _date(s: str | None) -> dt.date | None:
    return dt.date.fromisoformat(s) if s else None


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m chatlmp_market_ercot.backcast", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("reports")
    c = sub.add_parser("cache")
    c.add_argument("--since")
    c.add_argument("--until")
    f = sub.add_parser("flags")
    f.add_argument("--since")
    f.add_argument("--until")
    a = sub.add_parser("asplan")
    a.add_argument("workbook")
    d = sub.add_parser("day")
    d.add_argument("date")
    d.add_argument("--hours")
    d.add_argument("--variant", default=None)
    r = sub.add_parser("run")
    r.add_argument("--plan", default="sample", choices=("sample", "lambda", "agree", "all"))
    r.add_argument("--variant", default=None)
    r.add_argument("--since")
    r.add_argument("--until")
    r.add_argument("--force", action="store_true")
    s = sub.add_parser("score")
    s.add_argument("--variant", default=None)
    args = ap.parse_args(argv)

    from .. import reports
    from . import disclosure as D

    if args.cmd == "reports":
        print(json.dumps(reports.describe(), indent=1))
        return 0
    ok, why = D.available()
    if not ok and args.cmd != "asplan":
        print(why, file=sys.stderr)
        return 1
    if args.cmd == "asplan":
        from .asdemand import build_plan

        build_plan(args.workbook)
        return 0
    days = [x for x in D.operating_days() if (not args.__dict__.get("since") or x >= _date(args.since))
            and (not args.__dict__.get("until") or x <= _date(args.until))] if args.cmd in ("cache", "flags") else None
    if args.cmd == "cache":
        from chatlmp.engine import parallel as par

        from . import headroom

        list(par.pool().map(headroom._task, [x.isoformat() for x in days], chunksize=4))
        print(f"{len(days)} Operating Days cached")
        return 0
    if args.cmd == "flags":
        from . import headroom

        headroom.build(days)
        return 0
    from . import ladder, model as M

    variant = args.variant or M.DEFAULT_VARIANT
    if args.cmd == "day":
        od = dt.date.fromisoformat(args.date)
        if od not in set(D.operating_days()):
            print(f"no 60-Day DAM Disclosure package for Operating Day {od} among your report files", file=sys.stderr)
            return 1
        M.harness().run({od: _hours(args.hours)}, variant)
        rows = M.load(variant, [od])
        rows = rows[rows.he.isin(_hours(args.hours))]
        cols = ["he", "lam", "pub_lambda", "hb_busavg", "hub_range", "mcpc_REGUP", "pub_mcpc_REGUP", "mcpc_RRS",
                "pub_mcpc_RRS", "copper_mae", "status"]
        print(reports.NOTICE)
        print(f"date {od}  variant {variant}  era {D.era(od)}  flagged {M.flagged(od)}  mode copper plate")
        print(rows[[c for c in cols if c in rows]].round(3).to_string(index=False))
        return 0
    if args.cmd == "run":
        p = ladder.plan(args.plan, _date(args.since), _date(args.until))
        print(reports.NOTICE)
        print(f"plan {args.plan}: {len(p)} days, {sum(len(v) for v in p.values())} hours, variant {variant}", flush=True)
        out = M.harness().run(p, variant, force=args.force, log=lambda m: print(m, flush=True), progress=True)
        print(f"stored rows now current for the plan: {len(out)}")
        return 0
    if args.cmd == "score":
        sb, summary = ladder.scoreboard(variant)
        print(json.dumps(summary, indent=1, default=str))
        print(sb.to_markdown())
        return 0
    return 2


def run(argv: list[str] | None = None) -> int:
    """`main`, with a missing or unreadable input reported in one line instead of a traceback."""
    try:
        return main(argv)
    except (FileNotFoundError, ValueError, KeyError) as e:
        print(f"error: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(run())
