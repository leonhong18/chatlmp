"""The route the CAISO sections read: an expected refusal answers 200 with the error document, so an ordinary day logs no
browser console error, the same rule as `/api/markets/op` (`chatlmp_markets.api.view_status`). Anything else keeps its
status. Each case calls the route's own handler in a sandboxed process; nothing is fetched."""
from __future__ import annotations

import json
import subprocess
import sys

import pytest

import caiso_world as CW
import hardening_support as H

CALL = r"""
import asyncio, json, sys
from chatlmp_caiso.api import op
response = asyncio.run(op(sys.argv[1], json.loads(sys.argv[2])))
print(json.dumps({"status": response.status_code, "doc": json.loads(response.body)}))
"""


@pytest.fixture(scope="module")
def world():
    root = H.fresh("api-world")
    CW.build_archive(root / "archive", pre_edam=True)
    return root / "archive", root / "results"


def post(archive, results, name, inputs):
    p = subprocess.run([sys.executable, "-c", CALL, name, json.dumps(inputs)], capture_output=True, text=True, timeout=240,
                       env=H.environment(archive, results), stdin=subprocess.DEVNULL, cwd=H.ROOT)
    assert p.returncode == 0, p.stderr[-3000:]
    return json.loads(p.stdout.splitlines()[-1])


def test_an_answer_is_200_with_its_document(world):
    got = post(*world, "caiso.footprint", {"on": "2026-11-01"})
    assert got["status"] == 200 and "error" not in got["doc"] and got["doc"]["areas"]


def test_no_such_area_is_an_expected_refusal(world):
    got = post(*world, "caiso.ghg", {"start": "2026-10-01", "days": 1, "baa": "NOPE"})
    assert got["status"] == 200 and got["doc"]["error"]["code"] == "not_found" and "NOPE" in got["doc"]["error"]["message"]


def test_no_archive_is_an_expected_refusal():
    root = H.fresh("api-empty")
    got = post(root / "none", root / "results", "caiso.ir", {"days": 1})
    err = got["doc"]["error"]
    assert got["status"] == 200 and err["code"] == "unavailable" and "chatlmp caiso import" in err["message"] + err["fix"]


def test_bad_input_keeps_its_status(world):
    got = post(*world, "caiso.ghg", {"days": 0})
    assert got["status"] == 400 and got["doc"]["error"]["code"] == "invalid_input"


def test_an_op_this_route_does_not_serve_keeps_its_404(world):
    got = post(*world, "caiso.nope", {})
    assert got["status"] == 404 and got["doc"]["error"]["code"] == "not_found"
