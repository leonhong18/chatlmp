"""NYISO's data adapters: one module per product family (the product keys are the folders `files.import_files` files
into). Each reads NYISO's exact file format and returns typed records with canonical UTC interval ends (`_base` explains names, header
finding, time stamps and checks).

| Module | Products |
|---|---|
| `lbmp` | `dam-lbmp-zone`, `dam-lbmp-gen`, `rt-lbmp-zone`, `rt-lbmp-gen`, `rt-tw-lbmp-zone`, `rt-tw-lbmp-gen`, `dam-refbus` |
| `reserves` | `dam-asp`, `rt-asp` |
| `constraints` | `dam-constraints`, `rt-constraints` |
| `flows` | `interface-flows`, `par-flows`, `erie-rt`, `erie-da` |
| `load` | `isolf`, `zonal-bid-load`, `rt-load`, `rt-load-hourly`, `btm-da-forecast`, `btm-actual`, `fuel-mix` |
| `operations` | `op-commitments`, `outages-da` |
| `registry` | `generators`, `load-names`, `transmission-nodes`, `subzones` (snapshots) |
| `bids` | `bids-gen`, `bids-uc`, `bids-load`, `bids-transaction` (masked) |

    from chatlmp_nyiso import data
    t = data.parse("dam-lbmp-gen", "20261105damlbmp_gen.csv")   # a Table: records, issues, file name parts
    t = data.parse("rt-lbmp-zone.month", "20261101realtime_zone_csv.zip")   # a monthly zip: every day in it

A `<key>.month` product reads with its daily product's adapter. `PENDING` lists NYISO products that have no adapter
yet, because no file of theirs has been read (their format is unconfirmed); `chatlmp nyiso import` does not file them.
"""
from __future__ import annotations

from . import bids, constraints, flows, lbmp, load, operations, registry, reserves
from ._base import AdapterError, FileName, Issue, Table, parse_name

_MODULES = (lbmp, reserves, constraints, flows, load, operations, registry, bids)
ADAPTERS = {k: m for m in _MODULES for k in m.PRODUCTS}

PENDING = {
    "rt-refbus": "the real-time reference-bus file has not been read (its interval and header are unconfirmed)",
    "par-schedule": "a text file with its own layout (defineParSchedule.doc), not read yet",
    "outages-rt-scheduled": "not read yet",
    "outages-rt-actual": "not read yet",
    "lf-weather": "not read yet",
    "imer-da": "not read yet",
    "imer-rt": "not read yet",
    "atc-ttc": "not read yet",
    "uplift-zonal": "not read yet",
    "uplift-resource": "not read yet",
    "gen-maintenance": "not read yet",
    "outage-schedule": "not read yet",
    "current-interface-flows": "same columns as interface-flows, presumably; not read yet",
    "current-rt-constraints": "same columns as rt-constraints, presumably; not read yet",
    "current-par-flows": "same columns as par-flows, presumably; not read yet",
    "current-outages-rt-scheduled": "not read yet",
    "current-outages-rt-actual": "not read yet",
}
SNAPSHOT_ALIASES = {"rtc-advisory-zone": "rt-lbmp-zone"}  # read with the daily adapter (pass as_of to mark advisories)


def adapter_for(product: str):
    """The module that reads `product` (a product key; `<key>.month` reads like `<key>`)."""
    key = product[:-len(".month")] if product.endswith(".month") else product
    key = SNAPSHOT_ALIASES.get(key, key)
    if key in ADAPTERS:
        return ADAPTERS[key], key
    if key in PENDING:
        raise AdapterError(f"{product}: no adapter yet ({PENDING[key]})")
    raise AdapterError(f"{product!r} is not a NYISO product")


def parse(product: str, source, **kw) -> Table:
    """Read a file (path, bytes or text) as `product`."""
    mod, key = adapter_for(product)
    return mod.parse(key, source, **kw)


__all__ = ["ADAPTERS", "PENDING", "AdapterError", "FileName", "Issue", "Table", "adapter_for", "parse", "parse_name"]
