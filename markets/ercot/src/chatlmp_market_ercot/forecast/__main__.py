"""`python -m chatlmp_market_ercot.forecast …`: the day-ahead forecast from your own ERCOT public reports.

    build                       your report files into the forecast tables (<data>/market-ercot/forecast/tables)
    backtest [--no-gas]         every method's as-of backtest and the scoreboard (<data>/market-ercot/forecast/)
    day [DATE] [--no-gas]       one Operating Day's forecast (default: the day after your last DAM day)
    constraints                 the constraint layer's backtest (layer B against persistence), from your NP4-191-CD
                                history (<data>/market-ercot/forecast/constraints-board.json)
    constraints-day [DATE]      layer B's forecast of the pairs that bind on one Operating Day (default: the next)
    physical [--since D --until D] [--case DIR]
                                the day-ahead physical simulation on the public ercot-osm case, scored against the
                                published DAM and the price methods on the same hours (needs a built case)

Run `build` first: every other command reads its tables.
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import sys
from pathlib import Path


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m chatlmp_market_ercot.forecast", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("build")
    b = sub.add_parser("backtest")
    b.add_argument("--no-gas", action="store_true", help="leave Henry Hub out even when you have EIA's file")
    d = sub.add_parser("day")
    d.add_argument("date", nargs="?", help="YYYY-MM-DD (default: the day after your last DAM day)")
    d.add_argument("--no-gas", action="store_true")
    d.add_argument("--series", default="SYSTEM_LAMBDA,HB_NORTH,HB_HOUSTON,HB_WEST")
    sub.add_parser("constraints")
    cd = sub.add_parser("constraints-day")
    cd.add_argument("date", nargs="?", help="YYYY-MM-DD (default: the day after your last NP4-191-CD day)")
    p = sub.add_parser("physical")
    p.add_argument("--since")
    p.add_argument("--until")
    p.add_argument("--case", default=None, help="the ercot-osm case folder (default: the installed asset's, else the "
                                                "local build in <data>/market-ercot)")
    p.add_argument("--no-gas", action="store_true")
    args = ap.parse_args(argv)
    from .. import reports
    from . import board, tables

    if args.cmd == "build":
        print(reports.NOTICE)
        print(json.dumps(tables.build(), indent=1, default=str))
        return 0
    ok, why = tables.available()
    if not ok:
        print(why, file=sys.stderr)
        return 1
    gas = not getattr(args, "no_gas", False)
    if args.cmd == "constraints":
        from . import layerb

        out = layerb.run()
        a = out["binding"]["regimes"]["all"]
        print(json.dumps({"notice": out["notice"], "panel": out["panel"], "window": out["window"],
                          "layer_b": a["layer_b"], "persistence": a["persistence"],
                          "at_persistence_precision": out["binding"]["rank"]["layer_b_at_persistence_precision"],
                          "brier": out["binding"]["brier"],
                          "shadow_price_mae": {k: v["mae"] for k, v in out["shadow_price"]["regimes"]["all"].items()}},
                         indent=1, default=str))
        return 0
    if args.cmd == "constraints-day":
        from . import layerb

        rows = layerb.forecast(dt.date.fromisoformat(args.date) if args.date else None)
        print(json.dumps({"notice": reports.NOTICE, "pairs": rows}, indent=1))
        print(f"{len(rows)} pair-hours forecast to bind", file=sys.stderr)
        return 0
    if args.cmd == "physical":
        from ..case import ErcotPublicProvider, default_dir
        from . import physical

        case_dir = Path(args.case) if args.case else default_dir()
        ok, why = ErcotPublicProvider(case_dir).available()
        if not ok:
            print(why, file=sys.stderr)
            return 1
        wind = [reports.posted(x.name) for x in reports.files("wind")]
        first = min((w for w in wind if w), default=None)
        if first is None:
            print("no wind forecast files (NP4-732-CD or NP4-742-CD) among your report files", file=sys.stderr)
            return 1
        m = tables.load_market(gas)
        since = dt.date.fromisoformat(args.since) if args.since else dt.date.fromisoformat(first[:10]) + dt.timedelta(1)
        until = dt.date.fromisoformat(args.until) if args.until else dt.date.fromisoformat(str(m.days[-2]))
        days = [since + dt.timedelta(days=k) for k in range((until - since).days + 1)]
        if not days:
            raise ValueError(f"no day to simulate: from {since} (the day after your first wind forecast file, or "
                             f"--since) to {until} (your last DAM day but one, or --until) is empty; give --since and "
                             "--until inside the days your wind, solar and DAM price files cover")
        rows = physical.run(days, case_dir, log=lambda s: print(s, flush=True))
        if not len(rows):
            raise ValueError(f"no day could be simulated from {since} to {until}: check that your wind and solar "
                             "forecast files (NP4-732-CD or NP4-742-CD, NP4-737-CD or NP4-745-CD) cover those days")
        print(json.dumps(physical.write_score(rows, gas), indent=1, default=str))
        return 0
    if args.cmd == "backtest":
        out = board.write(gas)
        print(reports.NOTICE)
        for w, bd in out.items():
            for s in (bd.get("series", []) if isinstance(bd, dict) else []):
                if s["id"] in ("SYSTEM_LAMBDA", "HB_NORTH", "HB_HOUSTON", "HB_WEST-HB_NORTH"):
                    st = s["regimes"]["all"]
                    print(w, s["id"], s["hours"], {k: round(v["mae"], 2) for k, v in st.items() if v["mae"] is not None})
        return 0
    fc = board.forecast(args.date, gas)
    print(fc["notice"])
    print(f"target {fc['target']}  gas {fc['gas']}  load forecast {fc['load_forecast']}")
    for s in args.series.split(","):
        x = fc["series"].get(s)
        if x is None:
            continue
        for k, v in x.items():
            print(f"{s:16s} {k:10s} " + " ".join("   -  " if a is None else f"{a:6.1f}" for a in v))
    return 0


def run(argv: list[str] | None = None) -> int:
    """`main`, with a missing or unreadable input reported in one line instead of a traceback."""
    try:
        return main(argv)
    except (FileNotFoundError, ValueError, KeyError, RuntimeError) as e:
        print(f"error: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(run())
