"""The dated parameter registry (frozen interface: docs/interfaces.md "Parameter tables").

    from chatlmp_markets.params import load, validate, ParamTable
    table = load("src/chatlmp_pjm/params", market="pjm")

`python -m chatlmp_markets.params validate <dir>` checks a market's tables from the command line.
"""
from __future__ import annotations

from .reader import (COLUMNS, CONFIDENCE, Issue, ParamError, file_notices, notices, parse_day, parse_value, read,
                     read_file)
from .table import Change, MissingParam, ParamTable, load, validate

__all__ = ["COLUMNS", "CONFIDENCE", "Change", "Issue", "MissingParam", "ParamError", "ParamTable", "file_notices",
           "load", "notices", "parse_day", "parse_value", "read", "read_file", "validate"]
