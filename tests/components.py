"""The repository's components (docs/architecture.md, "Components"): which distribution each module of the `chatlmp`
namespace ships in, the order imports may point, and which component each core test belongs to.

- `tests/test_suite_hygiene.py` holds the code to it: no module imports a component above its own (`ORDER`), and no
  module imports a third-party package its own distribution does not declare;
- `tests/conftest.py` selects tests by component (`pytest tests --component solver`) and leaves out the test modules
  of components that are not installed, so each component's tests run alone in an environment holding only it and
  the components below it.

A test module's component is the highest one it reaches: the `chatlmp` modules it imports (at any depth) or names in a
string (`-m chatlmp.agent.mcp`, a monkeypatch target), the CLI (`brand.COMMAND`), and the test helpers it imports by
name. A module states it instead with a top-level `COMPONENT = "<name>"` when inference cannot see it (a check of
the docs, the UI's own tests, the whole product).
"""
from __future__ import annotations

import ast
import importlib.util
import re
import sys
import tomllib
from functools import lru_cache
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TESTS = ROOT / "tests"

# Python components, lowest first: each may import only itself and those before it.
ORDER = ("solver", "agent", "server")
# Every component a core test can belong to: the Python ones, then the UI (its own Node tests), the docs (checks of
# the documentation against the code: they need the whole product) and the product (the repository as a whole:
# packaging, hygiene, the e2e smoke).
TEST_COMPONENTS = (*ORDER, "ui", "docs", "product")
DISTRIBUTION = {"solver": "chatlmp-solver", "agent": "chatlmp-agent", "server": "chatlmp-server", "ui": "chatlmp-ui"}
FOLDER = {"solver": ROOT / "packages" / "solver", "agent": ROOT / "packages" / "agent",
          "server": ROOT / "packages" / "server", "ui": ROOT / "frontend"}
# chatlmp.<sub-package> -> its component; every other sub-package and module of the namespace is the solver's
SUBPACKAGE = {"agent": "agent", "api": "server", "tools": "server"}
# The upward imports allowed, each lazy and guarded: (importing module, imported module or third-party package).
ALLOWED_UP = {
    ("chatlmp.lab.engine_bench", "chatlmp.api.app"),  # the lab's map-click row times the API (needs the server)
    ("chatlmp.lab.engine_bench", "fastapi"),  # its TestClient, from the same guarded block
}


def portion(component: str) -> Path:
    """The folder that holds a Python component's part of the namespace (`<folder>/src/chatlmp`)."""
    return FOLDER[component] / "src" / "chatlmp"


def component_of(module: str) -> str | None:
    """The component a module name belongs to: `chatlmp.<x>…` by its sub-package, `chatlmp_ui` the UI; None for any
    other (the standard library, a third-party package, a plug-in)."""
    parts = module.split(".")
    if parts[0] == "chatlmp_ui":
        return "ui"
    if parts[0] != "chatlmp":
        return None
    return SUBPACKAGE.get(parts[1], "solver") if len(parts) > 1 else "solver"


def rank(component: str) -> int:
    return TEST_COMPONENTS.index(component)


# ---- the components' own modules ----------------------------------------------------------------------------------
def modules(component: str) -> dict[str, Path]:
    """Module name -> file, for every module of a Python component."""
    base = portion(component).parent
    out = {}
    for f in sorted(portion(component).rglob("*.py")):
        parts = list(f.relative_to(base).with_suffix("").parts)
        if parts[-1] == "__init__":
            parts = parts[:-1]
        out[".".join(parts)] = f
    return out


def imports(module: str, path: Path) -> list[tuple[str, int]]:
    """(imported module, line) for every import in a file, at any depth, relative ones made absolute."""
    tree = ast.parse(path.read_text(), str(path))
    package = module if path.name == "__init__.py" else module.rpartition(".")[0]
    out = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            out += [(a.name, node.lineno) for a in node.names]
        elif isinstance(node, ast.ImportFrom):
            if node.level:
                base = package.split(".")
                base = base[: len(base) - (node.level - 1)]
                stem = ".".join(base + ([node.module] if node.module else []))
            else:
                stem = node.module
            # `from chatlmp import api` imports the sub-package `chatlmp.api`
            out += [(f"{stem}.{a.name}" if stem in ("chatlmp", *(f"chatlmp.{s}" for s in SUBPACKAGE)) or not node.module
                     else stem, node.lineno) for a in node.names]
    return out


@lru_cache(maxsize=None)
def declared(component: str) -> frozenset[str]:
    """The distributions a component's pyproject.toml declares (dependencies and every extra), normalised."""
    project = tomllib.loads((FOLDER[component] / "pyproject.toml").read_text())["project"]
    reqs = list(project.get("dependencies", []))
    for extra in project.get("optional-dependencies", {}).values():
        reqs += extra
    return frozenset(_norm(re.split(r"[\s<>=!~;\[(]", r, maxsplit=1)[0]) for r in reqs)


def _norm(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


@lru_cache(maxsize=1)
def _distributions() -> dict[str, list[str]]:
    from importlib.metadata import packages_distributions

    return packages_distributions()


def distribution_of(top: str) -> list[str]:
    """The installed distributions that provide a top-level import name ([] for the standard library)."""
    if top in sys.stdlib_module_names or top == "__future__":
        return []
    return [_norm(d) for d in _distributions().get(top, [top])]


# ---- the core's tests ---------------------------------------------------------------------------------------------
_STRING = re.compile(r"\b(chatlmp(?:_ui)?(?:\.[a-z_]\w*)+)")
HELPERS = {"agent_procs": "agent"}  # test helper modules that are not test modules


@lru_cache(maxsize=None)
def component_of_test(path: Path) -> str:
    """The component a core test module belongs to (module docstring)."""
    tree = ast.parse(path.read_text(), str(path))
    for node in tree.body:
        if isinstance(node, ast.Assign) and any(isinstance(t, ast.Name) and t.id == "COMPONENT" for t in node.targets):
            value = ast.literal_eval(node.value)
            if value not in TEST_COMPONENTS:
                raise ValueError(f"{path.name}: COMPONENT = {value!r} is none of {', '.join(TEST_COMPONENTS)}")
            return value
    found = {"solver"}
    for node in ast.walk(tree):
        names = []
        if isinstance(node, ast.Import):
            names = [a.name for a in node.names]
        elif isinstance(node, ast.ImportFrom) and node.module and not node.level:
            names = [node.module] + ([f"{node.module}.{a.name}" for a in node.names] if node.module == "chatlmp" else [])
        elif isinstance(node, ast.Constant) and isinstance(node.value, str):
            names = _STRING.findall(node.value)  # `-m chatlmp.agent.mcp`, a patch target, code run in a subprocess
        elif isinstance(node, ast.Attribute) and node.attr == "COMMAND" and isinstance(node.value, ast.Name) \
                and node.value.id == "brand":
            found.add("agent")  # the CLI
        for name in names:
            top = name.split(".")[0]
            if component_of(name) is not None:
                found.add(component_of(name))
            elif top in HELPERS:
                found.add(HELPERS[top])
            elif top.startswith("test_") and (TESTS / f"{top}.py").is_file() and TESTS / f"{top}.py" != path:
                found.add(component_of_test(TESTS / f"{top}.py"))
    return max(found, key=rank)


def installed(component: str) -> bool:
    """Whether a component's tests can run in this environment: the Python ones need their part of the namespace;
    the UI's need only the checkout (they skip without Node); the docs and the product need the whole product."""
    if component == "ui":
        return True
    need = {"solver": "chatlmp.engine", "agent": "chatlmp.agent", "server": "chatlmp.api"}
    wanted = [need[c] for c in ORDER[: ORDER.index(component) + 1]] if component in ORDER else list(need.values())
    try:
        return all(importlib.util.find_spec(m) is not None for m in wanted)
    except ModuleNotFoundError:
        return False
