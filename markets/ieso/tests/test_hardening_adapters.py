"""Adapter fuzz: seeded random damage to every synthetic report file, in bytes and in structure. Every
adapter either parses or raises `ParseError`, whichever `strict`; `IesoData` never lets anything else out. A separate
concern from `test_data_fuzz.py`, which pins specific shapes of damage to specific messages."""
from __future__ import annotations

import random
import re

import pytest
from chatlmp.agent.errors import AgentError

import kit
from chatlmp_ieso import data
from chatlmp_ieso.data.files import ParseError, parse_name
from chatlmp_ieso.data.market_data import IesoData

SEED, ROUNDS = 20261108, 150
FILES = {k: v.encode("utf-8") for k, v in kit.S.fixtures().items() if parse_name(k).report in data.ADAPTERS}
NUMBER = re.compile(rb"\d+\.\d+|\b\d+\b")
JUNK = [b"\x00", b"\xff\xfe", b"<", b">", b"&", b"]]>", b"\r", b"\n\n", b",", b"nan", b"Infinity", b"-1e309",
        b"\xe2\x80\xae", b"<!-- c -->", b"<!DOCTYPE x>", b"9" * 400, b'"', b"'"]


def _line_of(raw: bytes, r: random.Random) -> tuple[int, int]:
    ends = [m.start() for m in re.finditer(rb"\n", raw)] or [len(raw) - 1]
    i = r.randrange(len(ends))
    return (0 if i == 0 else ends[i - 1] + 1), ends[i] + 1


def damage(raw: bytes, r: random.Random) -> tuple[str, bytes]:
    pos = r.randrange(len(raw))
    kind = r.choice(["flip", "cut", "insert", "drop_line", "dup_line", "swap_lines", "number", "empty_line", "tag"])
    if kind == "flip":
        return kind, raw[:pos] + bytes([raw[pos] ^ (1 << r.randrange(8))]) + raw[pos + 1:]
    if kind == "cut":
        return kind, raw[:pos]
    if kind == "insert":
        return kind, raw[:pos] + r.choice(JUNK) + raw[pos:]
    if kind == "drop_line":
        a, b = _line_of(raw, r)
        return kind, raw[:a] + raw[b:]
    if kind == "dup_line":
        a, b = _line_of(raw, r)
        return kind, raw[:b] + raw[a:b] + raw[b:]
    if kind == "swap_lines":
        (a, b), (c, d) = sorted((_line_of(raw, r), _line_of(raw, r)))
        return kind, raw[:a] + raw[c:d] + raw[b:c] + raw[a:b] + raw[d:] if b <= c else raw
    if kind == "number":
        nums = list(NUMBER.finditer(raw))
        m = r.choice(nums)
        return kind, raw[:m.start()] + r.choice(JUNK + [b"", b"-", b"1e999"]) + raw[m.end():]
    if kind == "empty_line":
        return kind, raw[:pos] + b"\r\n" + raw[pos:]
    tags = list(re.finditer(rb"<[A-Za-z]+>", raw))
    if not tags:
        return kind, raw
    m = r.choice(tags)
    return kind, raw[:m.start()] + b"<Unexpected>" + raw[m.end():]


@pytest.mark.parametrize("name", sorted(FILES))
def test_damaged_files_parse_or_raise_parse_error(tmp_path, name):
    rng = random.Random(f"{SEED}:{name}")
    p = tmp_path / name
    raw = FILES[name]
    seen = {"ok": 0, "parse_error": 0}
    for _ in range(ROUNDS):
        kind, broken = damage(raw, rng)
        p.write_bytes(broken)
        for strict in (True, False):
            try:
                parsed = data.parse(p, strict=strict)
            except ParseError:
                seen["parse_error"] += 1
                continue
            except Exception as e:  # noqa: BLE001 - anything but ParseError is the failure this test exists to find
                pytest.fail(f"{name} after {kind} (strict={strict}): {type(e).__name__}: {e}")
            seen["ok"] += 1
            assert isinstance(parsed.records, list | tuple)
            if strict:
                assert not parsed.issues, parsed.issues
    assert seen["parse_error"] > 0, seen


def test_a_damaged_world_only_ever_refuses(tmp_path):
    """The provider's readers over a folder of damaged files: each answers or raises `AgentError`, never anything else
    (the ops turn that into the day's refusal; `test_agent_contract_ieso.py` holds them to it)."""
    rng = random.Random(SEED)
    kit.write_world(tmp_path)
    for p in tmp_path.iterdir():
        _, broken = damage(p.read_bytes(), rng)
        p.write_bytes(broken)
    d = IesoData(tmp_path)
    calls = [lambda day: d.prices(day, "da_lmp"), lambda day: d.prices(day, "rt_lmp"),
             lambda day: d.prices(day, "da_intertie_lmp"), d.constraints, lambda day: d.constraints(day, price_source="rt_lmp"), d.intertie_prices,
             d.intertie_limits, d.zonal_prices, d.totals, lambda day: d.global_adjustment(day.replace(day=1))]
    answered = refused = 0
    for day in kit.DAYS:
        for f in calls:
            try:
                f(day)
                answered += 1
            except AgentError as e:
                assert e.code == "unavailable" and e.message, e
                refused += 1
    assert refused, "the damage never reached a parser"


@pytest.mark.parametrize("name", ["PUB_", "PUB_X_202.csv", "PUB_X_0000.csv", "PUB_DATotals_99999999.xml", "PUB_DATotals_202613.xml",
                                  "../../etc/passwd", "PUB_DATotals_20261106_v-1.xml", "PUB_DATotals_20261106_vx.xml",  # gitleaks:allow (invented file names, no secret)
                                  "x" * 5000, "PUB_Ωμέγα_20261106.csv"])
def test_bad_file_names_are_parse_errors(name):
    with pytest.raises(ParseError):
        parse_name(name)
