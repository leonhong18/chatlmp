"""The approximation lab: exact methods against shortcuts, on the metric that matters.

    uv run python -m chatlmp.lab            # full run (about 5 min for the core's rows), writes docs/approximations.{json,md}
    uv run python -m chatlmp.lab --quick    # fewer repeats/samples

Two kinds of shortcut are measured:

- exact reformulations (same answer to solver tolerance: factor reuse, warm starts, LODF screening in
  the DC model, direct HiGHS assembly, parallel sweeps) are adopted whenever they are faster;
- approximations (DC for AC, PTDF thresholding or compression, DC shortlists for AC N-1, regression
  shift factors) are adopted only if the error is within ~0.1% on the metric that matters with a
  speedup of 10x or more (the lab's rule).
"""

import ast
import hashlib
import io
import tokenize
from functools import lru_cache
from pathlib import Path

RULE_ERROR = 1e-3  # 0.1 %
RULE_SPEEDUP = 10.0

# What a lab row measures: the solvers, the case model, the controls, the time series, the session that drives them
# and the lab's experiments. Each row is stamped with their hash when it runs, so a row measured on other code shows as
# stale (tests/test_docs_claims.py); a plug-in's row also with its whole package's (`engine_source`). The runner and
# the page renderer decide and write, they measure nothing, so an edit to them alone needs no re-run.
ENGINE_SOURCES = ("engine", "pypsa_model", "model", "controls", "timeseries", "session.py", "lab")
NOT_MEASURED = ("lab/__main__.py", "lab/report.py")


def _code(source: str) -> str:
    """A module's code without its comments, layout and docstrings: an edit to those alone measures the same. Built
    from its tokens (stable across Python releases, unlike `ast.dump`), with the docstrings found by `ast`."""
    docs = set()
    for node in ast.walk(ast.parse(source)):
        body = getattr(node, "body", None)
        if (isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)) and body
                and isinstance(body[0], ast.Expr) and isinstance(body[0].value, ast.Constant)
                and isinstance(body[0].value.value, str)):
            docs.add((body[0].lineno, body[0].col_offset))
    skip = {tokenize.COMMENT, tokenize.NL, tokenize.ENCODING, tokenize.ENDMARKER}
    out = [t.string if t.type not in (tokenize.INDENT, tokenize.NEWLINE) else f"<{tokenize.tok_name[t.type]}>"
           for t in tokenize.generate_tokens(io.StringIO(source).readline)
           if t.type not in skip and not (t.type == tokenize.STRING and t.start in docs)]
    return "\0".join(out)


@lru_cache(maxsize=None)
def _tree_hash(root: str, names: tuple[str, ...] | None, skip: tuple[str, ...]) -> str:
    base, h = Path(root), hashlib.sha256()
    for name in names or ("",):
        p = base / name
        for f in sorted(p.rglob("*.py")) if p.is_dir() else [p]:
            rel = f.relative_to(base).as_posix()
            if rel in skip:
                continue
            h.update(rel.encode() + b"\0" + _code(f.read_text()).encode() + b"\0")
    return h.hexdigest()[:16]


def engine_source(package: str | None = None) -> str:
    """A hash of the ENGINE_SOURCES modules' code (`_code`, in path order); with `package` (a plug-in's top-level
    package, whose lab rows measure its own code) that package's whole code too."""
    core = _tree_hash(str(Path(__file__).resolve().parents[1]), ENGINE_SOURCES, NOT_MEASURED)
    if not package or package == __name__.split(".")[0]:
        return core
    from importlib.util import find_spec

    spec = find_spec(package)  # finds the package without importing it
    if spec is None or not spec.submodule_search_locations:
        return f"{core}+{package}:missing"
    return f"{core}+{_tree_hash(list(spec.submodule_search_locations)[0], None, ())}"
