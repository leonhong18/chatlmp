"""The data the package ships, read where it lies in a checkout and in a wheel alike: `approximations.json` (the
approximation lab's results, which set the session defaults: `config.approx_results`) and `examples/` (sweep and
tune specs, the sample time-series inputs, the agent prompts; the repository's top-level `examples/` is a link to
it).

`resolve` finds a repo-relative `examples/...` spec path when there is no repo, so an installed tool with no checkout
alongside it can still run `sweep run examples/sweeps/corridor.yaml`, a tune spec or the sample day. The agent layer
imports this module as `chatlmp.agent.bundled_examples`, the same module object."""
from __future__ import annotations

from importlib import resources
from pathlib import Path


def inline(spec: str) -> bool:
    """Whether a spec given as a string is the spec itself (YAML or JSON text) rather than a file path: it opens with
    `{` or spans lines. The one rule every reader of a sweep or tune spec follows (both loaders, and the MCP upload
    seal, which must read the spec the command will run)."""
    return spec.lstrip().startswith("{") or "\n" in spec


def is_file(p) -> bool:
    """`p.is_file()`, False for a path no file can have (a name over the system's length limit raises instead)."""
    try:
        return p.is_file()
    except OSError:
        return False


def resolve(given: Path) -> Path | None:
    """`given` as the caller wrote it, joined with the current directory if relative, else its bundled copy."""
    if given.is_absolute():
        return given if is_file(given) else None
    cwd_candidate = Path.cwd() / given
    if is_file(cwd_candidate):
        return cwd_candidate
    try:
        rel = given.relative_to("examples")
    except ValueError:
        return None
    bundled = resources.files(__name__) / "examples" / rel
    return Path(bundled) if bundled.is_file() else None
