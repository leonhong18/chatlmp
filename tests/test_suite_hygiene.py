"""The suite's own hygiene: what one test module does must not change what another sees; and the components' lines
(docs/architecture.md, "Components"): imports point down the component order, each component declares what it
imports, `chatlmp` stays one namespace over the components' folders, and the run-cache key covers all of them.

A module that sets the process environment at import time sets it for every module collected after it, for the
whole session (collection imports every module before any test runs), so a module run alone sees a different
environment from the same module in a full run. Only `tests/conftest.py` sets the session's environment; a module
that needs a setting of its own sets it in a fixture and puts it back."""
import ast
import sys
from pathlib import Path

import components as C

COMPONENT = "product"  # the repository's own lines (tests/components.py)
TESTS = Path(__file__).resolve().parent
MUTATORS = {"update", "setdefault", "pop", "popitem", "clear", "__setitem__", "__delitem__"}


def _environ_names(tree: ast.Module) -> set[str]:
    """Names bound to `os.environ` at module level (`from os import environ [as e]`)."""
    names = set()
    for node in tree.body:
        if isinstance(node, ast.ImportFrom) and node.module == "os":
            names |= {a.asname or a.name for a in node.names if a.name == "environ"}
    return names


def _is_environ(node: ast.AST, names: set[str]) -> bool:
    if isinstance(node, ast.Attribute):
        return node.attr == "environ" and isinstance(node.value, ast.Name) and node.value.id == "os"
    return isinstance(node, ast.Name) and node.id in names


def _import_time(node: ast.AST):
    """Every node that runs when the module is imported: all of it but function and lambda bodies (a class body runs
    at import; its methods do not)."""
    for child in ast.iter_child_nodes(node):
        if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
            continue
        yield child
        yield from _import_time(child)


def env_writes(source: str) -> list[int]:
    """Line numbers of import-time statements that change `os.environ`."""
    tree = ast.parse(source)
    names = _environ_names(tree)
    out = []
    for node in _import_time(tree):
        if isinstance(node, ast.Subscript) and isinstance(node.ctx, (ast.Store, ast.Del)) and _is_environ(node.value, names):
            out.append(node.lineno)
        elif isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
            f = node.func
            if (f.attr in MUTATORS and _is_environ(f.value, names)) or \
                    (f.attr in ("putenv", "unsetenv") and isinstance(f.value, ast.Name) and f.value.id == "os"):
                out.append(node.lineno)
    return sorted(set(out))


def test_the_check_sees_nested_and_aliased_writes():
    caught = ['if True:\n    os.environ["A"] = "1"\n', 'try:\n    os.environ.setdefault("A", "1")\nexcept Exception:\n    pass\n',
              'if True:\n    def f():\n        pass\n    os.environ.update(A="1")\n', 'from os import environ\nenviron["A"] = "1"\n',
              'from os import environ as E\ndel E["A"]\n', 'class T:\n    os.environ["A"] = "1"\n', 'os.putenv("A", "1")\n']
    for src in caught:
        assert env_writes("import os\n" + src), src
    fine = ['def f():\n    os.environ["A"] = "1"\n', 'x = os.environ.get("A")\n', 'f = lambda: os.environ.pop("A")\n',
            'class T:\n    def setup_method(self):\n        os.environ["A"] = "1"\n']
    for src in fine:
        assert not env_writes("import os\n" + src), src


def test_no_module_sets_the_environment_at_import():
    found = [f"{p.relative_to(TESTS)}:{n}" for p in sorted(TESTS.rglob("test_*.py")) for n in env_writes(p.read_text())]
    assert not found, f"set the environment in a fixture that restores it, not at import: {found}"


def test_a_developers_server_settings_do_not_change_the_suite(env, tmp_path):
    """scripts/dev's ports and the API guard's extra origins are a developer's shell settings (or settings-file
    entries), not the suite's: the guard tests pin the default UI origin, so with another port set they would refuse it.
    The conftest sets the defaults before anything imports the app."""
    import subprocess
    import sys

    shell = dict(env, CHATLMP_UI_PORT="5213", CHATLMP_API_PORT="8913",
                 CHATLMP_ALLOWED_ORIGINS="http://127.0.0.1:9999", CHATLMP_TEST_ROOT=str(tmp_path))
    p = subprocess.run([sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "-o", "addopts=",
                        str(TESTS / "test_api_guard.py")], env=shell, cwd=TESTS.parent, capture_output=True, text=True,
                       timeout=600)
    assert p.returncode == 0, p.stdout[-3000:]


# ---- the public/private line -----------------------------------------------------------------------------------------
REPO = TESTS.parent


def local_modules() -> set[str]:
    """The names a core test may import as its own helpers: every module under tests/ (the suite puts tests/ on
    sys.path, and a test may add one of its folders) and each folder of tests/ itself (a package: `fixtures.…`)."""
    return {p.stem for p in TESTS.rglob("*.py")} | {p.name for p in TESTS.iterdir() if p.is_dir()} - {"__pycache__"}


def foreign(top: str, local: set[str]) -> bool:
    """Whether a top-level module name is none of the standard library, the core's (`chatlmp`, the UI's package), a
    helper under tests/ and an installed package: a helper of another suite (a plug-in's), found only when that suite's
    folder is on sys.path."""
    if top in sys.stdlib_module_names or top == "__future__" or top in local:
        return False
    return C.component_of(top) is None and not C._distributions().get(top)


def plugin_modules() -> tuple[str, ...]:
    """The module prefixes of every installed plug-in (its `packages`), and its sandbox extension's module: whatever
    `CHATLMP_PLUGINS` loads, a public test may import none of them."""
    import importlib
    from importlib.metadata import entry_points

    from chatlmp import plugins
    from chatlmp.testing import sandbox

    out = []
    for ep in entry_points(group=plugins.GROUP):
        mod, _, attr = ep.value.partition(":")
        p = getattr(importlib.import_module(mod), attr or "PLUGIN")
        out += [*p.prefixes(), mod]
    out += [ep.value.partition(":")[0] for ep in entry_points(group=sandbox.GROUP)]
    return tuple(dict.fromkeys(out))


def private_uses(source: str, private: tuple[str, ...], local: set[str]) -> list[str]:
    """`line: what` for each import of a private module (an installed plug-in's, or a `foreign` one: another suite's
    helper) anywhere in the file, unless it is optional (inside a `try` that catches ImportError), and each `plugins`
    marker."""
    tree, out = ast.parse(source), []
    optional = set()
    missing = ("ImportError", "ModuleNotFoundError")
    for node in ast.walk(tree):
        if isinstance(node, ast.Try) and any(isinstance(h.type, ast.Name) and h.type.id in missing
                                             for h in node.handlers):
            optional |= {id(n) for b in node.body for n in ast.walk(b)}
    for node in ast.walk(tree):
        names = []
        if isinstance(node, ast.Import):
            names = [a.name for a in node.names]
        elif isinstance(node, ast.ImportFrom) and node.module and not node.level:
            names = [node.module, *(f"{node.module}.{a.name}" for a in node.names)]
        if id(node) not in optional:
            for n in names:
                if foreign(n.split(".")[0], local) or any(n == p or n.startswith(p + ".") for p in private):
                    out.append(f"{node.lineno}: imports {n}")
                    break
        if isinstance(node, ast.Attribute) and node.attr == "plugins" and isinstance(node.value, ast.Attribute) \
                and node.value.attr == "mark":
            out.append(f"{node.lineno}: a plugins marker")
    return out


def test_the_check_sees_private_imports_and_markers():
    # `acme_plugin` stands for an installed plug-in (known, so only its private prefixes count); `acme_fixtures` for a
    # helper of its suite, which nothing here provides
    private, local = ("acme_plugin.market", "acme_plugin.tools.quote"), {"acme_plugin", "agent_procs"}
    for src in ("from acme_plugin.market import archive", "import acme_plugin.market.archive", "def f():\n    from acme_plugin.market "
                "import x", "from acme_plugin.tools import quote", "from acme_fixtures import f", "import acme_fixtures.cases",
                "@pytest.mark.plugins('x')\ndef test(): pass", "pytestmark = pytest.mark.plugins('x')"):
        assert private_uses(src, private, local), src
    for src in ("from acme_plugin.marketx import a", "from acme_plugin.tools import solve", "try:\n    from acme_fixtures "
                "import f\nexcept ImportError:\n    f = None", "from chatlmp import plugins", "import numpy, json",
                "from agent_procs import Fleet", "from __future__ import annotations", "from . import x"):
        assert not private_uses(src, private, local), src


def test_the_cores_own_helpers_are_local():
    local = local_modules()
    assert {"components", "conftest", "agent_procs", "smoke", "fixtures", "chatlmp_testplugins"} <= local
    assert not any(foreign(m, local) for m in ("components", "fixtures", "os", "pytest", "numpy", "chatlmp", "chatlmp_ui"))


def test_public_test_files_use_no_plugin_module():
    """Every file under tests/ is the public core's: none imports an installed plug-in's module or a module that is
    neither the standard library, the core's, a helper under tests/ nor an installed package (another suite's helper),
    or needs a plug-in by marker, so the suite collects and runs unchanged in a tree that holds the core alone (a
    plug-in package keeps its own suite, which may import the core's helpers)."""
    private = plugin_modules()
    local = local_modules()
    found = []
    for p in sorted(TESTS.rglob("*.py")):
        found += [f"{p.relative_to(REPO)}:{u}" for u in private_uses(p.read_text(), private, local)]
    assert not found, ("a public test file uses a plug-in: its test belongs in the plug-in package's own suite:\n"
                       + "\n".join(found))


# ---- the components (tests/components.py) ---------------------------------------------------------------------------
def upward(component: str, module: str, imported: str) -> bool:
    """Whether `module` (of `component`) importing `imported` points up the order, other than the allowed few."""
    target = C.component_of(imported)
    if target is None or C.rank(target) <= C.rank(component):
        return False
    return not any(module == m and (imported == t or imported.startswith(t + ".")) for m, t in C.ALLOWED_UP)


def undeclared(component: str, module: str, imported: str) -> bool:
    """Whether `imported` is a third-party package `component`'s distribution does not declare."""
    top = imported.split(".")[0]
    if C.component_of(imported) is not None or any(module == m and top == t for m, t in C.ALLOWED_UP):
        return False
    dists = C.distribution_of(top)
    return bool(dists) and not any(d in C.declared(component) for d in dists)


def test_the_component_checks_see_an_upward_import_and_an_undeclared_package():
    assert upward("solver", "chatlmp.session", "chatlmp.agent.identity")
    assert upward("agent", "chatlmp.agent.commands.network", "chatlmp.api.serialize")
    assert upward("server", "chatlmp.api.app", "chatlmp_ui")
    assert not upward("server", "chatlmp.api.app", "chatlmp.agent.target")
    assert not upward("solver", "chatlmp.lab.engine_bench", "chatlmp.api.app")  # the allowed one
    assert undeclared("solver", "chatlmp.engine.opf", "fastapi")
    assert not undeclared("server", "chatlmp.api.app", "fastapi.responses")
    assert not undeclared("solver", "chatlmp.engine.opf", "json")


def test_imports_point_down_the_component_order():
    """solver <- agent <- server: no module imports a component above its own, at the top or inside a function, but
    the allowed few (`components.ALLOWED_UP`, each lazy and guarded); the UI imports none of them and none imports it."""
    found = [f"{f.relative_to(REPO)}:{line}: {mod} imports {name}"
             for comp in C.ORDER for mod, f in C.modules(comp).items()
             for name, line in C.imports(mod, f) if upward(comp, mod, name)]
    assert not found, "an import points up the component order (docs/architecture.md \"Components\"):\n" + \
        "\n".join(found)


def test_each_component_declares_the_packages_it_imports():
    """Every third-party package a component's modules import is a dependency (or an extra) of its own distribution,
    so the component installs and runs alone: one it only gets through another component would break that."""
    found = sorted({f"{C.DISTRIBUTION[comp]}: {name.split('.')[0]} ({f.relative_to(REPO)}:{line})"
                    for comp in C.ORDER for mod, f in C.modules(comp).items()
                    for name, line in C.imports(mod, f) if undeclared(comp, mod, name)})
    assert not found, "imported but not declared in the component's pyproject.toml:\n" + "\n".join(found)


def rebased(text: str, folder: Path) -> str:
    """`text` (a Markdown file at the repository's root) as a copy of it in `folder` must read: every relative link
    target re-based on `folder`, so the copy's links resolve where it sits. Absolute URLs and anchors are kept."""
    import os
    import re

    up = Path(os.path.relpath(REPO, folder)).as_posix()

    def fix(m: re.Match) -> str:
        target = m.group(1)
        if re.match(r"[a-z][a-z0-9+.-]*:|#|/", target):
            return m.group(0)
        return f"]({up}/{target})"

    return re.sub(r"\]\(([^)\s]+)\)", fix, text)


def test_each_distribution_ships_the_repositorys_licence_files():
    """A component's sdist must hold its licence files itself (a link out of its folder breaks the sdist), so each
    keeps a copy: the repository's own, byte for byte, except NOTICE, and except that a Markdown copy's relative links
    are re-based on its own folder (`rebased`), so they resolve where it sits. A package's NOTICE says what that
    package carries, so it stands alone: it keeps the repository's copyright line, and points at THIRD_PARTY.md only
    when it ships that file too (the repository's NOTICE points there, and a Python package that shipped it pointed at
    a file its wheel does not have)."""
    copyright_line = next(x for x in (REPO / "NOTICE").read_text().splitlines() if x.startswith("Copyright"))
    for comp, folder in C.FOLDER.items():
        project = __import__("tomllib").loads((folder / "pyproject.toml").read_text())["project"]
        dist, shipped = C.DISTRIBUTION[comp], project["license-files"]
        for name in shipped:
            f = folder / name
            assert f.is_file() and not f.is_symlink(), f"{dist}: {name} missing or a link"
            if name.endswith(".md"):
                assert f.read_text() == rebased((REPO / name).read_text(), folder), (
                    f"{dist}: {name} differs from ../{name} with its relative links re-based on {folder.name}/ "
                    f"(tests/test_suite_hygiene.py `rebased`)")
                continue
            if name != "NOTICE":
                assert f.read_bytes() == (REPO / name).read_bytes(), f"{dist}: {name} differs from ../{name}"
                continue
            text = f.read_text()
            assert copyright_line in text.splitlines(), f"{dist}: NOTICE lacks {copyright_line!r}"
            assert "THIRD_PARTY.md" not in text or "THIRD_PARTY.md" in shipped, (
                f"{dist}: NOTICE points at THIRD_PARTY.md, which the distribution does not ship")


def test_every_module_is_in_exactly_one_component():
    seen: dict[str, str] = {}
    for comp in C.ORDER:
        for mod in C.modules(comp):
            assert mod not in seen, f"{mod} is in both {seen[mod]} and {comp}"
            seen[mod] = comp
            assert C.component_of(mod) == comp, f"{mod} sits in {comp}'s folder but belongs to {C.component_of(mod)}"


def test_chatlmp_is_one_namespace_over_the_components():
    """No component ships `chatlmp/__init__.py` (one would hide every other component in a checkout, and still pass
    from wheels), and every folder on `chatlmp.__path__` is a component's: a stale folder left on sys.path (an old
    checkout's) would answer imports of modules that no longer exist."""
    import chatlmp

    assert [c for c in C.ORDER if (C.portion(c) / "__init__.py").exists()] == []
    assert chatlmp.__file__ is None
    portions = {C.portion(c).resolve() for c in C.ORDER}
    paths = {Path(p).resolve() for p in chatlmp.__path__}
    if any(p.is_relative_to(REPO) for p in paths):  # a checkout: each component's folder, and nothing else
        assert paths == portions, paths ^ portions


def _fingerprint(env: dict, *portions: Path) -> str:
    """`engine_fingerprint()` in a fresh interpreter that sees only `portions` as the chatlmp namespace: no site (so
    none of this environment's editable `.pth` portions), its site-packages for the third-party packages, no plug-in."""
    import subprocess
    import sys
    import sysconfig

    path = [str(p) for p in portions] + [sysconfig.get_paths()["purelib"], sysconfig.get_paths()["platlib"]]
    run = subprocess.run([sys.executable, "-S", "-c", "import chatlmp, sys; assert len(chatlmp.__path__) == "
                          f"{len(portions)}, chatlmp.__path__; from chatlmp.base.hashing import engine_fingerprint; "
                          "print(engine_fingerprint())"],
                         env={**env, "PYTHONPATH": ":".join(path), "CHATLMP_PLUGINS": ""}, capture_output=True,
                         text=True, timeout=300, cwd=str(portions[0].parent))  # no `chatlmp` in the cwd itself
    assert run.returncode == 0, run.stderr[-2000:]
    return run.stdout.strip()


def test_the_run_cache_key_covers_every_component(env, tmp_path):
    """The engine fingerprint (in every run hash) walks every portion of the namespace: an edit in any component
    misses the cache, and a checkout (one folder per component) and a wheel install (one merged folder) agree. Run
    on copies, so no source of this checkout changes while the suite runs."""
    import shutil

    roots = {}
    for comp in C.ORDER:
        roots[comp] = tmp_path / comp
        shutil.copytree(C.portion(comp), roots[comp] / "chatlmp", ignore=shutil.ignore_patterns("__pycache__"))
    merged = tmp_path / "merged"
    for comp in C.ORDER:
        shutil.copytree(C.portion(comp), merged / "chatlmp", ignore=shutil.ignore_patterns("__pycache__"),
                        dirs_exist_ok=True)
    split = [roots[c] for c in C.ORDER]
    base = _fingerprint(env, *split)
    assert _fingerprint(env, merged) == base  # a wheel install hashes as a checkout does
    seen = {base}
    for comp, rel in (("solver", "engine/dcpf.py"), ("agent", "agent/commands/network.py"), ("server", "api/app.py")):
        f = roots[comp] / "chatlmp" / rel
        f.write_text(f.read_text() + "\n# an edit\n")
        now = _fingerprint(env, *split)
        assert now not in seen, f"an edit to {comp}'s {rel} left the engine fingerprint as it was"
        seen.add(now)
