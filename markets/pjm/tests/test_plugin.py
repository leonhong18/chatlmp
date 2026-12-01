"""The `pjm` plug-in: in process through the core and the markets registry, and through the real `chatlmp doctor`
(a subprocess with every Chat LMP path in the sandbox)."""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

from conftest import ENV, PLUGINS, sandbox_env

CLI = Path(sys.executable).with_name("chatlmp")


def test_the_plugin_record():
    from chatlmp_pjm.plugin import FEATURES, PLUGIN

    assert (PLUGIN.name, PLUGIN.requires) == ("pjm", ("markets",))
    assert set(FEATURES) == {"pjm.market", "pjm.data"}
    assert PLUGIN.session_kinds == {}  # the `market` session kind is not a market package's


def test_the_registry_serves_the_market(plugin_set):
    from chatlmp_markets import registry

    from chatlmp_pjm.market import MARKET

    loaded = plugin_set(*PLUGINS.split(","))
    assert [p.name for p in loaded] == ["markets", "pjm"]
    assert registry.ids() == ["pjm"] and registry.get("pjm") is MARKET
    assert registry.owners() == {"pjm": "pjm"}


def test_pjm_needs_the_markets_plugin(plugin_set):
    from chatlmp.plugins import PluginError

    with pytest.raises(PluginError, match="requires plug-in 'markets'"):
        plugin_set("chatlmp_pjm.plugin")


def test_doctor_inputs_in_process(plugin_set):
    from chatlmp import inputs

    plugin_set(*PLUGINS.split(","))
    rows, features = inputs.report()
    mine = {r["id"]: r for r in rows if r["plugin"] == "pjm"}
    assert mine["pjm_params"]["present"] is True, mine["pjm_params"]["missing"]
    assert features["pjm.market"]["ready"] is True and features["pjm.market"]["plugin"] == "pjm"
    assert {r["id"]: r for r in rows}["markets_packages"]["present"] is True


def test_doctor_lists_the_market():
    env = sandbox_env(CHATLMP_PLUGINS=PLUGINS)
    p = subprocess.run([str(CLI), "doctor"], env=env, capture_output=True, text=True, timeout=300)
    d = json.loads(p.stdout)
    body = d if "plugins" in d else d["error"]["details"]
    # the sandbox has no case, so doctor may report that (and only that) as its problem
    allowed = ("no case is available", "is not on PATH")
    assert all(any(a in x for a in allowed) for x in body.get("problems", [])), body.get("problems")
    assert [x["name"] for x in body["plugins"]] == ["markets", "pjm"]
    pjm = next(x for x in body["plugins"] if x["name"] == "pjm")
    assert pjm["module"] == "chatlmp_pjm.plugin"
    feats = body["features"]
    assert feats["pjm.market"]["ready"] is True and feats["markets.registry"]["ready"] is True
    inputs = {i["id"]: i for i in body["inputs"]}
    assert inputs["pjm_params"]["present"] is True and inputs["markets_packages"]["present"] is True
    assert body["data"]["dir"] == ENV["CHATLMP_DATA"] and body["data"]["settings_file"] is None


def test_entry_point_discovery_loads_pjm():
    env = sandbox_env()
    env.pop("CHATLMP_PLUGINS", None)  # discovery through the installed entry points
    p = subprocess.run([str(CLI), "doctor"], env=env, capture_output=True, text=True, timeout=300)
    d = json.loads(p.stdout)
    body = d if "plugins" in d else d["error"]["details"]
    pjm = next(x for x in body["plugins"] if x["name"] == "pjm")
    assert pjm["source"] == "entry point 'pjm'" and pjm["module"] == "chatlmp_pjm.plugin"
    assert {"markets", "pjm"} <= {x["name"] for x in body["plugins"]}
    assert body["features"]["pjm.market"]["ready"] is True
