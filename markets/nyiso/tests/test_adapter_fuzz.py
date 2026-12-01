"""Adapter fuzz: every product's synthetic fixture, mutated with a fixed seed: truncation, reordered and
missing columns, repeated rows, foreign bytes, a saved HTML page, huge, `nan` and `inf` numbers. A file either parses
to records or fails with `AdapterError` naming the file: nothing else may escape, and no record may hold a non-finite
number. Real files are never used; the fixtures are synthetic in NYISO's exact formats. The shared kit's CSV variants
(NUL bytes, other delimiters, repeated headers, over-long lines) run on top of these.
"""
from __future__ import annotations

import io
import math
import random
import zipfile
from dataclasses import fields, is_dataclass
from pathlib import Path

import pytest
from chatlmp_markets import testing as kit

from chatlmp_nyiso import data
from chatlmp_nyiso.data._base import AdapterError
from test_data import FIXTURES, product_of

pytestmark = pytest.mark.hardening

FIX = Path(__file__).parent / "fixtures" / "nyiso"
PER_FILE = 28
MUTATORS = ["truncate", "swap_columns", "drop_column", "drop_row", "repeat_row", "garbage", "html", "empty", "bom_crlf",
            "number", "header_only", "extra_column"]


def files() -> list[Path]:
    return FIXTURES


def mutate(raw: bytes, how: str, r: random.Random) -> bytes:
    if how == "empty":
        return b""
    if how == "html":
        return b"<html><body><h1>404 Not Found</h1></body></html>\n"
    if how == "garbage":
        return bytes(r.randrange(256) for _ in range(r.randrange(2, 4000)))
    text = raw.decode("utf-8", errors="replace")
    lines = text.splitlines()
    if how == "header_only":
        return (lines[0] + "\n").encode() if lines else b""
    if how == "bom_crlf":
        return ("﻿" + "\r\n".join(lines) + "\r\n").encode()
    if how == "truncate":
        cut = r.randrange(1, max(2, len(raw)))
        return raw[:cut]
    if not lines or len(lines) < 2:
        return raw
    row = r.randrange(1, len(lines))
    if how == "drop_row":
        return "\n".join(lines[:row] + lines[row + 1:]).encode()
    if how == "repeat_row":
        return "\n".join(lines[:row] + [lines[row]] + lines[row:]).encode()
    cols = [line.split(",") for line in lines]
    n = len(cols[0])
    if how == "swap_columns" and n > 2:
        a, b = r.randrange(n), r.randrange(n)
        return "\n".join(",".join(_swap(c, a, b)) for c in cols).encode()
    if how == "drop_column" and n > 1:
        a = r.randrange(n)
        return "\n".join(",".join(x for i, x in enumerate(c) if i != a) for c in cols).encode()
    if how == "extra_column":
        return "\n".join(",".join([*c, "extra"]) for c in cols).encode()
    if how == "number" and len(cols) > 1:
        c = cols[row]
        c[r.randrange(len(c))] = r.choice(["nan", "inf", "-inf", "1e999", "--", "", "9" * 400, "١٢", "0x10"])
        return "\n".join(",".join(x) for x in cols).encode()
    return raw


def _swap(c, a, b):
    c = list(c)
    if a < len(c) and b < len(c):
        c[a], c[b] = c[b], c[a]
    return c


def finite(v) -> bool:
    if is_dataclass(v):
        return all(finite(getattr(v, f.name)) for f in fields(v))
    return not (isinstance(v, float) and not math.isfinite(v))


def _write_zip(name: str, raw: bytes) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr(name.removesuffix("_csv.zip").removesuffix(".zip") + ".csv", raw)
    return buf.getvalue()


@pytest.mark.parametrize("path", files(), ids=lambda p: p.name)
def test_mutations_never_escape_as_anything_but_an_adapter_error(path):
    name = path.name
    product = product_of(path)
    original = path.read_bytes()
    is_zip = name.endswith(".zip")
    if is_zip:
        with zipfile.ZipFile(io.BytesIO(original)) as z:
            member = z.namelist()[0]
            raw = z.read(member)
    else:
        raw = original
    r = random.Random(f"20261108:{name}")
    for i in range(PER_FILE):
        how = MUTATORS[i % len(MUTATORS)]
        mutated = mutate(raw, how, r)
        if is_zip:
            mutated = _write_zip(name, mutated)
        try:
            table = data.parse(product, mutated, name=name)
        except AdapterError as e:
            assert name.removesuffix("_csv.zip").removesuffix(".csv") in str(e), (how, str(e))  # a zip names its member
            continue
        assert all(finite(rec) for rec in table.records), (name, how)


@pytest.mark.parametrize("product,name", [("dam-lbmp-gen", "20260714damlbmp_gen.csv"), ("rt-load", "20261105pal.csv")])
def test_a_field_over_the_csv_readers_limit_is_a_refusal_naming_the_file(product, name):
    """Found by the shared kit's huge-line variant: `csv.Error` escaped, and the ops catch `AdapterError` only."""
    with pytest.raises(AdapterError, match=name.removesuffix(".csv")):
        data.parse(product, b'"' + b"a" * 200_000 + b'",1\n', name=name)


@pytest.mark.parametrize("path", [p for p in files() if not p.name.endswith(".zip")], ids=lambda p: p.name)
def test_the_shared_kits_variants_parse_or_are_refused(path):
    def parse(text: str):
        return data.parse(product_of(path), text.encode("utf-8", "surrogatepass"), name=path.name)

    bad = kit.fuzz_parser(parse, [path.read_bytes().decode("utf-8")], allowed=(AdapterError,), n=PER_FILE)
    assert not bad, bad[:5]


@pytest.mark.parametrize("path", files(), ids=lambda p: p.name)
def test_an_unmutated_fixture_still_parses(path):
    assert data.parse(product_of(path), path.read_bytes(), name=path.name) is not None
