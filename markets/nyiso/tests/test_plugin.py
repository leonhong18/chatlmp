"""The `nyiso` plug-in: the registry finds its market, and `chatlmp doctor` lists it (through the real CLI, in the
sandbox; no network)."""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

from conftest import ENV, PLUGINS, sandbox_env

from chatlmp_nyiso.market import MARKET

CLI = Path(sys.executable).with_name("chatlmp")


def test_registry_collects_the_market(plugin_set):
    from chatlmp_markets import registry

    loaded = plugin_set(*PLUGINS.split(","))
    assert [p.name for p in loaded] == ["markets", "nyiso"]
    assert registry.ids() == ["nyiso"] and registry.get("nyiso") == MARKET
    assert registry.owners() == {"nyiso": "nyiso"}


def test_doctor_inputs_in_process(plugin_set):
    from chatlmp import inputs

    plugin_set(*PLUGINS.split(","))
    rows, features = inputs.report()
    mine = {r["id"]: r for r in rows if r["plugin"] == "nyiso"}
    assert mine["nyiso_params"]["present"] is True
    assert features["nyiso.market"]["ready"] is True and features["nyiso.market"]["plugin"] == "nyiso"
    markets = {r["id"]: r for r in rows}["markets_packages"]
    assert markets["present"] is True  # a market plug-in is loaded now


def chatlmp(*args: str, plugins: str) -> tuple[int, dict]:
    p = subprocess.run([str(CLI), *args], env=sandbox_env(CHATLMP_PLUGINS=plugins), capture_output=True, text=True,
                       timeout=300)
    return p.returncode, json.loads(p.stdout) if p.stdout.strip() else {}


def report(code: int, d: dict) -> dict:
    """doctor's report: the top level when it is ok, else the error's details. The sandbox has no case, so doctor
    may report that (and only that) as its problem."""
    body = d if "plugins" in d else d["error"]["details"]
    allowed = ("no case is available", "is not on PATH")
    assert all(any(a in p for a in allowed) for p in body.get("problems", [])), body.get("problems")
    assert code == 0 or d["error"]["code"] == "unavailable", (code, d)
    return body


def test_doctor_lists_the_market():
    d = report(*chatlmp("doctor", "--no-ui", plugins=PLUGINS))
    assert [p["name"] for p in d["plugins"]] == ["markets", "nyiso"]
    nyiso = next(p for p in d["plugins"] if p["name"] == "nyiso")
    assert nyiso["requires"] == ["markets"] and nyiso["module"] == "chatlmp_nyiso.plugin"
    assert d["features"]["nyiso.market"]["ready"] is True
    inputs = {i["id"]: i for i in d["inputs"]}
    assert inputs["nyiso_params"]["present"] is True and inputs["nyiso_params"]["plugin"] == "nyiso"
    assert inputs["markets_packages"]["present"] is True
    assert d["data"]["dir"] == ENV["CHATLMP_DATA"] and d["data"]["settings_file"] is None


def test_doctor_without_the_plugin_has_no_market():
    d = report(*chatlmp("doctor", "--no-ui", plugins="chatlmp_markets.plugin"))
    assert [p["name"] for p in d["plugins"]] == ["markets"]
    assert "nyiso.market" not in d["features"]
    assert {i["id"]: i for i in d["inputs"]}["markets_packages"]["present"] is False
