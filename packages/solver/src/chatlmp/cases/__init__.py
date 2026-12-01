"""Case providers: a plug-in registry. See docs/extending.md for adding a case.

A provider is any object with `id`, `title`, `description`, `available() -> (bool, str)` and
`load() -> Case`. Register it with `register(provider)` (a plug-in lists its providers as `Plugin.cases`: plugins.py;
two owners of one id are refused); the API lists every registered provider
and loads it on first use (loaded cases are cached per process). A provider with `reconstructed = True` is a grid
reconstructed from public data (a plug-in's: the core registers none): the first one that is built is the default case
(`default_case`), which the UI opens; with none built there is no default. A provider with a `quick` line is offered
for a first try in the welcome view's "Start here", with that line, after the default case (two cases in all). A provider whose files can be rebuilt while a
process runs (a long-lived MCP server or API) also has `sources() -> list[Path]`: every load stats them, and a
changed size or modification time drops the cached case, its Network, its fingerprint and whatever was built on it
(`on_stale` listeners, e.g. the agent's sessions), so the next use loads the rebuilt case.

A case may carry a notice: one plain-text string that every surface presenting the case shows with it (the case lists
and `doctor`, every agent result on it, the API's network payload and the UI's case header), `meta["notice"]` on the
case `load()` builds. A provider that declares it as its own `notice` has it in the lists too, which never load a case,
and `load_case` sets it as the loaded case's `meta["notice"]`. `notice(case_id)` is the one reader.

Every grid case is also a `pypsa.Network` (`load_network`), built from the provider's arrays by the one native
builder (`pypsa_model/build.py`) unless the provider has its own `network()`; sessions hold that Network and run the
kernels on its array view (`load_view`). A market case (`meta["kind"] == "market"`, a plug-in's) has no topology and
stays an array case (docs/pypsa.md).
"""
from __future__ import annotations

from typing import Protocol

from .. import plugins
from ..model.case import Case


class CaseProvider(Protocol):
    id: str
    title: str
    description: str
    # optional: `kind = "market"` declares a case with no network (its loaded `meta["kind"]`) without loading it, so
    # the agent contract's tests know which cases every network command must refuse; unset means a grid
    # optional: `notice`, the case's notice (module docstring), declared so the lists show it without loading the case
    # (`notice = None` declares it has none: `notice()` then never loads it to look)

    def available(self) -> tuple[bool, str]: ...

    def load(self) -> Case: ...


_REGISTRY: dict[str, CaseProvider] = {}
_LOADED: dict[str, Case] = {}
_VIEWS: dict[str, object] = {}  # case id -> pypsa_model.view.View of its Network
_FPS: dict[str, str] = {}  # case id -> network fingerprint
_STAMPS: dict[str, tuple | None] = {}  # case id -> its sources' (name, size, mtime) when it was loaded
_STALE: list = []  # callables(case_id) run when a loaded case is dropped because its files changed


_CLAIMS = plugins.Claims("case")


def register(provider: CaseProvider) -> CaseProvider:
    _CLAIMS.claim(provider.id, plugins.owner(plugins.caller()))  # who registers, whatever the provider's class
    _REGISTRY[provider.id] = provider
    return provider


def owner(case_id: str) -> str:
    """The plug-in that registered a case (`plugins.CORE` for the core's and uploads)."""
    return _CLAIMS.owner(case_id)


def _apply(plugin, provs) -> None:
    for p in provs:
        register(p)


_plug = plugins.Once("cases", _apply)


def providers() -> list[CaseProvider]:
    """Built-in providers, then the plug-ins' (in load order), then uploaded models (newest first) found on disk."""
    _plug()
    from .uploads import PREFIX, UploadProvider, list_uploads

    for m in list_uploads():
        if (m.get("imported") or m.get("import_error")) and PREFIX + m["id"] not in _REGISTRY:
            register(UploadProvider(m["id"]))
    return list(_REGISTRY.values())


def default_case() -> str | None:
    """The case the UI opens and an API session that names none gets: the first reconstructed grid that is built, or
    None (a fresh install, CI): nothing then opens on its own, and the sample cases stay one click away."""
    return next((p.id for p in providers() if getattr(p, "reconstructed", False) and p.available()[0]), None)


def get_provider(case_id: str) -> CaseProvider:
    _plug()
    if case_id not in _REGISTRY:
        from .uploads import provider_for

        p = provider_for(case_id)  # an upload this process has not seen yet (e.g. in a worker)
        if p is None:
            raise KeyError(f"unknown case {case_id!r}")
        register(p)
    return _REGISTRY[case_id]


def adopt(provider: CaseProvider, case: Case) -> None:
    """Register a provider with a case already loaded (an upload just imported)."""
    _CLAIMS.claim(provider.id, plugins.owner(plugins.caller()))
    _REGISTRY[provider.id] = provider
    _LOADED[provider.id] = case
    _VIEWS.pop(provider.id, None)
    _FPS.pop(provider.id, None)
    _STAMPS[provider.id] = _stamp(provider)


def forget(case_id: str) -> None:
    """Drop a provider and its cached case (a deleted or re-imported upload)."""
    _CLAIMS.release(case_id)
    _REGISTRY.pop(case_id, None)
    _LOADED.pop(case_id, None)
    _VIEWS.pop(case_id, None)
    _FPS.pop(case_id, None)
    _STAMPS.pop(case_id, None)


def on_stale(fn) -> None:
    """Call `fn(case_id)` whenever a loaded case is dropped because its files changed on disk."""
    _STALE.append(fn)


def _stamp(p: CaseProvider) -> tuple | None:
    sources = getattr(p, "sources", None)
    if sources is None:
        return None
    out = []
    for f in sources():
        try:
            st = f.stat()
        except OSError:
            out.append((str(f), None, None))
        else:
            out.append((str(f), st.st_size, st.st_mtime_ns))
    return tuple(out)


def _fresh(case_id: str) -> None:
    """Drop a loaded case whose files changed since it was loaded (a rebuild by another process)."""
    if case_id not in _LOADED or case_id not in _REGISTRY:
        return
    p = _REGISTRY[case_id]
    if _stamp(p) == _STAMPS.get(case_id):
        return
    _LOADED.pop(case_id, None)
    _VIEWS.pop(case_id, None)
    _FPS.pop(case_id, None)
    _STAMPS.pop(case_id, None)
    stale = getattr(p, "stale", None)
    if stale is not None:
        stale()
    for fn in _STALE:
        fn(case_id)


def _drop_if_reimported(case_id: str) -> None:
    """Drop this process's copy of an upload that was re-imported (or deleted) since it was loaded: another process
    did that (the API, while this one is an N-1 pool worker), so the provider's stamp no longer matches the case's."""
    stamp = getattr(_REGISTRY.get(case_id), "stamp", None)
    if stamp is None or case_id not in _LOADED:
        return
    try:
        now = stamp()
    except (KeyError, OSError):  # deleted
        now = object()
    if now != _LOADED[case_id].meta.get("upload", {}).get("stamp"):
        forget(case_id)


def load_case(case_id: str) -> Case:
    """Load (and cache) a case. Callers that edit must work on `case.copy()`."""
    _drop_if_reimported(case_id)  # an upload re-imported by another process
    _fresh(case_id)  # a provider whose files were rebuilt on disk
    if case_id not in _LOADED:
        p = get_provider(case_id)
        ok, why = p.available()
        if not ok:
            raise FileNotFoundError(f"case {case_id!r} unavailable: {why}")
        stamp = _stamp(p)  # before reading: a write during the load shows as a change next time
        case = p.load()
        declared = notice_of(p)
        if declared is not None:  # the provider's own text, as the lists show it: the case's, not a session's
            case.meta["notice"] = declared
        _LOADED[case_id] = case
        _STAMPS[case_id] = stamp
    return _LOADED[case_id]


def _notice_text(value) -> str | None:
    return value.strip() if isinstance(value, str) and value.strip() else None


def notice_of(provider: CaseProvider) -> str | None:
    """A provider's declared notice (its `notice`), read without loading its case: what the case lists show."""
    return _notice_text(getattr(provider, "notice", None))


def notice(case_id: str) -> str | None:
    """The notice a case carries (module docstring), or None: its provider's declared one, else the `meta["notice"]`
    of the case it loads. A provider that declares `notice = None` has none, and is not loaded to find that out (a
    result that solved nothing, a job's status, would otherwise load the case). A case no provider has, or that cannot
    be loaded now (its files gone), shows none."""
    try:
        p = get_provider(case_id)
        if hasattr(p, "notice"):
            return notice_of(p)
        return _notice_text(load_case(case_id).meta.get("notice"))
    except (KeyError, OSError, ValueError):
        return None


def load_view(case_id: str):
    """The array view of the case's Network (cached per process): `.n` is the Network, `.case` its arrays."""
    _drop_if_reimported(case_id)  # an upload re-imported by another process
    _fresh(case_id)  # a provider whose files were rebuilt on disk
    if case_id not in _VIEWS:
        case = load_case(case_id)
        if case.meta.get("kind") == "market":
            raise ValueError(f"case {case_id!r} is a PTDF-form market case: it has no network model")
        from ..pypsa_model.build import network_from_case
        from ..pypsa_model.view import View

        build = getattr(get_provider(case_id), "network", None)
        _VIEWS[case_id] = View(build() if build is not None else network_from_case(case))
    return _VIEWS[case_id]


def load_network(case_id: str):
    """The case as a `pypsa.Network`, built once per process (callers that edit must work on `n.copy()`)."""
    return load_view(case_id).n


def network_fingerprint(case_id: str) -> str:
    """The content address of the case's Network (`pypsa_model/fingerprint.py`), cached per process."""
    _drop_if_reimported(case_id)  # an upload re-imported by another process
    _fresh(case_id)  # a provider whose files were rebuilt on disk
    if case_id not in _FPS:
        from ..pypsa_model.fingerprint import network_fingerprint as fp

        _FPS[case_id] = fp(load_network(case_id))
    return _FPS[case_id]


# Built-in providers register themselves on import; plug-ins' on the registry's first use (`_plug`).
from . import builtin  # noqa: E402,F401
