"""SPP's data adapters: one per portal product family (`chatlmp_spp.files`).

Each adapter parses SPP's exact file format (header lines, quoted headers, trailing commas, the columns by name),
applies the time adapters (the `GMT*` columns as canonical UTC interval ends through `chatlmp_markets.timeline`, the
CPT columns checked against them) and the sign adapters (SPP publishes LMP = MEC + MLC + MCC with every component
added, so none flips), and returns typed records in a `Parsed` with the issues it found (repeated or missing
intervals, a local stamp that disagrees with its GMT stamp, an identity miss). A file that is not in the format
raises `FormatError`.

| Module | Products | Records |
|---|---|---|
| `lmp` | DA and RTBM LMP, by settlement location and by bus | `LmpRecord`; `frame()` for E0 |
| `reserves` | DA and RTBM MCPs, RTBM cleared reserves | `ZoneValues` |
| `constraints` | DA and RTBM binding constraints, effective limits | `ConstraintRecord` |
| `offers` | masked DA and RTBM energy and reserve offers | `EnergyOffer`, `ReserveOffer` |
| `clearing` | DA and RTBM market clearing summaries | `ClearingRecord` |
| `curves` | OR, REGUP, REGDN, UNCUP and ramp demand curves | `Curve` |
| `forecasts` | MTLF, STLF, MTRF, STRF, forecasts by Reserve Zone, hourly load | `ForecastRecord`, `LoadActual` |
| `genmix` | generation mix, East and West | `GenMixRecord` |
| `interchange` | tie flows, West DC ties | `TieFlow`, `DcTieFlow` |
| `commitments` | operator-initiated commitments | `Commitment` |
| `registry` | settlement location to pnode, hub and interface weights | `SettlementPnode`, `Weight`; `to_registry()` |
| `stations` | generator EMS station, voltage and unit by settlement location (no PSS/E numbers) | `SettlementStation` |
| `flowgates` | flowgates, temporary flowgates, M2M list, TTC | `FlowgateElement`, `M2MFlowgate`, `TtcPath` |
| `outages` | available outage maintenance margin | `OutageMargin` |

`read(path)` names the product from the file name (`names.identify`), takes the operating day and version from it,
and parses. Real market files never enter the repository; tests use synthetic fixtures in the exact formats.
"""
from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

from . import (clearing, commitments, constraints, curves, flowgates, forecasts, genmix, interchange, lmp, names,
               offers, outages, registry, reserves, stations)
from ._read import FormatError, Issue, Parsed, members

ADAPTERS: dict[str, Callable[..., Parsed]] = {}
for _mod, _keys in (
        (lmp, lmp.PRODUCTS), (reserves, reserves.PRODUCTS), (constraints, constraints.PRODUCTS),
        (offers, offers.PRODUCTS), (clearing, clearing.PRODUCTS), (curves, curves.PRODUCTS),
        (forecasts, (*forecasts.PRODUCTS, "spp.hourly-load")), (genmix, genmix.PRODUCTS),
        (interchange, interchange.PRODUCTS), (commitments, ("spp.operator-commitments",)),
        (registry, ("spp.sl-pnode-registry", "spp.hub-definitions", "spp.interface-definitions")),
        (flowgates, ("spp.flowgates", "spp.temp-flowgates", "spp.m2m-flowgates", "spp.ttc")),
        (outages, outages.PRODUCTS), (stations, (stations.PRODUCT,))):
    for _k in _keys:
        ADAPTERS[_k] = _mod.parse


def parse(source, product: str, **kw) -> Parsed:
    """Parse `source` (a path, bytes or text) as `product`."""
    try:
        fn = ADAPTERS[product]
    except KeyError:
        raise FormatError(f"no adapter for {product!r}") from None
    return fn(source, product, **kw)


def read(path: Path | str) -> Parsed:
    """Parse a file by its name: the product, operating day and version come from `names.identify`."""
    p = Path(path)
    fn = names.identify(p.name)
    return parse(p, fn.product, day=fn.day, name=p.name, version=fn.version)


__all__ = ["ADAPTERS", "FormatError", "Issue", "Parsed", "clearing", "commitments", "constraints", "curves",
           "flowgates", "forecasts", "genmix", "interchange", "lmp", "members", "names", "offers", "outages", "parse",
           "read", "registry", "reserves"]
