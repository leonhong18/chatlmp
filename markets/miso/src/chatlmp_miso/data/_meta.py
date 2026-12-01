"""File names to products, and the `FileInfo` every parse carries."""
from __future__ import annotations

import re
from datetime import date

from .. import files
from ._read import FormatError
from .records import FileInfo

# MISO's website terms as a provenance code: automated access forbidden, no redistribution, no commercial use, as the
# terms page read on the date given (`params/access.csv`, keys `terms.miso.*`). Every parse carries it.
TERMS_CODE = "miso-files:forbidden.none.forbidden@2026-11-07"
# The same terms in words, on every result that may show figures read from MISO's files (`MisoData.credit`, the MISO
# ops that read them).
TERMS_NOTE = ("Figures read from the MISO files you saved are under MISO's terms, which forbid redistributing its "
              "content and making derivative works of it: keep them on your machine and never publish a comparison of "
              "MISO's prices.")


def match(product: str, name: str) -> re.Match:
    """The product's file-name match (its `day`, `version` and `year` groups), or a FormatError."""
    pattern = files.PATTERNS[product]
    m = re.fullmatch(pattern, name)
    if m is None:
        raise FormatError(name, f"not a {product} file name (pattern {pattern})")
    return m


def name_day(m: re.Match) -> date | None:
    try:
        return files.name_day(m)
    except ValueError:
        raise FormatError(m.string, "the date in the file name does not exist") from None


def info(product: str, name: str, version: str | None, days, published: date | None,
         price_source: str | None = None) -> FileInfo:
    return FileInfo(product=product, name=name, version=version, days=tuple(sorted(set(days))),
                    published=published, terms_code=TERMS_CODE, price_source=price_source)


def same_day(name: str, what: str, from_name: date | None, in_file: date | None) -> None:
    if from_name is not None and in_file is not None and from_name != in_file:
        raise FormatError(name, f"the file name says {from_name} but its {what} is {in_file}")
