"""Tune commands: run, status, cancel, results (docs/agents.md, "Tuning"). The loop itself is `agent/tune.py`."""
from __future__ import annotations

from pydantic import Field, field_validator

from .. import jobs as J
from .. import store
from .. import tune as T
from ..errors import AgentError
from ..hashing import digest
from ..ops import Input, Op, Output, get, register, validate

EXAMPLES = ["chatlmp tune run examples/tune/fit-impedance.yaml",
            "chatlmp tune run examples/tune/first-overload.yaml --detach",
            "chatlmp tune run --input '{\"spec\": {\"name\": \"flow-300\", \"case\": \"ieee118\", \"command\": \"dc\", "
            "\"edits\": [{\"op\": \"load_scale\", \"area\": 1, \"factor\": \"$f\"}], \"parameters\": {\"f\": "
            "{\"bounds\": [0.8, 1.6]}}, \"objective\": {\"root\": {\"metric\": \"max(branch.p)\", \"target\": 300}}}}'"]


class TuneIn(Input):
    spec: T.Spec | str = Field(description="the tune spec: a YAML/JSON file path (relative to the current directory), "
                                         "the spec itself as YAML/JSON text, or the spec object through MCP or "
                                         "`--input '{\"spec\": {…}}'`: name, case, "
                                         "snapshot, command, inputs, edits ($params), parameters {name: {bounds, x0}}, "
                                         "objective (match | minimize | maximize | root, each on a metric selector "
                                         "such as lambda, branch.loading[100] or max(branch.p)), method, max_evals, "
                                         "tol, seed, cache")
    limit: int = Field(10, ge=1, le=100000, description="the last evaluations shown in the trace")
    no_cache: bool = Field(False, description="re-solve every evaluation even when it is cached")
    wait_s: float | None = Field(None, ge=0, description="MCP and --wait: return the job handle after this long")

    @field_validator("spec", mode="before")
    @classmethod
    def _load(cls, v):
        # A path is read here, in the caller's directory, so the job stores the spec itself (a detached runner
        # starts elsewhere). The validated spec is what the run id hashes: a file and its inline copy are one run.
        return T.load_spec(v) if isinstance(v, (str, dict)) else v


class TuneOut(Output):
    run: str
    name: str
    method: str
    status: str = Field(description="converged | max_evals | cancelled | failed | stalled (stopped at its start after "
                                    "evaluations that did not solve): the optimiser's verdict, not whether a target "
                                    "was met (see met)")
    message: str = Field(description="the optimiser's own message")
    best: dict | None = Field(description="params, objective, metrics, residuals (match), the snapshot (case and "
                                          "edits) with its UI link, and the filled `inputs` the snapshot cannot hold; "
                                          "`next` has the command that reproduces it; null when cancelled before any "
                                          "evaluation")
    met: bool | None = Field(None, description="match and root: whether the best point is within met_tol of every "
                                               "target (null for minimize and maximize)")
    evaluations: int
    cache_hits: int
    penalties: int = Field(description="minimize/maximize: evaluations that diverged or failed to solve (for "
                                          "any metric, scalar or element), scored +inf")
    relaxed: int = Field(0, description="evaluations whose dispatch (opf, scopf) balanced only by relaxing branch "
                                        "limits at their penalty: scored, but their prices carry that penalty; when "
                                        "the best point is one, `best` says so (status, relaxed_limits, status_label)")
    elapsed_s: float
    trace: list[dict] = Field(description="the last `limit` evaluations")
    files: list[str]
    partial: bool
    next: list[str]


def _case_of(inp: TuneIn) -> str:
    s = inp.spec
    if s.snapshot:
        return store.load_snapshot(s.snapshot)["case"]
    return s.case


def _hash_extra(inp: TuneIn) -> dict:
    """As a sweep's (`scale._hash_extra`): the parameters' order, the case when the tuned command takes one and, for a command whose result
    depends on data beyond the case (a time series' inputs, a plug-in's archive), its stamp of that data at the
    start point, so a tune is never answered from a finished one after its data changed."""
    from ..target import resolve

    s = inp.spec
    op = get(s.command)
    out = {"order": list(s.parameters)}  # it lays out the optimiser's vector: canonical JSON sorts the keys away
    if op.targeted:
        out["case_fp"] = resolve({"case": s.case, "snapshot": s.snapshot}).case_fp
    if op.hash_extra is not None:
        out["data"] = digest(op.hash_extra(validate(op, T.start_inputs(s))), 16)
    return out


def run_tune(inp: TuneIn, ctx) -> dict:
    spec = inp.spec
    jid = f"tu-{ctx.run_hash[:12]}"
    run_dir = ctx.run_dir if ctx.run_dir is not None else store.runs_dir(_case_of(inp)) / jid
    return T.run(spec, run_dir, run_dir.name, use_cache=spec.cache and not inp.no_cache, limit=inp.limit,
                 progress=ctx.progress, cancelled=ctx.cancelled)


class IdIn(Input):
    id: str = Field(description="a tune job id (tu-…)")


class ResultsIn(IdIn):
    limit: int = Field(10, ge=1, le=100000, description="the last evaluations shown in the trace")
    full: bool = Field(False, description="add every evaluation (columnar)")


def _tune_dir(jid: str):
    d = store.find_run(jid)
    if J.read(d)["command"] != "tune.run":
        raise AgentError("invalid_input", f"{jid} is not a tune run", f"`chatlmp jobs results {jid}`")
    return d


def run_status(inp: IdIn, ctx) -> dict:
    d = _tune_dir(inp.id)
    return J.handle(J.status(d), d)


def run_cancel(inp: IdIn, ctx) -> dict:
    return J.cancel(_tune_dir(inp.id))


def _reshow(out: dict, inp, d) -> dict:
    """A stored tune result with the trace (the last `limit` evaluations, and every one with `full`) read again from
    evaluations.parquet for this call."""
    import pyarrow.parquet as pq

    p = d / "evaluations.parquet"
    if not p.is_file():
        return out
    tbl = pq.read_table(p).to_pydict()
    params = list(validate(get("tune.run"), J.read(d)["inputs"]).spec.parameters)
    n, limit = len(tbl["eval"]), getattr(inp, "limit", 10)
    out = {**out, "trace": [{"eval": tbl["eval"][i], **{k: tbl[k][i] for k in params}, "objective": tbl["objective"][i],
                             "status": tbl["status"][i], "cached": tbl["cached"][i]} for i in range(max(0, n - limit), n)]}
    if getattr(inp, "full", False):
        out["evaluations_table"] = tbl
    return out


def run_results(inp: ResultsIn, ctx) -> dict:
    return J.results(_tune_dir(inp.id), inp)  # shown through `_reshow` with this call's limit and full


register(Op("tune.run", "Tune input parameters with a SciPy optimiser, every evaluation a real solve; the best point "
            "becomes a snapshot", TuneIn, run_tune, output=TuneOut, group="scale", long=True, job_prefix="tu",
            case_of=_case_of, hash_extra=_hash_extra, reshow=_reshow, examples=EXAMPLES,
            next=["chatlmp opf --snapshot <best>", "chatlmp ui <best>", "chatlmp tune results <job> --full"]))
register(Op("tune.status", "A tune's state, progress (evaluations, best so far) and ETA", IdIn, run_status, group="scale",
            examples=["chatlmp tune status tu-3f2a9c01d4e5"],
            next=["chatlmp tune results <id>  (the best point so far, once it finishes)"]))
register(Op("tune.cancel", "Cancel a tune: it stops at the next evaluation and keeps the best point so far", IdIn,
            run_cancel, group="scale", examples=["chatlmp tune cancel tu-3f2a9c01d4e5"],
            next=["chatlmp tune results <id>", "chatlmp jobs resume <id>"]))
register(Op("tune.results", "A finished tune's result; --limit sets the trace, --full adds every evaluation", ResultsIn,
            run_results, group="scale", examples=["chatlmp tune results tu-3f2a9c01d4e5 --full"],
            next=["chatlmp opf --snapshot <best>  (solve at the best point)", "chatlmp ui <best>"]))
