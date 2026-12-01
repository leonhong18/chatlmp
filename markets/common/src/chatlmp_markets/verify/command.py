"""The `markets.verify` command (`chatlmp markets verify --market <m>`): `run.verify` through the agent registry, so
the CLI and MCP share it. The markets plug-in lists this module among its `commands`; importing it registers the op.

It refuses before solving when the EIA and Census files the layers need are missing (`run.missing_inputs`), prints
its progress on stderr, and its result carries what the written document says beside the label: each check's
`by_construction`, the `labels` (with `by_construction`), the `notice`, the `case` measured, the `hour`, the command
that measures it again (`reproduce`) and the market's `credit`.
"""
from __future__ import annotations

import sys
from pathlib import Path
from typing import Literal

from chatlmp.agent.ops import Input, Op, Output, register
from pydantic import Field


class VerifyIn(Input):
    market: str = Field(min_length=1, max_length=64, description="pjm, miso, spp, nyiso, caiso or ieso (ERCOT's case "
                                                                 "is measured by `python -m chatlmp_market_ercot verify`)")
    case: str | None = Field(None, description="the case folder (case.npz and case.json); default: the built "
                                               "network of the market's interconnection (east-osm or west-osm), with "
                                               "<market>-ac-osm for S2")
    core: str | None = Field(None, description="when the case is a slice: the network it was cut from, so its "
                                               "boundary injections are kept")
    eia860: str | None = Field(None, description="the EIA-860 annual zip (default: <data>/eia860/eia860*.zip)")
    eia861: str | None = Field(None, description="the EIA-861 annual zip (default: <data>/eia861/f861*.zip)")
    eia930: list[str] | None = Field(None, description="EIA-930 six-month BALANCE CSVs (default: "
                                                       "<data>/market/raw/eia/EIA930_BALANCE_*.csv)")
    counties: str | None = Field(None, description="the Census county gazetteer zip (default: "
                                                   "<data>/census/*Gaz_counties*.zip)")
    population: str | None = Field(None, description="the Census county population estimates, co-est<year>-alldata"
                                                     ".csv (default: <data>/census/co-est*-alldata.csv when present)")
    pudl: str | None = Field(None, description="PUDL's FERC Form 1 transmission-line table (CC-BY-4.0): each line rated "
                                               "by its county owner's Form 1 class rating (default: <data>/pudl/"
                                               "out_ferc1__yearly_transmission_lines_sched422.parquet when present)")
    hour: str | None = Field(None, description="the EIA-930 hour, UTC end of hour, e.g. 2026-07-15T20:00Z (default: "
                                               "the latest 20:00 UTC the files hold for the market)")
    scope: Literal["market", "all"] | None = Field(None, description="replace generation and load in every area EIA "
                                                                     "reports (all) or the market's own (market); "
                                                                     "default: market on a slice, else all")
    county_weights: Literal["population", "substations", "even"] | None = Field(
        None, description="how a utility's EIA-861 sales split over its counties (default: population with the Census "
                          "estimates, else the OpenStreetMap substations in each county)")
    network_checks: str | None = Field(None, description="the network build's N1-N4 report (JSON, or a folder of "
                                                         "<market>.json); default: a network-checks folder or "
                                                         "network-checks.json with the case or in its asset, when "
                                                         "there is one")
    ac_case: str | None = Field(None, description="the market's physical-branch case folder (`<market>-ac-osm`, built "
                                                  "from the same network; AC does not converge on it yet everywhere): "
                                                  "S2 runs on it, rebuilt at this run's injections")
    prices: str | None = Field(None, description="P1, local only: your own downloaded published prices (CSV: "
                                                 "location, lmp, optional congestion)")
    price_map: str | None = Field(None, description="P1, local only: published location -> model bus (CSV: "
                                                    "location, bus)")
    out: str | None = Field(None, description="where to write (default: <data>/markets/verification/<market>.json, "
                                              "outside every asset, where the case notices read it; "
                                              "<market>-local.json with P1)")


class VerifyOut(Output):
    credit: str | None = Field(None, description="the credit this market's data terms require (`MarketData.credit`), "
                                                 "verbatim: keep it with anything you show or reproduce from this "
                                                 "result; absent when the market requires none")
    market: str
    label: str = Field(description="verified, matched, 'matched, not price-verified' (a market whose terms rule out a "
                                   "price comparison) or not matched, computed from the checks")
    label_meaning: str = Field(description="what the label means and does not mean: print it beside the label")
    blocking: list[str] = Field(description="the checks in the way of 'verified', in order")
    labels: dict = Field(description="the document's labels: label, matched, verified, blocking, failing, not_measured, "
                                     "qualified, counted_unmeasured and by_construction (the passes the case's or the "
                                     "check's construction guarantees)")
    checks: dict = Field(description="per check: status (pass, fail, not_measured, reported, not_applicable), the "
                                     "headline value, the reason when it did not pass, and by_construction when a "
                                     "pass holds by how the case or the check is built")
    case: dict = Field(description="the case measured: case_id (its case.json id), folder name, fingerprint of its "
                                   "content, kind (network or slice), the market's area")
    hour: str | None = Field(None, description="the EIA-930 hour (UTC, end of hour) the injections are for")
    reproduce: dict | None = Field(None, description="the command that measures this result again, folders as "
                                                     "placeholders, input files by name")
    publishable: bool = Field(description="false once a P1 result from published prices is in the file; says nothing "
                                          "about whether the checks pass")
    path: str = Field(description="the verification.json written")


def run_verify(inp: VerifyIn, ctx) -> dict:
    from chatlmp import config

    from chatlmp.agent.errors import AgentError

    from ..commands.common import market_credit
    from .__main__ import default_out, fetch_or_build, resolve_case
    from .run import Inputs, MissingReader, missing_inputs, refuse_prices, verify_many, write

    if inp.market == "ercot":  # a case package with its own verifier (docs/markets/ercot.md, "Verification")
        raise AgentError("refused", "ERCOT's case is measured by its own package's verifier, not by `markets verify`",
                         "python -m chatlmp_market_ercot verify  (with the ERCOT package installed; "
                         "docs/markets/ercot.md, \"Verification\")")
    data = Path(config.DATA)
    inputs = Inputs.under(data)
    for name in ("eia860", "eia861", "counties", "population", "pudl"):
        v = getattr(inp, name)
        if v:
            setattr(inputs, name, Path(v).expanduser())
    if inp.eia930:
        inputs.eia930 = [Path(p).expanduser() for p in inp.eia930]
    try:
        refuse_prices(inp.market, inp.prices, inp.price_map)
    except ValueError as e:
        raise AgentError("refused", str(e), "drop --prices and --price-map for this market") from None
    try:
        case_dir, ac_case = resolve_case(inp.market, Path(inp.case).expanduser() if inp.case else None,
                                         Path(inp.ac_case).expanduser() if inp.ac_case else None)
    except FileNotFoundError as e:
        raise AgentError("unavailable", str(e), fetch_or_build(inp.market)) from None
    lacking = missing_inputs(inputs)
    if lacking:
        raise AgentError("unavailable", lacking, "download the EIA-860 and EIA-861 annual zips, EIA-930's six-month "
                                                 "BALANCE CSVs and the Census county gazetteer, then put them in "
                                                 "those places or pass each flag (docs/markets/data.md, \"Checking a "
                                                 "case\")")
    m = inp.market.strip().lower()
    try:
        docs, _ = verify_many([m], case_dir, inputs, hour=inp.hour, scope=inp.scope,
                              network_checks=Path(inp.network_checks).expanduser() if inp.network_checks else None,
                              prices={m: inp.prices} if inp.prices is not None else None,
                              location_maps={m: inp.price_map} if inp.price_map is not None else None,
                              ac_cases={m: ac_case} if ac_case is not None else None, county_weights=inp.county_weights,
                              core=Path(inp.core).expanduser() if inp.core else None,
                              progress=lambda msg: print(f"markets verify: {msg}", file=sys.stderr, flush=True))
    except MissingReader as e:
        raise AgentError("unavailable", str(e), e.fix) from None
    except (ValueError, FileNotFoundError) as e:
        raise AgentError("invalid_input", str(e), "chatlmp markets verify --help") from None
    doc = docs[m]
    local = inp.prices is not None or inp.price_map is not None
    path = write(doc, Path(inp.out).expanduser() if inp.out else default_out(inp.market, local))
    credit, _ = market_credit(doc["market"])
    # The case goes out as `case_id`, not `id`: the envelope reads a result's `case.id` as a registered case and puts
    # that case's notice in place of the result's own, and a measured folder's id is not one. The verification's
    # notice is the one to show.
    case = {"case_id": doc["case"]["id"], **{k: v for k, v in doc["case"].items() if k != "id"}}
    return {**({"credit": credit} if credit else {}), "notice": doc["notice"],
            "market": doc["market"], "label": doc["labels"]["label"], "label_meaning": doc["label_meaning"],
            "blocking": doc["labels"]["blocking"], "labels": doc["labels"],
            "checks": {k: {"status": c["status"], "value": c["value"],
                           **{f: c[f] for f in ("reason", "by_construction") if f in c}}
                       for k, c in doc["checks"].items()},
            "case": case, "hour": doc["hour"], "reproduce": doc.get("reproduce"),
            "publishable": doc["publishable"], "path": str(path)}


def _verify_extra(inp: VerifyIn) -> dict:
    """What a verification depends on beyond its inputs: the data folder it reads its defaults from and writes to, each
    file or folder it was given as it is now, and the clock (every request is its own run: it writes the verification
    document, so a stored answer is never the answer)."""
    import time

    from chatlmp import config

    def stamp(p) -> list | None:
        try:
            st = Path(p).expanduser().stat()
        except (OSError, TypeError, ValueError):
            return None
        return [st.st_size, st.st_mtime_ns]

    given = {k: stamp(getattr(inp, k)) for k in ("case", "core", "ac_case", "eia860", "eia861", "counties",
                                                  "population", "pudl", "network_checks", "prices", "price_map")
             if getattr(inp, k, None)}
    given["eia930"] = [stamp(p) for p in (inp.eia930 or [])]
    return {"data": str(config.DATA), "given": given, "at": time.time_ns()}


register(Op("markets.verify", "Measure a market case against every matched and verified check (EIA-860 generators, "
            "EIA-930 load and interchange, DC and AC power flow, DC-OPF; published prices only from your own files) "
            "and write verification.json", VerifyIn, run_verify, output=VerifyOut, group="markets", mcp=False,
            side_effects=True, per_request=True, hash_extra=_verify_extra,
            examples=["chatlmp markets verify --market pjm",
                      "chatlmp markets verify --market miso --hour 2026-07-15T20:00Z",
                      "chatlmp markets verify --market nyiso --prices my-nyiso-da.csv --price-map my-zones.csv  "
                      "# P1, local only"],
            next=["chatlmp markets verify --market <m> --network-checks <build>/network-checks.json  "
                  "(adds N1-N4 from the network build)"]))
