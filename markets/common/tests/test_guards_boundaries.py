"""The package's boundary guards: what its files may name, the restricted-source rule of the research records, and what
the public layer imports, registers and shows. Synthetic records only.

What no file may name is checked two ways. The generic part runs everywhere: no home folder, no local file URL and no
e-mail address but an example domain's. A list of private words never sits in this repository, not even split or
bracketed to dodge a scan: it is read from a file outside it, named by `$CHATLMP_PRIVATE_WORDS`, the same list and
format the core's suite reads (the core's docs/testing.md: one word or phrase a line, `#` comments, `!<path>` leaving
out a folder, from the repository's root, that is never published), and that part is skipped when the variable is
unset. A failure names the files, never the word.

The layer's own surface is pinned the same generic way: every import under `src/` resolves to the standard library or a
declared dependency, the plug-in registers exactly the generic `markets.*` ops, its doctor inputs and features, and the
Markets view shows exactly the generic panels and calls only those ops. Anything else shows up as a difference, whatever
its name."""
from __future__ import annotations

import ast
import csv
import json
import os
import re
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path

import pytest

import conftest as C
from chatlmp_markets import research as rs

ROOT = Path(__file__).resolve().parents[1]
REPO = ROOT.parents[1]
SKIP_DIRS = {".git", ".venv", ".cache", "sandbox", "node_modules", "__pycache__", ".pytest_cache", ".hypothesis",
             "build", "dist"}


def _files() -> Iterator[tuple[Path, bytes]]:
    for d, dirs, files in os.walk(ROOT):
        dirs[:] = [x for x in dirs if x not in SKIP_DIRS and not x.endswith(".egg-info")]
        for f in files:
            p = Path(d) / f
            try:
                if p.stat().st_size > 20_000_000:
                    continue
                yield p, p.read_bytes()
            except OSError:
                continue


# ---- nothing private in any file ------------------------------------------------------------------------------------
PRIVATE_WORDS_ENV = "CHATLMP_PRIVATE_WORDS"  # the core's name (tests/test_no_private_paths.py `WORDS`)
# (assembled from parts, so this file does not match the core's own home-path check, tests/test_no_private_paths.py)
LOCAL = re.compile(rb"/" rb"Users/[A-Za-z]|/" rb"home/[a-z]|[A-Za-z]:\\" rb"Users\\|file:/{2}"
                   rb"|[A-Za-z0-9._%+-]+@(?!example\.)[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,}")


def test_no_file_names_a_home_folder_a_local_url_or_an_address():
    hits = [f"{p.relative_to(ROOT)}: {m.group().decode(errors='replace')}" for p, b in _files()
            for m in [LOCAL.search(b)] if m]
    assert hits == [], hits


def _private_words() -> tuple[list[bytes], tuple[Path, ...]]:
    """The list's words, lower-cased, and the folders its `!<path>` lines leave out (from the repository's root)."""
    name = os.environ.get(PRIVATE_WORDS_ENV, "").strip()
    if not name:
        pytest.skip(f"${PRIVATE_WORDS_ENV} is unset: the private word list is kept outside the repository")
    path = Path(name).expanduser().resolve()
    assert not path.is_relative_to(REPO.resolve()), f"${PRIVATE_WORDS_ENV} must name a file outside the repository"
    lines = [w.strip() for w in path.read_text(encoding="utf-8").splitlines()
             if w.strip() and not w.lstrip().startswith("#")]
    skip = tuple((REPO / w[1:].strip()).resolve() for w in lines if w.startswith("!") and w[1:].strip())
    words = [w.lower().encode() for w in lines if not w.startswith("!")]
    assert words, f"${PRIVATE_WORDS_ENV} names a file with no word in it"
    return words, skip


def test_no_file_names_a_private_word():
    words, skip = _private_words()
    hits = [f"{p.relative_to(ROOT)} (word {i + 1} of the list)" for p, b in _files()
            if not any(p.resolve().is_relative_to(s) for s in skip)
            for i, w in enumerate(words) if w in b.lower()]
    assert hits == [], hits


# ---- a restricted source is caught in any case and in any text column -------------------------------------------
BASE = dict(record_id="r1", element_type="line", from_station="A", to_station="B", kv="345", circuit_id="L1",
            length_mi="10", rating_normal_mva="900", rating_basis="stated rating", status="existing",
            source_kind="other", source_url="https://example.invalid/doc.pdf", source_title="A filing", quote="",
            confidence="high")
RULES = rs.RecordRules(market="toy", excluded={}, restricted=("MTEP", "restricted-doc.pdf"))


def _one(tmp_path, **kw):
    d = tmp_path / "ds" / "extract"
    d.mkdir(parents=True)
    with open(d / "elements.csv", "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(rs.COLUMNS)
        w.writerow([{**BASE, **kw}.get(c, "") for c in rs.COLUMNS])
    return rs.load_records([tmp_path / "ds"], RULES)


def _restricted(df) -> bool:
    """The row is barred as restricted: following the core's rule, a barred row is dropped in the
    reader and only counted, never returned flagged."""
    return df.empty and df.attrs["barred"] == {"ds": {"restricted": 1}}


def test_a_restricted_token_matches_in_any_case(tmp_path):
    """Token 'MTEP' and a URL path '/planning/mtep/...': the record was applied as a public source."""
    assert _restricted(_one(tmp_path, source_url="https://example.invalid/planning/mtep/appendix.pdf"))


@pytest.mark.parametrize("field", ["quote", "notes", "rating_basis", "source_kind", "owner"])
def test_a_restricted_document_named_in_any_text_column_is_not_re_admitted(tmp_path, field):
    """Only source_url, source_locator and source_title were searched, so a restricted document named in the quote,
    the notes or the rating basis came back in."""
    assert _restricted(_one(tmp_path, **{field: "from Restricted-Doc.PDF p. 4"}))


def test_a_record_naming_no_restricted_token_is_still_applied(tmp_path):
    df = _one(tmp_path, quote="345 kV line, 10 mi", notes="public filing")
    assert len(df) == 1 and df.iloc[0].applied and df.iloc[0].skip == "" and df.attrs["barred"] == {}


# ---- the public layer's surface: what it imports, registers and shows ---------------------------------------------
SRC = ROOT / "src" / "chatlmp_markets"
EXT = ROOT / "frontend-ext"
M = "chatlmp_markets.plugin"
OPS = sorted(f"markets.{n}" for n in ("backcast", "build", "constraints", "decompose", "fetch", "guide", "list", "losses",
                                       "mitigation", "nodes", "params", "sf", "verify"))
INPUTS = ["markets_packages"]
FEATURES = ["markets.registry"]
PANELS = ["prices", "constraints", "losses", "reserves", "scoreboard"]
SANDBOX_VARS = {"CHATLMP_SETTINGS", "CHATLMP_DATA", "CHATLMP_AGENT_DATA", "CHATLMP_PLUGINS"}
_REQ = re.compile(r"^\s*([A-Za-z0-9][A-Za-z0-9._-]*)")


def _norm(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def _declared() -> set[str]:
    """The distributions this package may import from: those its `pyproject.toml` declares and, through them, theirs
    (the core's own dependencies come with `chatlmp`). Extras are left out."""
    import tomllib
    from importlib import metadata

    todo = [_REQ.match(r)[1] for r in tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]["dependencies"]]
    seen: set[str] = set()
    while todo:
        d = _norm(todo.pop())
        if d in seen:
            continue
        seen.add(d)
        try:
            reqs = metadata.requires(d) or []
        except metadata.PackageNotFoundError:
            continue
        todo += [_REQ.match(r)[1] for r in reqs if "extra ==" not in r]
    return seen


def _imports(f: Path) -> Iterator[tuple[int, str]]:
    """(line, module) of every absolute import in a file: at the top, inside a function, or a literal
    `importlib.import_module("...")`."""
    for node in ast.walk(ast.parse(f.read_text(encoding="utf-8"), filename=str(f))):
        if isinstance(node, ast.Import):
            yield from ((node.lineno, a.name) for a in node.names)
        elif isinstance(node, ast.ImportFrom) and not node.level:
            yield node.lineno, node.module or ""
        elif (isinstance(node, ast.Call) and getattr(node.func, "attr", getattr(node.func, "id", None)) == "import_module"
              and node.args and isinstance(node.args[0], ast.Constant) and isinstance(node.args[0].value, str)
              and not node.args[0].value.startswith(".")):
            yield node.lineno, node.args[0].value


def test_every_import_under_src_is_the_standard_library_or_a_declared_dependency():
    from importlib import metadata

    dists = metadata.packages_distributions()
    allowed = _declared()
    assert {"chatlmp", "numpy", "pandas"} <= allowed, allowed  # the scan reads the real declaration
    hits = []
    for f in sorted(SRC.rglob("*.py")):
        for line, name in _imports(f):
            top = name.split(".")[0]
            if top in sys.stdlib_module_names or top in ("chatlmp", "chatlmp_markets"):
                continue
            if not {_norm(d) for d in dists.get(top, ())} & allowed:
                hits.append(f"{f.relative_to(ROOT)}:{line}: {name}")
    assert hits == [], hits


_REGISTERED = r"""
import json
from chatlmp import inputs
from chatlmp.agent.mcp import Server
from chatlmp.agent.ops import registry
rows, features = inputs.report()
print(json.dumps({"ops": sorted(registry()), "mcp": sorted(t["name"] for t in Server(None, all_tools=True).tool_list()),
                  "inputs": sorted(r["id"] for r in rows if r["plugin"] == "markets"),
                  "features": sorted(k for k, v in features.items() if v.get("plugin") == "markets")}))
"""


def _registered(plugins: str) -> dict:
    env = C.sandbox_env(CHATLMP_PLUGINS=plugins)
    p = subprocess.run([sys.executable, "-c", _REGISTERED], capture_output=True, text=True, env=env, timeout=300,
                       stdin=subprocess.DEVNULL)
    assert p.returncode == 0, p.stderr[-3000:]
    return json.loads(p.stdout.strip().splitlines()[-1])


def test_the_plugin_registers_exactly_the_generic_ops_inputs_and_features(tmp_path):
    """Against the core alone: the plug-in adds exactly the generic `markets.*` ops (and their MCP tools), one doctor
    input and its features; the test kit's sandbox sets only the sandbox's own variables."""
    from chatlmp.legacy import LEGACY_PREFIX, PREFIX

    from chatlmp_markets.testing import sandbox_env

    core, mine = _registered(""), _registered(M)
    assert sorted(set(mine["ops"]) - set(core["ops"])) == OPS and set(core["ops"]) <= set(mine["ops"])
    added = set(mine["mcp"]) - set(core["mcp"])
    assert added and added <= {n.replace(".", "_") for n in OPS}, sorted(added)  # no tool but a generic op's
    assert mine["inputs"] == INPUTS and mine["features"] == FEATURES, mine
    env = sandbox_env(tmp_path, M)
    assert {k for k in env if k.startswith((PREFIX, LEGACY_PREFIX))} == SANDBOX_VARS


def test_the_markets_view_shows_the_generic_panels_and_calls_only_markets_ops():
    state = (EXT / "state.ts").read_text(encoding="utf-8")
    assert re.findall(r"\{ id: '(\w+)', label:", state) == PANELS
    assert sorted(p.stem for p in (EXT / "panels").glob("*.tsx")) == sorted(["common", *PANELS])
    calls = {name for f in sorted(EXT.rglob("*")) if f.is_file() and f.suffix in (".ts", ".tsx", ".mjs")
             and "node_modules" not in f.parts
             for name in re.findall(r"\b(?:use)?[oO]p(?:<\w+>)?\(\s*['\"`]([^'\"`]+)['\"`]", f.read_text(encoding="utf-8"))}
    assert calls and calls <= set(OPS), sorted(calls)
