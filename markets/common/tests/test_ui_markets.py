"""The Markets view (frontend-ext/) against the core's frontend.

- **One view, one key** (the core's tests/test_ui_names.py rules, reused): the extension registers exactly the Markets
  view and no tool; its README's "Views and tools" table names it with its key; no key is used twice across the core
  and this extension, and none is a key the shell handles.
- **The core's typecheck and extension self-test** with `CHATLMP_UI_EXT` naming this extension, on the core checkout
  of this workspace (the repository root; frontend-ext/README.md "Checking it"). Skipped, with the reason, when its
  `node_modules` is absent. No network: npm runs only the installed tools.
"""
from __future__ import annotations

import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from chatlmp_markets.testing import core_root

ROOT = Path(__file__).resolve().parents[1]
EXT = ROOT / "frontend-ext"
try:
    CORE = core_root(ROOT)
except RuntimeError:
    CORE = ROOT / "no-core-checkout"
SRC = CORE / "frontend" / "src"
needs_src = pytest.mark.skipif(not SRC.is_dir(), reason="not inside a checkout of the core (no frontend/src)")


# ---- the core's parsing (tests/test_ui_names.py of the core) --------------------------------------------------------
def _blocks(text: str, fn: str) -> list[str]:
    out = []
    for m in re.finditer(rf"{fn}\(\{{", text):
        depth, i = 0, m.end() - 1
        for j in range(i, len(text)):
            depth += {"{": 1, "}": -1}.get(text[j], 0)
            if depth == 0:
                out.append(text[i:j + 1])
                break
    return out


def _field(block: str, name: str) -> str:
    m = re.search(rf"\b{name}: (['\"])(.*?)\1", block)
    assert m, f"{name} missing in {block[:80]}"
    return m.group(2)


def registry(files) -> list[dict]:
    things = []
    for f in files:
        text = f.read_text()
        for kind, fn in (("view", "registerPage"), ("tool", "registerTool")):
            for b in _blocks(text, fn):
                things.append({"id": _field(b, "id"), "title": _field(b, "title"), "key": _field(b, "key"), "kind": kind})
    return things


def readme_table(path: Path) -> list[dict]:
    sec = path.read_text().split("### Views and tools", 1)[1].split("\n#", 1)[0]
    rows = []
    for line in sec.splitlines():
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        if len(cells) >= 3 and cells[0].startswith("**"):
            rows.append({"title": cells[0].strip("*"), "key": cells[1].strip("`").lower(), "kind": cells[2]})
    return rows


def mine() -> list[dict]:
    return registry(sorted(EXT.rglob("*.tsx")))


def core_keys() -> tuple[dict[str, str], set[str]]:
    """The core's view and tool keys (key -> title, its pages, tools and the shell's own Network view) and the keys the
    shell handles itself, read from the checkout's frontend sources."""
    shell = (SRC / "pages" / "shell.tsx").read_text()
    net = re.search(r"\{ id: 'network', title: '([^']+)', key: '(\w)'", shell)
    files = [*sorted((SRC / "pages").glob("*.tsx")), *sorted((SRC / "tools").glob("*.tsx"))]
    live = {t["key"]: t["title"] for t in registry(files)} | {net.group(2): net.group(1)}
    line = re.search(r"for \(const k of \[(.*)\]\) claim\('shortcut'", shell).group(1)
    return live, set(re.findall(r"'(.*?)'", line)) - {net.group(2)}


# ---- the keymap ---------------------------------------------------------------------------------------------------
def test_one_markets_view_and_no_tool():
    assert [(t["id"], t["kind"]) for t in mine()] == [("markets", "view")]
    assert "registerTool(" not in "".join(f.read_text() for f in EXT.rglob("*.ts*"))


def test_the_readme_table_names_it_with_its_key():
    reg = {(t["title"], t["key"], t["kind"]) for t in mine()}
    table = {(r["title"], r["key"], r["kind"]) for r in readme_table(EXT / "README.md")}
    assert reg == table, f"only in the code: {sorted(reg - table)}; only in the README: {sorted(table - reg)}"


@needs_src
def test_the_key_is_free_in_the_core():
    keys, shell = core_keys()
    assert keys and shell, "the core's keys could not be read from its frontend sources"
    for t in mine():
        assert len(t["key"]) == 1, t
        assert t["key"] not in shell, f"{t['title']}: {t['key']!r} is a key the shell handles"
        assert t["key"] not in keys, f"{t['title']}: {t['key']!r} is the core's {keys.get(t['key'])}"
        assert t["title"] not in keys.values(), f"{t['title']}: the core already has a view or tool of that name"
    every = list(keys) + [t["key"] for t in mine()]
    assert len(every) == len(set(every))


# ---- the core's typecheck and self-test with the extension --------------------------------------------------------
def _npm(script: str, ext: str) -> subprocess.CompletedProcess:
    env = {k: v for k, v in os.environ.items() if not k.startswith("CHATLMP_")}
    env.update(CHATLMP_UI_EXT=ext, npm_config_offline="true", npm_config_update_notifier="false")
    return subprocess.run([shutil.which("npm") or "npm", "--prefix", str(CORE / "frontend"), "run", script],
                          capture_output=True, text=True, env=env, timeout=600, stdin=subprocess.DEVNULL)


needs_core = pytest.mark.skipif(not (CORE / "frontend" / "node_modules").is_dir() or not shutil.which("npm"),
                                reason="the core's frontend is not installed (npm --prefix frontend ci; "
                                       "frontend-ext/README.md, \"Checking it\")")


@needs_core
def test_core_typecheck_with_the_extension():
    p = _npm("typecheck", str(EXT))
    assert p.returncode == 0, p.stdout[-4000:] + p.stderr[-2000:]
    assert "chatlmp-markets-ui" in p.stdout


@needs_core
def test_core_extension_selftest_loads_it_without_a_conflict():
    p = _npm("test:ext", str(EXT))
    assert p.returncode == 0, p.stdout[-4000:] + p.stderr[-2000:]
    assert "ext-selftest: all passed" in p.stdout
    real = next(line for line in p.stdout.splitlines() if "CHATLMP_UI_EXT loads with no conflict" in line)
    assert '"markets"' in real and '"chatlmp-markets-ui"' in real
