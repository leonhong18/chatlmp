"""Verification of a market case: every "matched" and "verified" check, measured or named as not measured, written as
`verification.json` (`schema` has the checks and the label rule, `run` the steps).

`python -m chatlmp_markets.verify <market> --case DIR` runs it without the agent registry; the `markets.verify`
command (`chatlmp markets verify --market <m>`) is the same run (`command`).
"""
from __future__ import annotations

from .markets import SPECS, MarketSpec, spec
from .schema import CHECKS, JSON_SCHEMA, MATCHED, SCHEMA_VERSION, VERIFIED, labels, validate

__all__ = ["SPECS", "MarketSpec", "spec", "CHECKS", "JSON_SCHEMA", "MATCHED", "SCHEMA_VERSION", "VERIFIED", "labels",
           "validate"]
