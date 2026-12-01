"""Where settings come from (config.py): the environment, then the per-user settings file, then the defaults.

Each case runs in its own interpreter: config binds its paths at import, and loading a settings file sets variables.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys

PROBE = ("import json; from chatlmp import config as c; print(json.dumps({'data': str(c.DATA), "
         "'from_settings': sorted(c.FROM_SETTINGS), 'settings': c.SETTINGS_FILE and str(c.SETTINGS_FILE)}))")
OURS = ("CHATLMP_DATA", "CHATLMP_SETTINGS", "CHATLMP_EXAMPLE_INPUT")


def probe(tmp_path, **env) -> dict:
    base = {k: v for k, v in os.environ.items() if k not in OURS}
    base.update(HOME=str(tmp_path / "home"), XDG_CONFIG_HOME=str(tmp_path / "xdg-config"),
                XDG_DATA_HOME=str(tmp_path / "xdg-data"))
    out = subprocess.run([sys.executable, "-c", PROBE], env={**base, **env}, capture_output=True, text=True,
                         check=True)
    return json.loads(out.stdout)


def test_defaults_name_no_private_path(tmp_path):
    got = probe(tmp_path)
    assert got["data"].startswith(str(tmp_path)) and got["data"].endswith("chatlmp")
    assert got["settings"].startswith(str(tmp_path)) and got["settings"].endswith("settings.env")


def test_settings_file_fills_unset_variables_only(tmp_path):
    f = tmp_path / "settings.env"
    f.write_text(f"CHATLMP_DATA={tmp_path / 'from-file'}\n# a comment\n"
                 f"CHATLMP_EXAMPLE_INPUT={tmp_path / 'input'}\n")
    got = probe(tmp_path, CHATLMP_SETTINGS=str(f))
    assert got["data"] == str(tmp_path / "from-file")
    assert got["from_settings"] == ["CHATLMP_DATA", "CHATLMP_EXAMPLE_INPUT"]
    got = probe(tmp_path, CHATLMP_SETTINGS=str(f), CHATLMP_DATA=str(tmp_path / "from-env"))
    assert got["data"] == str(tmp_path / "from-env")  # the environment wins
    assert got["from_settings"] == ["CHATLMP_EXAMPLE_INPUT"]


def test_empty_settings_turns_the_file_off(tmp_path):
    got = probe(tmp_path, CHATLMP_SETTINGS="")
    assert got["settings"] is None and got["from_settings"] == []
