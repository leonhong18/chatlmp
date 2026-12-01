"""The plug-in: in process through the market registry, and through the real `chatlmp doctor` (a subprocess with
every Chat LMP path in the sandbox)."""
from __future__ import annotations

import json
import re
import subprocess
import sys
from pathlib import Path

from chatlmp_markets import registry
from conftest import ENV, sandbox_env

PLUGINS = "chatlmp_markets.plugin,chatlmp_ieso.plugin"


def test_the_plugin_record():
    from chatlmp_ieso.plugin import PLUGIN

    assert (PLUGIN.name, PLUGIN.requires) == ("ieso", ("markets",))
    assert PLUGIN.session_kinds == {}
    assert [p.id for p in PLUGIN.cases()] == ["ieso-osm", "ieso-ac-osm"]  # the network cases (`cases.py`)
    assert PLUGIN.commands == ("chatlmp_ieso.commands.ieso",)


def test_the_registry_finds_the_market(plugin_set):
    plugin_set(*PLUGINS.split(","))
    assert registry.ids() == ["ieso"] and registry.owners() == {"ieso": "ieso"}
    assert registry.get("ieso").title == "IESO (Ontario)"


def test_doctor_inputs_in_process(plugin_set):
    from chatlmp import inputs

    plugin_set(*PLUGINS.split(","))
    rows, features = inputs.report()
    mine = {r["id"]: r for r in rows if r["plugin"] == "ieso"}
    assert mine["ieso_params"]["present"] is True
    assert features["ieso.market"]["ready"] is True and features["markets.registry"]["ready"] is True


CLI = Path(sys.executable).with_name("chatlmp")


def test_doctor_lists_the_market():
    p = subprocess.run([str(CLI), "doctor", "--no-ui"], env=sandbox_env(CHATLMP_PLUGINS=PLUGINS),
                       capture_output=True, text=True, timeout=300)
    d = json.loads(p.stdout)
    body = d if "plugins" in d else d["error"]["details"]  # the sandbox has no case: doctor exits 4 on that alone
    assert p.returncode == 0 or d["error"]["code"] == "unavailable", (p.returncode, p.stderr[-2000:])
    assert all("no case is available" in x or "is not on PATH" in x for x in body["problems"]), body["problems"]
    assert [x["name"] for x in body["plugins"]] == ["markets", "ieso"]
    assert body["features"]["ieso.market"] == {**body["features"]["ieso.market"], "plugin": "ieso", "ready": True}
    assert body["features"]["markets.registry"]["ready"] is True
    inputs = {i["id"]: i for i in body["inputs"]}
    assert inputs["markets_packages"]["present"] and inputs["ieso_params"]["present"]
    assert inputs["ieso_params"]["plugin"] == "ieso"
    assert body["data"]["dir"] == ENV["CHATLMP_DATA"] and body["data"]["settings_file"] is None


def _doctor_inputs(**extra: str) -> dict:
    env = sandbox_env(CHATLMP_PLUGINS=PLUGINS, **extra)
    p = subprocess.run([str(CLI), "doctor", "--no-ui"], env=env, capture_output=True, text=True, timeout=300,
                       stdin=subprocess.DEVNULL)
    d = json.loads(p.stdout)
    return {i["id"]: i for i in (d if "plugins" in d else d["error"]["details"])["inputs"]}


def test_doctor_names_the_folder_iesos_data_ops_read(tmp_path):
    """Doctor's files input for IESO is the folder every IESO data op reads: `$CHATLMP_IESO_FILES`, else
    `$CHATLMP_DATA/ieso/files`; its fix says how files get in (downloaded by hand, then `ieso import`)."""
    import kit

    kit.write_world(tmp_path / "files")
    have = _doctor_inputs(CHATLMP_IESO_FILES=str(tmp_path / "files"))["ieso_archive"]
    assert have["present"] is True and have["plugin"] == "ieso" and have["path"] == str(tmp_path / "files"), have
    # a path from the repository root, at a heading that exists (the slug of "## Installing and pointing at data")
    assert have["doc"] == "markets/ieso/docs/guide/ieso.md#installing-and-pointing-at-data", have
    root = Path(__file__).resolve().parents[3]
    for doc in (have["doc"], _doctor_inputs()["ieso_params"]["doc"]):
        path, _, anchor = doc.partition("#")
        heads = [re.sub(r"[^a-z0-9 -]", "", h.lstrip("#").strip().lower()).replace(" ", "-")
                 for h in (root / path).read_text(encoding="utf-8").splitlines() if h.startswith("#")]
        assert anchor in heads, (doc, heads[:8])
    unset = _doctor_inputs()["ieso_archive"]
    assert unset["present"] is False and "chatlmp ieso import" in " ".join(unset["missing"]), unset
    assert unset["path"].endswith("/data/ieso/files"), unset  # under <data>/ieso, never <data>/markets/ieso
    assert "CHATLMP_IESO_FILES" in unset["get"] and "chatlmp ieso import" in unset["get"], unset
    (tmp_path / "empty").mkdir()
    empty = _doctor_inputs(CHATLMP_IESO_FILES=str(tmp_path / "empty"))["ieso_archive"]
    assert empty["present"] is False and "no IESO price file" in " ".join(empty["missing"]), empty
