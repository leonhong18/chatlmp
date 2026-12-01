"""`~` in a path setting means the home directory in every path variable, as it does in CHATLMP_DATA
(`config.env_path`): a settings-file line `CHATLMP_AGENT_DATA=~/x` used to make a folder literally named `~` under
whatever directory the process started in. Paths bind at import, so each check runs in a subprocess."""
import json
import subprocess
import sys

PROBE = """
import json
from chatlmp import config
from chatlmp.agent.store import agent_root
print(json.dumps({"agent": str(agent_root()), "basemap": str(config.basemap_path())}))
"""


def test_tilde_is_the_home_directory_in_the_agent_store_and_basemap_settings(env, tmp_path):
    home, cwd = tmp_path / "home", tmp_path / "cwd"
    home.mkdir()
    cwd.mkdir()
    (home / "tiles.pmtiles").write_bytes(b"x")
    settings = tmp_path / "settings.env"
    settings.write_text("CHATLMP_AGENT_DATA=~/agent-store\n")
    e = {k: v for k, v in env.items() if k not in ("CHATLMP_AGENT_DATA", "CHATLMP_BASEMAP")}
    e.update(HOME=str(home), CHATLMP_SETTINGS=str(settings), CHATLMP_BASEMAP="~/tiles.pmtiles")
    r = subprocess.run([sys.executable, "-c", PROBE], env=e, cwd=cwd, capture_output=True, text=True, timeout=120)
    assert r.returncode == 0, r.stderr[-2000:]
    got = json.loads(r.stdout.strip().splitlines()[-1])
    assert got == {"agent": str(home / "agent-store"), "basemap": str(home / "tiles.pmtiles")}
    assert not (cwd / "~").exists()
