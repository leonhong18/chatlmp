"""Whether a text states a sentence, ignoring how the help wraps it."""
from __future__ import annotations

import re


def norm(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip()


def statement_in(statement: str, text: str) -> bool:
    return norm(statement) in norm(text)
