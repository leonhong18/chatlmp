"""The `spp` plug-in: its record, its doctor input and feature in process, and `chatlmp doctor` through the real CLI
(a subprocess with every Chat LMP path in the sandbox)."""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest
from chatlmp_markets import Market
from conftest import ENV, PLUGINS, sandbox_env


def test_the_plugin_record():
    from chatlmp_spp.plugin import FEATURES, MARKET, PLUGIN

    assert (PLUGIN.name, PLUGIN.requires) == ("spp", ("markets",))
    assert set(FEATURES) == {"spp.market", "spp.network"} and set(PLUGIN.built) == {"spp.network"}
    assert [p.id for p in PLUGIN.cases] == ["spp-osm", "spp-ac-osm", "spp-west-osm", "spp-west-ac-osm"]
    assert PLUGIN.session_kinds == {}  # the `market` session kind is not a market package's
    assert isinstance(MARKET(), Market) and MARKET().id == PLUGIN.name


def test_doctor_inputs_in_process(plugin_set, monkeypatch):
    from chatlmp import inputs

    plugin_set("chatlmp_markets.plugin", "chatlmp_spp.plugin")
    monkeypatch.setattr(inputs, "_MERGED", None)
    rows, features = inputs.report()
    mine = {r["id"]: r for r in rows if r["plugin"] == "spp"}
    assert mine["spp_params"]["present"] is True and mine["spp_params"]["missing"] == []
    assert features["spp.market"]["ready"] is True and features["spp.market"]["plugin"] == "spp"
    assert features["markets.registry"]["ready"] is True  # spp is a market plug-in
    monkeypatch.setattr(inputs, "_MERGED", None)


CLI = Path(sys.executable).with_name("chatlmp")


def doctor(plugins: str) -> dict:
    p = subprocess.run([str(CLI), "doctor"], env=sandbox_env(CHATLMP_PLUGINS=plugins), capture_output=True,
                       text=True, timeout=300)
    d = json.loads(p.stdout)
    body = d if "plugins" in d else d["error"]["details"]
    # the sandbox has no case, so doctor may report that (and only that) as its problem
    assert all("no case is available" in x or "is not on PATH" in x for x in body.get("problems", [])), body
    assert p.returncode == 0 or d["error"]["code"] == "unavailable", (p.returncode, d)
    return body


def test_chatlmp_doctor_lists_the_market():
    d = doctor(PLUGINS)
    assert [p["name"] for p in d["plugins"]] == ["markets", "spp"]
    assert d["features"]["spp.market"]["plugin"] == "spp" and d["features"]["spp.market"]["ready"] is True
    assert d["features"]["markets.registry"]["ready"] is True
    spp = {i["id"]: i for i in d["inputs"] if i["plugin"] == "spp"}
    assert spp["spp_params"]["present"] is True
    # before a fetch or a build the network feature says what it lacks, never `missing: []`
    assert spp["spp_network"]["present"] is False and "markets build spp" in spp["spp_network"]["get"]
    assert d["features"]["spp.network"]["ready"] is False and d["features"]["spp.network"]["missing"]
    assert d["data"]["dir"] == ENV["CHATLMP_DATA"] and d["data"]["settings_file"] is None


@pytest.mark.parametrize("folder", ["empty", "filled"])
def test_doctor_names_the_spp_files_folder(tmp_path, folder):
    """Doctor lists SPP's files folder beside its parameter tables (`spp_files`, as CAISO and IESO list theirs), naming
    `$CHATLMP_SPP_FILES`, the folder it reads, and whether any file is in it."""
    root = tmp_path / "spp-files"
    if folder == "filled":
        (root / "da-lmp-by-settlement-location").mkdir(parents=True)
        (root / "da-lmp-by-settlement-location" / "DA-LMP-SL-202611070100.csv").write_text("x\n")
    p = subprocess.run([str(CLI), "doctor"], env=sandbox_env(CHATLMP_PLUGINS=PLUGINS, CHATLMP_SPP_FILES=str(root)),
                       capture_output=True, text=True, timeout=300)
    d = json.loads(p.stdout)
    body = d if "inputs" in d else d["error"]["details"]
    row = next((i for i in body["inputs"] if i["id"] == "spp_files"), None)
    assert row is not None, [i["id"] for i in body["inputs"]]
    assert "CHATLMP_SPP_FILES" in row["get"] and "chatlmp spp import --files" in row["get"], row
    assert str(root) in row["path"], row
    assert row["present"] is (folder == "filled"), row


def test_without_the_markets_plugin_spp_cannot_load():
    p = subprocess.run([str(CLI), "doctor"], env=sandbox_env(CHATLMP_PLUGINS="chatlmp_spp.plugin"),
                       capture_output=True, text=True, timeout=300)
    assert "requires plug-in 'markets'" in p.stdout + p.stderr
