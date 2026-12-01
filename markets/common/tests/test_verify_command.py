"""`chatlmp markets verify --market <m>` exists once the markets plug-in loads (the plug-in lists
`chatlmp_markets.verify.command` among its commands), answers --help, and on a data folder with no case refuses with
the reason as a structured error, writing nothing. The verifier's own checks are tests/test_verify_report.py's."""
from __future__ import annotations

import json
import subprocess
import sys

import conftest as C

PLUGINS = "chatlmp_markets.plugin"


def cli(root, *args: str) -> subprocess.CompletedProcess:
    env = C.sandbox_env(CHATLMP_PLUGINS=PLUGINS, CHATLMP_DATA=str(root / "data"),
                        CHATLMP_AGENT_DATA=str(root / "agent"))
    for k in ("data", "agent"):
        (root / k).mkdir(parents=True, exist_ok=True)
    return subprocess.run([sys.executable, "-m", "chatlmp.agent.cli", *args], capture_output=True, text=True, env=env,
                          timeout=300, stdin=subprocess.DEVNULL)


def test_the_plugin_lists_the_verify_command():
    from chatlmp_markets.plugin import PLUGIN

    assert "chatlmp_markets.verify.command" in PLUGIN.commands


def test_markets_verify_is_a_command_with_help(tmp_path):
    listed = cli(tmp_path, "commands")
    assert listed.returncode == 0, listed.stderr[-2000:]
    rows = {c["command"]: c for c in json.loads(listed.stdout)["commands"]}
    assert "markets verify" in rows and rows["markets verify"]["plugin"] == "markets", sorted(rows)
    shown = cli(tmp_path, "markets", "verify", "--help")
    assert shown.returncode == 0 and "--market" in shown.stdout, shown.stderr[-2000:]


def test_without_a_case_it_refuses_with_the_reason_and_writes_nothing(tmp_path):
    p = cli(tmp_path, "markets", "verify", "--market", "pjm")
    assert p.returncode == 4 and "Traceback" not in p.stderr, (p.returncode, p.stdout[-2000:], p.stderr[-2000:])
    err = json.loads(p.stdout)["error"]
    # the interconnection's network is not here: the asset it needs is named, with its fetch and the local build (the
    # wording as the pins stand is test_verify_report's, both ways)
    assert err["code"] == "unavailable" and "east-osm" in err["message"] and err["fix"], err
    assert "markets fetch east`" in err["message"] and "markets build east" in err["message"], err
    assert "markets fetch east" in err["fix"] and "--case" in err["fix"], err
    assert not any((tmp_path / "data").rglob("*")), sorted((tmp_path / "data").rglob("*"))


def test_with_a_case_but_no_eia_files_it_refuses_before_solving(tmp_path):
    """Without the EIA and Census files the layers need, every area would keep the network's placeholder load: the
    command refuses up front, naming each default place, and writes nothing."""
    from chatlmp.osm_region.case import write_case
    from test_verify_report import _case

    write_case(_case(), tmp_path / "case")
    p = cli(tmp_path, "markets", "verify", "--market", "pjm", "--case", str(tmp_path / "case"))
    assert p.returncode == 4 and "Traceback" not in p.stderr, (p.returncode, p.stdout[-2000:], p.stderr[-2000:])
    err = json.loads(p.stdout)["error"]
    assert err["code"] == "unavailable" and "<data>/eia860/eia860*.zip" in err["message"], err
    assert "EIA930_BALANCE_*.csv" in err["message"] and "Gaz_counties" in err["message"], err
    assert not any((tmp_path / "data").rglob("*")), sorted((tmp_path / "data").rglob("*"))


def test_ercot_is_refused_with_its_own_verifier_named(tmp_path):
    """ERCOT is a case package with its own verifier (docs/markets/ercot.md): `markets verify` names it, never the
    shared build or inputs it would refuse."""
    p = cli(tmp_path, "markets", "verify", "--market", "ercot")
    assert p.returncode != 0 and "Traceback" not in p.stderr, (p.returncode, p.stdout[-2000:], p.stderr[-2000:])
    err = json.loads(p.stdout)["error"]
    assert err["code"] == "refused" and "python -m chatlmp_market_ercot verify" in err["fix"], err
    assert "--inputs" not in err["message"] + err["fix"], err
    assert not any((tmp_path / "data").rglob("*")), sorted((tmp_path / "data").rglob("*"))
