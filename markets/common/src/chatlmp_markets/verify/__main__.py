"""`python -m chatlmp_markets.verify <market> [<market> ...] --case DIR [...]`: verify the markets of one network from
one solve and write a verification.json for each.

The EIA and Census files default to their places under the data folder ($CHATLMP_DATA: eia860/, eia861/,
market/raw/eia/, census/, pudl/); each flag overrides one, and a run without EIA-860, EIA-861, EIA-930's BALANCE files
or the Census gazetteer is refused before it solves. P1 runs only with your own published-price file and location map,
over at least 24 hours, and then that market's file is written as <market>-local.json, marked local only and not
publishable. MISO refuses price files: its terms rule a comparison out.
"""
from __future__ import annotations

import argparse
import csv
import io
import json
import sys
from pathlib import Path


def release_cases(market: str) -> tuple[Path | None, Path | None]:
    """The cases verify measures a market on, where a fetched or built asset holds them: (the
    whole interconnection's network, `east-osm` or `west-osm`; the market's physical-branch case `<market>-ac-osm`,
    which S2 runs on), each None when absent."""
    from chatlmp_markets import release

    from .markets import spec

    return release.case_dir(spec(market).network), release.case_dir(f"{market}-ac-osm")


def default_out(market: str, local: bool) -> Path:
    """`<data>/markets/verification/<market>.json`: outside every asset (fetching one again replaces its folder), where
    the shared reader (`reader.read_verification`) looks first; `<market>-local.json` with P1, never shipped."""
    from .reader import verification_path

    return verification_path(market, local)


def fetch_or_build(market: str) -> str:
    """The fix a missing case gives: fetch the interconnection's asset when its pin is filled in (`released`; without
    one, that the fetch refuses), or build it, or --case."""
    from chatlmp_markets.release.cases import released
    from chatlmp_markets.release.layout import command

    from .markets import spec

    asset = spec(market).network.removesuffix("-osm")
    fetch = f"{command('markets fetch')} {asset}"
    if released(asset):
        return f"fetch the interconnection's asset ({fetch}), or build it (docs/markets/data.md), or pass --case"
    return (f"build the interconnection's asset (docs/markets/data.md; {fetch} refuses until the network data release "
            "pins it), or pass --case")


def resolve_case(market: str, case: Path | None, ac_case: Path | None) -> tuple[Path, Path | None]:
    """The case folder and the physical-branch case folder: as given, else the release layout's (`release_cases`). A
    missing case is a FileNotFoundError that says how to get one: the interconnection's asset to fetch (and, where its
    pin is not filled in, that the fetch refuses), or to build, or --case."""
    from chatlmp_markets.release.cases import released
    from chatlmp_markets.release.layout import command

    from .markets import spec

    rel_case, rel_ac = release_cases(market)
    case = case or rel_case
    if case is None:
        net = spec(market).network
        asset = net.removesuffix("-osm")
        fetch = f"`{command('markets fetch')} {asset}`"
        build = (f"build it from your own OpenStreetMap power GeoPackage: `{command('markets build')} {asset} --source "
                 "<gpkg> --inputs <inputs.yaml>` (docs/markets/data.md)")
        how = (f"fetch the {asset} asset ({fetch}), or {build}" if released(asset) else
               f"the {asset} asset is fetched with {fetch} once the network data release is published (until its pin "
               f"is filled in, that fetch refuses); meanwhile {build}")
        raise FileNotFoundError(f"no {net} network is here: {how}, or pass --case DIR")
    if ac_case is None and rel_case is not None and Path(case) == rel_case:
        ac_case = rel_ac
    return Path(case), ac_case


def main(argv: list[str] | None = None) -> int:
    from chatlmp import config

    from .._atomic import write_atomic
    from .reader import verification_dir
    from .run import SCOPES, Inputs, MissingReader, clean, missing_inputs, summary_rows, verify_many, write

    ap = argparse.ArgumentParser(prog="python -m chatlmp_markets.verify", description=__doc__.split("\n\n")[0])
    ap.add_argument("markets", nargs="+", help="pjm, miso, spp, nyiso, caiso, ieso or ercot: markets of one network")
    ap.add_argument("--case", type=Path, help="the case folder (case.npz, case.json); default: the built network of "
                                              "the market's interconnection (east-osm or west-osm; one market only), "
                                              "with <market>-ac-osm for S2")
    ap.add_argument("--core", type=Path, help="when --case is a slice: the network it was cut from, so its boundary "
                                              "injections are kept when the market's load is replaced")
    ap.add_argument("--data", type=Path, default=None, help="the data folder the defaults are under ($CHATLMP_DATA)")
    ap.add_argument("--eia860", type=Path, help="the EIA-860 annual zip")
    ap.add_argument("--eia861", type=Path, help="the EIA-861 annual zip")
    ap.add_argument("--eia930", type=Path, nargs="+", help="EIA-930 six-month BALANCE CSV file(s)")
    ap.add_argument("--counties", type=Path, help="the Census county gazetteer zip")
    ap.add_argument("--cache", type=Path, help="where parsed workbooks are kept between runs")
    ap.add_argument("--population", type=Path, help="the Census county population estimates (co-est<year>-alldata.csv):"
                                                    " each utility's sales over its counties by population")
    ap.add_argument("--pudl", type=Path, help="PUDL's FERC Form 1 transmission-line table (CC-BY-4.0): each line rated "
                                              "by its county owner's Form 1 class rating where it files one")
    ap.add_argument("--county-weights", choices=("population", "substations", "even"),
                    help="how a utility's EIA-861 sales split over its counties (default: population with the Census "
                         "estimates, else the OpenStreetMap substations in each county)")
    ap.add_argument("--hour", help="the EIA-930 hour, UTC end of hour (2026-07-15T20:00Z); default: the latest 20:00 UTC")
    ap.add_argument("--scope", choices=SCOPES, help="replace generation and load in every area EIA reports (all) or "
                                                    "the markets' own (market); default: market on a slice, else all")
    ap.add_argument("--network-checks", type=Path, help="the network build's N1-N4 report (JSON, or a folder of "
                                                        "<market>.json)")
    ap.add_argument("--ac-case", action="append", default=[], metavar="MARKET=DIR",
                    help="run that market's S2 on its physical-branch case (built from the same network), rebuilt at this "
                         "run's injections; repeat for several markets")
    ap.add_argument("--prices", type=Path, help="P1, local only (one market): your downloaded published prices (CSV)")
    ap.add_argument("--price-map", type=Path, help="P1, local only (one market): published location -> model bus (CSV)")
    ap.add_argument("--out", type=Path, help="one market: where to write; default <data>/markets/verification/"
                                             "<market>.json, outside every asset, where the case notices read it")
    ap.add_argument("--out-dir", type=Path, help="several markets: write <out-dir>/<market>.json and layers.json")
    a = ap.parse_args(argv)
    if len(a.markets) > 1 and (a.out or a.prices or a.price_map):
        ap.error("--out, --prices and --price-map take one market; use --out-dir for several")
    if len(a.markets) > 1 and a.case is None:
        ap.error("several markets need --case: the network they share")
    data = a.data or Path(config.DATA)
    inputs = Inputs.under(data)
    for name in ("eia860", "eia861", "counties", "cache", "population", "pudl"):
        if getattr(a, name) is not None:
            setattr(inputs, name, getattr(a, name))
    if a.eia930:
        inputs.eia930 = list(a.eia930)
    m0 = a.markets[0]
    local = a.prices is not None or a.price_map is not None
    ac_cases = {}
    for item in a.ac_case:
        m, sep, d = item.partition("=")
        if not sep or not d:
            ap.error(f"--ac-case {item!r}: expected MARKET=DIR")
        ac_cases[m.strip().lower()] = Path(d)
    if len(a.markets) == 1:
        try:
            case_dir, ac = resolve_case(m0, a.case, ac_cases.get(m0))
        except FileNotFoundError as e:
            ap.error(str(e))
        if ac is not None:
            ac_cases[m0] = ac
    else:
        case_dir = a.case
    lacking = missing_inputs(inputs)
    if lacking:
        ap.error(f"{lacking} (data folder: {data})")
    try:
        docs, summary = verify_many(a.markets, case_dir, inputs, hour=a.hour, scope=a.scope,
                                    network_checks=a.network_checks,
                                    prices={m0: a.prices} if a.prices else None,
                                    location_maps={m0: a.price_map} if a.price_map else None,
                                    ac_cases=ac_cases or None, county_weights=a.county_weights, core=a.core,
                                    progress=lambda m: print(m, file=sys.stderr, flush=True))
    except MissingReader as e:
        print(f"error: {e}\nfix: {e.fix}", file=sys.stderr)
        return 4
    except (ValueError, FileNotFoundError) as e:
        ap.error(str(e))
    shunts = summary.pop("synthetic_shunts", {})
    for m, doc in docs.items():
        if a.out_dir:
            out = write(doc, a.out_dir / (f"{m}-local.json" if local else f"{m}.json"))
        else:
            out = write(doc, a.out or default_out(m, local))
        if shunts.get(m):
            # the per-bus synthetic record carries OpenStreetMap's bus names: always in the data folder, never beside
            # an output that may sit in a repository
            side = verification_dir() / f"{m}-synthetic-shunts.csv"
            buf = io.StringIO()
            w = csv.writer(buf)
            w.writerow(["bus", "kv", "mvar", "tier"])
            w.writerows(shunts[m])
            text = buf.getvalue()
            write_atomic(side, lambda t: t.write_text(text))
            print(f"wrote {side} (the synthetic reactive compensation, per bus)")
        print(f"== {m}")
        print(doc["notice"])
        for cid, status, text in summary_rows(doc):
            print(f"{cid:3} {status:14} {text}")
        print(f"label: {doc['labels']['label']}  (blocking: {', '.join(doc['labels']['blocking']) or 'none'}; by "
              f"construction: {', '.join(doc['labels'].get('by_construction') or []) or 'none'})")
        print(doc["label_meaning"])
        print(f"wrote {out}")
    if a.out_dir:
        layers = json.dumps(clean(summary), indent=1) + "\n"
        write_atomic(a.out_dir / "layers.json", lambda t: t.write_text(layers))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
