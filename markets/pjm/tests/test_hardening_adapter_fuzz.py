"""Adapter fuzz: every fixture corrupted by a seeded generator, in the ways a real download breaks (bytes
flipped, lines lost or repeated, a NUL, a header renamed, a cell turned to garbage). A file is parsed or refused with
`AdapterError`; nothing else may reach the caller, or an op would answer `internal`. `data._read` turns only decode, zip,
XML and CSV errors into `AdapterError`, so a bug in an adapter fails here. What survives must still be well-formed. The
uncorrupted file is the control. tests/test_adapter_fuzz.py holds the structured cases (reordered columns, DST days)."""
from __future__ import annotations

import random
from datetime import timedelta

import pytest

from chatlmp_markets import testing as kit
from chatlmp_pjm import data
from chatlmp_pjm.data.common import AdapterError
from test_adapters import FIX, FIXTURES

pytestmark = pytest.mark.hardening

SEED, ROUNDS = 20261108, 40
GARBAGE = [b"", b"\x00", b"\xff\xfe", b"NaN", b"-", b'"', b"1e999", "Ωμέγα".encode(), b"<x>", b"99999999999", b"12/31/9999 25:00:00 AM"]


def corrupt(body: bytes, r: random.Random) -> bytes:
    data_b = bytearray(body)
    for _ in range(r.randint(1, 6)):
        kind = r.randrange(6)
        if kind == 0 and data_b:  # flip bytes
            for _ in range(r.randint(1, 20)):
                data_b[r.randrange(len(data_b))] = r.randrange(256)
        elif kind == 1:  # a NUL or garbage bytes inserted
            at = r.randrange(len(data_b) + 1)
            data_b[at:at] = r.choice(GARBAGE)
        elif kind == 2:  # lines lost or repeated
            lines = bytes(data_b).split(b"\n")
            if len(lines) > 2:
                i = r.randrange(len(lines))
                if r.random() < 0.5:
                    del lines[i]
                else:
                    lines.insert(i, lines[r.randrange(len(lines))])
            data_b = bytearray(b"\n".join(lines))
        elif kind == 3:  # a cell turned to garbage
            lines = bytes(data_b).split(b"\n")
            i = r.randrange(len(lines))
            cells = lines[i].split(b",")
            if cells:
                cells[r.randrange(len(cells))] = r.choice(GARBAGE)
            lines[i] = b",".join(cells)
            data_b = bytearray(b"\n".join(lines))
        elif kind == 4:  # the header renamed
            lines = bytes(data_b).split(b"\n")
            lines[0] = lines[0].replace(b"_", b"-", r.randint(1, 3))
            data_b = bytearray(b"\n".join(lines))
        else:  # cut anywhere
            if data_b:
                del data_b[r.randrange(len(data_b)):]
    return bytes(data_b)


@pytest.mark.parametrize("name", sorted(n for n in FIXTURES if n.endswith(".csv")))
def test_the_shared_malformed_csv_variants_are_parsed_or_refused(name):
    """The kit's structured CSV cases (reordered columns, BOM, NUL, delimiters, ...): the same rule as the byte corruption."""
    def parse(text: str):
        data.parse(FIXTURES[name], text.encode("utf-8", "surrogatepass"))

    bad = kit.fuzz_parser(parse, [(FIX / name).read_text()], allowed=(AdapterError,), seed=SEED, n=100)
    assert not bad, bad[:5]


@pytest.mark.parametrize("name", sorted(FIXTURES))
def test_a_corrupted_file_is_parsed_or_refused_never_an_exception(name):
    r = random.Random(f"{SEED}:{name}")
    body = (FIX / name).read_bytes()
    assert len(data.parse(FIXTURES[name], body)) > 0  # the control: this file parses when it is not corrupted
    for i in range(ROUNDS):
        bad = corrupt(body, r)
        try:
            p = data.parse(FIXTURES[name], bad)
        except AdapterError:
            continue
        except Exception as e:  # noqa: BLE001 - the contract under test
            pytest.fail(f"{name} round {i}: {type(e).__name__}: {e}")
        for rec in p.records:  # what survives is still canonical: an interval end is UTC, on a five-minute boundary
            end = getattr(rec, "interval_end", None)
            if end is not None:
                assert end.utcoffset() == timedelta(0) and int(end.timestamp()) % 300 == 0, (name, i, end)
