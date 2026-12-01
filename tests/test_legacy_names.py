"""The earlier name's compatibility paths (packages/solver/src/chatlmp/legacy.py, docs/architecture.md "Earlier
names"): variables, the settings file and the default data directory under the earlier name keep working until 0.2.0,
every module that reads a variable imports `chatlmp.config` (which adopts the earlier names) first, and nothing else
in the tree carries that name.

Settings and paths bind at import, so each probe runs in a fresh interpreter.
"""
from __future__ import annotations

import ast
import json
import os
import re
import subprocess
import sys
import tomllib
from pathlib import Path

import pytest

from chatlmp import brand, legacy
from chatlmp.testing import names

import components as C

COMPONENT = "product"  # tests/components.py
REPO = Path(__file__).resolve().parents[1]

PROBE = r'''
import json, os
from platformdirs import user_config_dir, user_data_dir
from chatlmp import brand, config, legacy
dirs = {f"{kind.__name__}:{name}": kind(name, appauthor=False)
        for kind in (user_config_dir, user_data_dir) for name in (brand.COMMAND, legacy.LEGACY_COMMAND)}
print(json.dumps({"settings": str(config.SETTINGS_FILE), "data": str(config.DATA), "from_settings": config.FROM_SETTINGS,
                  "unread": config.UNREAD_LEGACY_SETTINGS and str(config.UNREAD_LEGACY_SETTINGS), "adopted": legacy.ADOPTED, "dirs": dirs, "env": {k: v for k, v in os.environ.items()
                                                                   if k.startswith((legacy.PREFIX, legacy.LEGACY_PREFIX))}}))
'''


def _probe(home: Path, **env: str) -> dict:
    """config as a fresh process resolves it with `home` as the user's home (every platform's per-user directories
    under it) and only `env` among the product's variables."""
    base = {k: v for k, v in os.environ.items() if not k.startswith((legacy.PREFIX, legacy.LEGACY_PREFIX))}
    base.update(HOME=str(home), XDG_CONFIG_HOME=str(home / ".config"), XDG_DATA_HOME=str(home / ".local" / "share"),
                **env)
    out = subprocess.run([sys.executable, "-c", PROBE], env=base, cwd=REPO, capture_output=True, text=True, timeout=60)
    assert out.returncode == 0, out.stderr
    return json.loads(out.stdout)


def _user_dir(home: Path, kind: str, name: str) -> Path:
    """The per-user directory platformdirs gives a fresh process with `home` as the home directory."""
    d = Path(_probe(home, CHATLMP_SETTINGS="")["dirs"][f"user_{kind}_dir:{name}"])
    assert d.is_relative_to(home)
    return d


def test_adopt_moves_each_earlier_variable_to_its_new_name():
    environ = {"GRID_STUDIO_WORKERS": "3", "GRID_STUDIO_DATA": "/old", "CHATLMP_DATA": "/new", "OTHER": "x"}
    assert legacy.adopt(environ) == {"CHATLMP_WORKERS": "GRID_STUDIO_WORKERS"}
    # the new name wins, and no earlier name is left for a child process to adopt after a test unsets the new one
    assert environ == {"CHATLMP_WORKERS": "3", "CHATLMP_DATA": "/new", "OTHER": "x"}
    assert legacy.new_name("GRID_STUDIO_BASEMAP_SOURCE") == "CHATLMP_BASEMAP_SOURCE"
    assert legacy.new_name("PATH") == "PATH"


def test_variables_under_the_earlier_name_are_read(tmp_path):
    got = _probe(tmp_path, GRID_STUDIO_DATA=str(tmp_path / "data"), GRID_STUDIO_SETTINGS="")
    assert got["data"] == str(tmp_path / "data")
    assert got["env"] == {"CHATLMP_DATA": str(tmp_path / "data"), "CHATLMP_SETTINGS": ""}
    assert got["adopted"] == {"CHATLMP_DATA": "GRID_STUDIO_DATA", "CHATLMP_SETTINGS": "GRID_STUDIO_SETTINGS"}
    both = _probe(tmp_path, GRID_STUDIO_DATA=str(tmp_path / "old"), CHATLMP_DATA=str(tmp_path / "new"),
                  CHATLMP_SETTINGS="")
    assert both["data"] == str(tmp_path / "new") and both["adopted"] == {}


def test_the_settings_file_under_the_earlier_name_is_read_until_a_new_one_exists(tmp_path):
    old = _user_dir(tmp_path, "config", legacy.LEGACY_COMMAND) / "settings.env"
    old.parent.mkdir(parents=True)
    old.write_text(f"GRID_STUDIO_DATA={tmp_path / 'from-old'}\nGRID_STUDIO_WORKERS=3\nCHATLMP_WORKERS=5\n")
    got = _probe(tmp_path)
    assert got["settings"] == str(old) and got["data"] == str(tmp_path / "from-old")
    # an earlier-name line sets the new name, and the file's own new-name line wins over it
    assert got["from_settings"] == {"CHATLMP_DATA": str(tmp_path / "from-old"), "CHATLMP_WORKERS": "5"}
    assert got["adopted"] == {"CHATLMP_DATA": "GRID_STUDIO_DATA"}
    # the environment still beats the file, under either name
    assert _probe(tmp_path, GRID_STUDIO_DATA=str(tmp_path / "env"))["data"] == str(tmp_path / "env")

    new = _user_dir(tmp_path, "config", brand.COMMAND) / "settings.env"
    new.parent.mkdir(parents=True, exist_ok=True)
    new.write_text(f"CHATLMP_DATA={tmp_path / 'from-new'}\n")
    got = _probe(tmp_path)
    assert got["settings"] == str(new) and got["data"] == str(tmp_path / "from-new") and got["adopted"] == {}


def test_the_default_data_directory_under_the_earlier_name_is_used_while_it_alone_has_cases(tmp_path):
    new, old = _user_dir(tmp_path, "data", brand.COMMAND), _user_dir(tmp_path, "data", legacy.LEGACY_COMMAND)
    assert _probe(tmp_path, CHATLMP_SETTINGS="")["data"] == str(new)
    old.mkdir(parents=True)  # (on macOS the settings file's directory: no cases, so not a data directory)
    assert _probe(tmp_path, CHATLMP_SETTINGS="")["data"] == str(new)
    (old / "cases").mkdir()
    assert _probe(tmp_path, CHATLMP_SETTINGS="")["data"] == str(old)
    # the new directory holding only a moved settings.env (on macOS and Windows the settings file and the data share
    # one folder): the data stays in the old directory
    new.mkdir(parents=True)
    (new / "settings.env").write_text("")
    assert _probe(tmp_path, CHATLMP_SETTINGS="")["data"] == str(old)
    assert _probe(tmp_path)["data"] == str(old)
    (new / "cases").mkdir()
    assert _probe(tmp_path, CHATLMP_SETTINGS="")["data"] == str(new)


def test_doctor_says_when_the_earlier_settings_file_is_no_longer_read(tmp_path, env):
    """Both settings files exist: the new one is read and the earlier one ignored, and doctor says so."""
    old = _user_dir(tmp_path, "config", legacy.LEGACY_COMMAND) / "settings.env"
    new = _user_dir(tmp_path, "config", brand.COMMAND) / "settings.env"
    for f in (old, new):
        f.parent.mkdir(parents=True, exist_ok=True)
    old.write_text("GRID_STUDIO_WORKERS=3\n")
    assert _probe(tmp_path)["settings"] == str(old)
    new.write_text("")
    got = _probe(tmp_path)
    assert got["settings"] == str(new) and got["from_settings"] == {} and got["unread"] == str(old)
    assert _probe(tmp_path, CHATLMP_SETTINGS=str(new))["unread"] is None  # a named file is a choice, not a migration
    env = {k: v for k, v in env.items() if k != "CHATLMP_SETTINGS"}
    env.update(HOME=str(tmp_path), XDG_CONFIG_HOME=str(tmp_path / ".config"),
               XDG_DATA_HOME=str(tmp_path / ".local" / "share"))
    out = subprocess.run([str(_script(brand.COMMAND)), "doctor", "--no-ui"], env=env, cwd=REPO, capture_output=True,
                         text=True, timeout=120)
    doc = json.loads(out.stdout)
    if "error" in doc:
        pytest.skip(f"no case in the session's data: {doc['error']['message']}")
    assert any(str(old) in n and "no longer read" in n for n in doc["next"]), doc["next"]


def _script(name: str) -> Path:
    exe = Path(sys.executable).parent / name
    if not exe.exists():
        pytest.skip("console scripts not installed (uv sync)")
    return exe


@pytest.mark.cases("texas2k")
def test_doctor_names_the_earlier_names_in_use(env):
    env = dict(env, CHATLMP_SETTINGS="")
    env["GRID_STUDIO_WORKERS"] = env.pop("CHATLMP_WORKERS")
    out = subprocess.run([str(_script(brand.COMMAND)), "doctor", "--no-ui"], env=env, cwd=REPO, capture_output=True,
                         text=True, timeout=120)
    doc = json.loads(out.stdout)
    assert doc["data"]["earlier_names"] == {"CHATLMP_WORKERS": "GRID_STUDIO_WORKERS"}
    assert doc["workers"]["count"] == 2 and doc["ok"]
    assert any("GRID_STUDIO_WORKERS" in n and "CHATLMP_WORKERS" in n for n in doc["next"])


def test_the_earlier_command_runs_the_cli_with_a_note(env):
    out = subprocess.run([str(_script(legacy.LEGACY_COMMAND)), "version"], env=env, cwd=REPO, capture_output=True,
                         text=True, timeout=120)
    assert out.returncode == 0 and json.loads(out.stdout)["cli"] == brand.COMMAND
    assert "deprecated" in out.stderr and brand.COMMAND in out.stderr


@pytest.mark.parametrize("args", [["no-such-command"], ["dc", "--case", "no-such-case"]])
def test_the_earlier_command_keeps_the_exit_codes(env, args):
    """Scripts read the documented exit codes (2 usage, 3 not found, ...): the alias passes them through."""
    codes = []
    for name in (brand.COMMAND, legacy.LEGACY_COMMAND):
        out = subprocess.run([str(_script(name)), *args], env=env, cwd=REPO, capture_output=True, text=True,
                             timeout=120)
        codes.append(out.returncode)
        assert "error" in json.loads(out.stdout)
    assert codes[0] != 0 and codes[0] == codes[1]


# ---- every module that reads a CHATLMP_* variable imports chatlmp.config first ---------------------------------------
# Importing config adopts the earlier names (`legacy.adopt`) and reads the settings file; the namespace has no
# `chatlmp/__init__.py` to do it, so a module that read a variable without importing config first would miss a setting
# made under the earlier name or in the settings file. Exempt: config itself, the two modules it imports, and the test
# machinery (which sets the variables for the processes it starts).
CONFIG_FIRST_EXEMPT = ("chatlmp.config", "chatlmp.legacy", "chatlmp.brand")


def _variable_reads(tree: ast.Module) -> list[tuple[int, str]]:
    """(line, name), sorted, for every read of an environment variable named by a literal `CHATLMP_…`, written in the
    call or bound to a module-level constant (`VAR = "CHATLMP_…"`): `os.environ.get(…)`, `os.environ[…]`,
    `os.getenv(…)` and `… in os.environ` (also through `from os import …`)."""
    environ, getenv, consts = set(), set(), {}
    for node in tree.body:
        if isinstance(node, ast.ImportFrom) and node.module == "os":
            environ |= {a.asname or a.name for a in node.names if a.name == "environ"}
            getenv |= {a.asname or a.name for a in node.names if a.name == "getenv"}
        elif isinstance(node, (ast.Assign, ast.AnnAssign)) and isinstance(node.value, ast.Constant) \
                and isinstance(node.value.value, str):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            consts |= {t.id: node.value.value for t in targets if isinstance(t, ast.Name)}

    def is_os(node: ast.AST, attr: str) -> bool:
        return isinstance(node, ast.Attribute) and node.attr == attr and isinstance(node.value, ast.Name) \
            and node.value.id == "os"

    def is_environ(node: ast.AST) -> bool:
        return is_os(node, "environ") or (isinstance(node, ast.Name) and node.id in environ)

    def literal(node: ast.AST) -> str | None:
        value = node.value if isinstance(node, ast.Constant) else \
            consts.get(node.id) if isinstance(node, ast.Name) else None
        return value if isinstance(value, str) and value.startswith("CHATLMP_") else None

    out = []
    for node in ast.walk(tree):
        name = None
        if isinstance(node, ast.Call) and node.args:
            f = node.func
            if (isinstance(f, ast.Attribute) and f.attr == "get" and is_environ(f.value)) or is_os(f, "getenv") \
                    or (isinstance(f, ast.Name) and f.id in getenv):
                name = literal(node.args[0])
        elif isinstance(node, ast.Subscript) and isinstance(node.ctx, ast.Load) and is_environ(node.value):
            name = literal(node.slice)
        elif isinstance(node, ast.Compare) and len(node.ops) == 1 and isinstance(node.ops[0], (ast.In, ast.NotIn)) \
                and is_environ(node.comparators[0]):
            name = literal(node.left)
        if name:
            out.append((node.lineno, name))
    return sorted(out)


def test_the_variable_scan_sees_each_way_of_reading_one():
    src = ('import os\nfrom os import environ as env, getenv\nos.environ.get("CHATLMP_A")\nos.environ["CHATLMP_B"]\n'
           'os.getenv("CHATLMP_C", "")\n"CHATLMP_D" not in os.environ\nenv.get("CHATLMP_E")\ngetenv("CHATLMP_F")\n'
           'VAR = "CHATLMP_G"\nos.environ[VAR]\nos.environ["CHATLMP_H"] = "1"\nos.environ.get("PATH")\n')
    assert _variable_reads(ast.parse(src)) == [(3, "CHATLMP_A"), (4, "CHATLMP_B"), (5, "CHATLMP_C"), (6, "CHATLMP_D"),
                                               (7, "CHATLMP_E"), (8, "CHATLMP_F"), (10, "CHATLMP_G")]


def test_every_module_that_reads_a_variable_imports_config_first():
    """A top-level import of `chatlmp.config` (`from .. import config`, `from .config import X`, `import
    chatlmp.config`, ...) above the module's first read of a `CHATLMP_*` variable."""
    found, seen = [], 0
    for comp in C.ORDER:
        for mod, path in C.modules(comp).items():
            if mod in CONFIG_FIRST_EXEMPT or mod == "chatlmp.testing" or mod.startswith("chatlmp.testing."):
                continue
            tree = ast.parse(path.read_text(), str(path))
            reads = _variable_reads(tree)
            if not reads:
                continue
            seen += 1
            top = {n.lineno for n in tree.body if isinstance(n, (ast.Import, ast.ImportFrom))}
            first = min((line for name, line in C.imports(mod, path) if name == "chatlmp.config" and line in top),
                        default=None)
            if first is None or first > reads[0][0]:
                found.append(f"{path.relative_to(REPO)}:{reads[0][0]}: reads {reads[0][1]} "
                             + ("without a top-level import of chatlmp.config" if first is None
                                else f"above its import of chatlmp.config (line {first})"))
    assert seen, "the scan found no module that reads a CHATLMP_* variable"
    assert not found, "a module reads a variable before config adopts the earlier names:\n" + "\n".join(found)


# The compatibility paths themselves, and the record of the rename: the only places the earlier name may appear in this
# repository's core files. A file maps to None when all of it may, or to the pattern of the one passage that may (the
# rest of it may not). A project kept inside the repository but outside its workspace (`nested_projects`) checks its
# own files against its own list, in its own suite (chatlmp.testing.names).
CORE_ALLOWED = {
    "CHANGELOG.md": re.compile(r"^### Renamed\n.*?(?=^### )", re.M | re.S),  # the rename note
    "docs/architecture.md": re.compile(r"^### Earlier names\n.*?(?=^##)", re.M | re.S),
    "AGENTS.md": re.compile(r"the earlier name's deprecated fallbacks.*?outside its allowlist\.", re.S),
    "packages/solver/src/chatlmp/legacy.py": None,
    "pyproject.toml": re.compile(r'^gridstudio = "chatlmp\.agent\.cli:legacy_main"$', re.M),  # its console script
    "tests/test_legacy_names.py": None,
    "frontend/src/store.ts": None, "frontend/vite.config.ts": None, "tests/e2e/run_sharded.sh": None,
}


def nested_projects(repo: Path = REPO) -> tuple[str, ...]:
    """The folders (`dir/`) of the projects kept inside this repository that are not members of its workspace: a
    tracked `pyproject.toml` below the root, outside `[tool.uv.workspace] members`. Each is its own project, with its
    own suite and its own allowlist; a repository without any (the public core) has none."""
    members = tomllib.loads((repo / "pyproject.toml").read_text())["tool"]["uv"]["workspace"]["members"]
    own = {repo.resolve(), *(p.resolve() for m in members for p in repo.glob(m))}
    found = {Path(rel).parent for rel in names.tracked(repo) if Path(rel).name == "pyproject.toml"}
    return tuple(sorted(f"{d.as_posix()}/" for d in found if (repo / d).resolve() not in own))


def core_allowed(repo: Path = REPO) -> dict:
    """The core's allowlist for the files it checks: CORE_ALLOWED, with every file of a nested project left to that
    project's own check."""
    nested = nested_projects(repo)
    return {**CORE_ALLOWED, **{rel: None for rel in names.tracked(repo) if nested and rel.startswith(nested)}}


def test_nested_projects_are_the_ones_outside_the_workspace(tmp_path):
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    files = []
    for d in ("", "packages/a/", "packages/b/", "frontend/", "plug/", "tools/rec/"):
        (tmp_path / d).mkdir(parents=True, exist_ok=True)
        (tmp_path / d / "pyproject.toml").write_text('[tool.uv.workspace]\nmembers = ["packages/*", "frontend"]\n')
        files.append(f"{d}pyproject.toml")
    (tmp_path / "plug" / "notes.md").write_text("x\n")
    subprocess.run(["git", "add", "--", *files, "plug/notes.md"], cwd=tmp_path, check=True)
    assert nested_projects(tmp_path) == ("plug/", "tools/rec/")
    allowed = core_allowed(tmp_path)
    assert allowed["plug/notes.md"] is None and allowed["tools/rec/pyproject.toml"] is None
    assert "packages/a/pyproject.toml" not in allowed and "frontend/pyproject.toml" not in allowed
    assert allowed["pyproject.toml"] is CORE_ALLOWED["pyproject.toml"]  # the root's own entry, unchanged


def test_the_earlier_name_appears_only_in_the_compatibility_paths():
    if not (REPO / ".git").exists():
        pytest.skip("not a git checkout (git ls-files needs one)")
    found = names.hits(REPO, core_allowed())
    assert not found, "the earlier name outside the compatibility paths:\n" + "\n".join(found)


def test_the_allowlist_has_no_dead_entries():
    assert names.dead(REPO, CORE_ALLOWED) == [], "the earlier name is no longer there: drop these allowlist entries"
