"""The plug-in: in process through the market registry, and through the real `chatlmp doctor` (a subprocess with
every Chat LMP path in the sandbox)."""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

from conftest import ENV, PLUGINS, sandbox_env

CLI = Path(sys.executable).with_name("chatlmp")


def test_the_plugin_record():
    from chatlmp_miso.plugin import FEATURES, PLUGIN

    assert (PLUGIN.name, PLUGIN.requires) == ("miso", ("markets",))
    assert set(FEATURES) == {"miso.market"}
    assert PLUGIN.session_kinds == {}  # the `market` session kind is not a market package's


def test_registry_finds_miso(plugin_set):
    from chatlmp_markets import registry
    from chatlmp_miso.market import MARKET

    loaded = plugin_set(*PLUGINS.split(","))
    assert [p.name for p in loaded] == ["markets", "miso"]
    assert registry.ids() == ["miso"] and registry.get("miso") is MARKET
    assert registry.owners() == {"miso": "miso"}


def test_doctor_inputs_in_process(plugin_set, monkeypatch):
    from chatlmp import inputs

    plugin_set(*PLUGINS.split(","))
    monkeypatch.setattr(inputs, "_MERGED", None)
    rows, features = inputs.report()
    mine = {r["id"]: r for r in rows if r["plugin"] == "miso"}
    assert mine["miso_params"]["present"] is True
    assert features["miso.market"]["ready"] is True
    assert features["markets.registry"]["ready"] is True  # a market is registered
    monkeypatch.setattr(inputs, "_MERGED", None)


def _doctor(plugins: str) -> dict:
    p = subprocess.run([str(CLI), "doctor"], env=sandbox_env(CHATLMP_PLUGINS=plugins), capture_output=True,
                       text=True, timeout=300)
    d = json.loads(p.stdout)
    body = d if "plugins" in d else d["error"]["details"]
    # the sandbox has no case, so doctor may report that (and only that) as its problem
    allowed = ("no case is available", "is not on PATH")
    assert all(any(a in x for a in allowed) for x in body.get("problems", [])), body.get("problems")
    assert p.returncode == 0 or d["error"]["code"] == "unavailable", (p.returncode, p.stderr[-2000:])
    return body


def test_doctor_lists_the_market():
    d = _doctor(PLUGINS)
    assert [p["name"] for p in d["plugins"]] == ["markets", "miso"]
    miso = next(p for p in d["plugins"] if p["name"] == "miso")
    assert miso["module"] == "chatlmp_miso.plugin"
    assert d["features"]["miso.market"]["plugin"] == "miso" and d["features"]["miso.market"]["ready"] is True
    assert d["features"]["markets.registry"]["ready"] is True
    inp = {i["id"]: i for i in d["inputs"]}
    assert inp["miso_params"]["plugin"] == "miso" and inp["miso_params"]["present"] is True
    assert inp["markets_packages"]["present"] is True
    assert d["data"]["dir"] == ENV["CHATLMP_DATA"] and d["data"]["settings_file"] is None


def test_doctor_names_the_folder_miso_reads_before_anything_is_filed(tmp_path):
    """The shared `miso_archive` input reads `MarketData.archive()`: with nothing filed, doctor names the folder MISO
    reads (`<data dir>/miso/archive` by default), never that `$CHATLMP_MISO_ARCHIVE` is unset."""
    data = tmp_path / "data"
    env = sandbox_env(CHATLMP_PLUGINS=PLUGINS, CHATLMP_DATA=str(data))
    env.pop("CHATLMP_MISO_ARCHIVE", None)
    folder = str(data / "miso" / "archive")
    p = subprocess.run([str(CLI), "doctor"], env=env, capture_output=True, text=True, timeout=300)
    d = json.loads(p.stdout)
    d = d.get("error", {}).get("details", d)  # doctor answers with the report in an error when no case is available
    row = {i["id"]: i for i in d["inputs"]}["miso_archive"]
    assert row["path"] == folder and row["present"] is False, row
    assert any(folder in m for m in row["missing"]) and not any("unset" in m for m in row["missing"]), row


def test_doctor_without_markets_refuses_miso():
    p = subprocess.run([str(CLI), "doctor"], env=sandbox_env(CHATLMP_PLUGINS="chatlmp_miso.plugin"),
                       capture_output=True, text=True, timeout=300)
    assert "markets" in (p.stdout + p.stderr)
    assert p.returncode != 0
