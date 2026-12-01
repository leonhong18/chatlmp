"""The data model (frozen interface: docs/interfaces.md "Data model").

    from chatlmp_markets.model import Market, Area, Reference, Component, ...
"""
from __future__ import annotations

from ._frozen import FrozenMap, ModelError
from . import dated, refs
from .components import (CONGESTION, DERIVATIONS, ENERGY, GHG, LOSS, STANDARD, Component, IdentityReport, PriceSchema,
                         derive_columns, schema, sources)
from .dated import active_areas, clock_on, currency_on, dated_keys, resolve
from .money import money, per_mwh
from .records import (Area, Citation, Confidence, Dual, Horizon, InjectionRow, Link, Location, LocationSet, Market,
                      Param, Pass, PenaltyClass, PriceOutput, ProcessClock, Product, Reference, Requirement, Rung, Run,
                      WeightSet)
from .refs import Lag, Ref, RefUse, Resolver, parse_lag, parse_ref, references
from .validate import check_market

__all__ = ["Area", "Citation", "Component", "Confidence", "Dual", "FrozenMap", "IdentityReport", "Link", "Location",
           "LocationSet", "Market", "ModelError", "Param", "Pass", "PenaltyClass", "PriceOutput", "PriceSchema",
           "Product", "Reference", "Requirement", "Rung", "Run", "WeightSet", "check_market", "schema", "sources",
           "STANDARD", "ENERGY", "LOSS", "CONGESTION", "GHG",
           # interface version 2 (docs/interfaces.md "Changes")
           "DERIVATIONS", "Horizon", "InjectionRow", "Lag", "ProcessClock", "Ref", "RefUse", "Resolver", "active_areas",
           "clock_on", "dated", "dated_keys", "derive_columns", "parse_lag", "parse_ref", "references", "refs",
           "resolve", "currency_on", "money", "per_mwh"]
