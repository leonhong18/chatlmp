"""An unknown zone's refusal lists each zone once: a zone whose name is its own number is not shown twice ("1 1")."""
from __future__ import annotations

import re

import pytest

from chatlmp.agent.errors import AgentError
from chatlmp.agent.ops import run_op


def test_an_unknown_zone_lists_each_zone_once(texas):
    with pytest.raises(AgentError) as e:
        run_op("ptdf", {"case": "texas2k", "source": {"kind": "zone", "id": 999}, "sink": {"kind": "system", "id": 0}})
    assert e.value.code == "not_found"
    shown = e.value.fix.split(": ", 1)[1].split(", ")
    assert shown and not any(re.fullmatch(r"(\d+) \1", z) for z in shown), e.value.fix
