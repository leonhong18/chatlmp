"""Scale: sweeps over a design of scenarios on the worker pool, with Parquet results and DuckDB queries
(docs/agents.md, "Sweeps"). The logic lives in `agent/sweep.py` and `agent/designs.py`."""
from __future__ import annotations

import json

from pydantic import Field, field_validator

from ... import brand
from .. import jobs as J
from .. import sweep as S
from ..hashing import digest
from ..ops import Input, Op, Output, register

SPEC = "examples/sweeps/corridor.yaml"


class RunIn(Input):
    spec: dict | str = Field(description="the sweep spec: a YAML/JSON file path, or the spec itself as JSON or YAML "
                                         "text (name, case, snapshot, command, inputs, edits with $name placeholders, "
                                         "parameters {name: {values: […]} or {range: [lo, hi], steps: n}}, design, "
                                         "samples, seed, metrics, record, cache, max_scenarios). metrics: one number "
                                         "per scenario, each a column of the `scenarios` view: a scalar (lambda, "
                                         "summary.max_loading), one element's value by case row, bus number or name "
                                         "(branch.loading[100] → column branch_loading_100, branch.mu[100], bus.lmp[42], "
                                         "gen.p[my-ccgt]) or a reduction (max(branch.loading)). record: whole columns "
                                         "(bus.lmp, branch.loading), each a view such as bus_lmp (scenario, bus, key, "
                                         "value)")
    no_cache: bool = Field(False, description="re-run the whole sweep, re-solving every scenario")
    limit: int = Field(5, ge=0, le=1000, description="rows of the scenario table to preview")
    wait_s: float | None = Field(None, ge=0, description="MCP and --wait: return the job handle after this long")

    @field_validator("spec")
    @classmethod
    def _load(cls, v):
        return S.load_spec(v)


class RunOut(Output):
    run: str = Field(description="the run id (= the job id): `sweep results|summarize <run>`")
    name: str | None
    design: dict = Field(description="the design kind, scenario count, seed and parameter columns")
    scenarios: int
    ok: int = Field(description="scenarios solved within every limit")
    relaxed: int = Field(0, description="scenarios whose dispatch (opf, scopf) balanced only by relaxing branch limits "
                                        "at their penalty: their prices carry it (each row's `relaxed_limits` and "
                                        "`status_label` say how many), so they are counted apart from ok and left out "
                                        "of `sweep summarize`'s statistics")
    diverged: int
    failed: int
    cancelled: int = Field(0, description="scenarios a cancel cut short mid-solve: not done, and a resume solves them")
    cache_hits: int = Field(description="scenarios answered from the result cache in this run")
    elapsed_s: float
    scenarios_per_s: float | None
    files: list[str] = Field(description="scenarios.parquet, one Parquet per recorded array, sweep.json")
    columns: dict = Field(description="metric selector -> scenarios.parquet column")
    preview: list[dict]
    partial: bool = Field(description="cancelled before every scenario finished (resume it to finish)")
    notes: list[str] | None = Field(None, description="read before the numbers: what `relaxed` means, when any "
                                                      "scenario is")


def _case_of(inp: RunIn) -> str | None:
    return S.case_id(inp.spec)


def _hash_inputs(inp: RunIn) -> dict:
    """What decides a sweep's results: not its name, its cache switch or its scenario cap; the case as resolved (a
    snapshot's own)."""
    spec = {k: v for k, v in inp.spec.items() if k not in ("name", "cache", "max_scenarios")}
    return {"spec": {**spec, "case": S.case_id(inp.spec)}}


def _hash_extra(inp: RunIn) -> dict:
    """The case, the parameters' order (it lays out the points: canonical JSON sorts keys) and, for a command whose
    result depends on data beyond the case (a time series' inputs, a plug-in's archive), each scenario's stamp of
    that data, so a sweep is never answered from a finished one after its data changed."""
    from ..ops import validate
    from ..scenario import scenario_inputs

    out = {"case_fp": S.case_fp(inp.spec), "order": list(inp.spec["parameters"])}
    pl = S.plan(inp.spec)
    if pl.op.hash_extra is not None:
        seen: dict[str, dict] = {}
        for i in range(pl.n):
            args = scenario_inputs(pl.op, pl.task(i, True))
            key = json.dumps(args, sort_keys=True, default=str)
            if key not in seen:
                seen[key] = pl.op.hash_extra(validate(pl.op, args))
        out["data"] = digest(sorted(json.dumps(v, sort_keys=True, default=str) for v in seen.values()), 16)
    return out


def run_sweep(inp: RunIn, ctx) -> dict:
    return S.run(inp.spec, ctx, no_cache=inp.no_cache, limit=inp.limit)


class IdIn(Input):
    id: str = Field(description="a sweep run id (sw-…; `sweep list`)")


def _sweep_case(inp: IdIn) -> str | None:
    """The case a sweep run is on (its job's), so what is read from it carries the case's notice."""
    return J.doc_case(J.read(S.sweep_dir(inp.id)))


def run_status(inp: IdIn, ctx) -> dict:
    d = S.sweep_dir(inp.id)
    out = J.handle(J.status(d), d)
    if out["state"] in ("done", "cancelled"):
        out["next"] = [f"{brand.COMMAND} sweep summarize {inp.id}", f"{brand.COMMAND} sweep results {inp.id}"] + (
            [f"{brand.COMMAND} jobs resume {inp.id}"] if out["state"] == "cancelled" else [])
    return out


def run_cancel(inp: IdIn, ctx) -> dict:
    return J.cancel(S.sweep_dir(inp.id))


class ResultsIn(IdIn):
    sql: str | None = Field(None, description="one read-only DuckDB SELECT over the views `scenarios` (one row per scenario: its "
                                              "parameters, then each metric as a column named from its selector, "
                                              "branch.loading[100] → branch_loading_100, then status: ok, relaxed "
                                              "(limits relaxed at their penalty: relaxed_limits, status_label), "
                                              "diverged, failed or cancelled) and one per recorded array "
                                              "(bus_lmp, branch_loading, …); default: every scenario in order. Values "
                                              "keep full precision (a binding line reads 99.99999999999999 or "
                                              "100.00000000000003), so compare with a tolerance")
    limit: int = Field(50, ge=1, le=100000, description="rows returned (row_count is the full query's)")


def run_results(inp: ResultsIn, ctx) -> dict:
    return S.results(inp.id, inp.sql, inp.limit)


class SummarizeIn(IdIn):
    limit: int = Field(10, ge=1, le=1000, description="elements listed per recorded array (those that move most)")


def run_summarize(inp: SummarizeIn, ctx) -> dict:
    return S.summarize(inp.id, inp.limit)


class ListIn(Input):
    limit: int = Field(30, ge=1, le=1000)


def run_list(inp: ListIn, ctx) -> dict:
    return {"sweeps": S.list_sweeps(inp.limit), "next": [f"{brand.COMMAND} sweep summarize <run>"]}


register(Op("sweep.run", "Run a sweep: a design of scenarios (grid, random, lhs, montecarlo), each a real solve, on the "
            "worker pool into Parquet", RunIn, run_sweep, output=RunOut, group="scale", long=True, job_prefix="sw",
            case_of=_case_of, hash_extra=_hash_extra, hash_inputs=_hash_inputs,
            examples=[f"chatlmp sweep run {SPEC}", f"chatlmp sweep run {SPEC} --detach",
                      "chatlmp sweep run --input '{\"spec\": {\"case\": \"ieee118\", \"command\": \"dc\", \"edits\": "
                      "[{\"op\": \"load_scale\", \"area\": 1, \"factor\": \"$f\"}], \"parameters\": {\"f\": {\"range\": "
                      "[0.9, 1.1], \"steps\": 5}}, \"metrics\": [\"branch.p[7]\"]}}'"],
            next=["chatlmp sweep summarize <run>", "chatlmp sweep results <run> --sql \"select …\""]))
register(Op("sweep.status", "A sweep's state, progress (scenarios done, cache hits) and ETA", IdIn, run_status,
            group="scale", examples=["chatlmp sweep status sw-3f2a9c01d4e5"],
            next=["chatlmp sweep results <run>  (works on a running or cancelled sweep)"]))
register(Op("sweep.cancel", "Cancel a sweep: finished scenarios are kept, and `jobs resume` finishes it", IdIn, run_cancel,
            group="scale", examples=["chatlmp sweep cancel sw-3f2a9c01d4e5"],
            next=["chatlmp jobs resume <run>"]))
register(Op("sweep.results", "Query a sweep's Parquet results with DuckDB SQL (views: scenarios, bus_lmp, …)", ResultsIn,
            run_results, group="scale", case_of=_sweep_case,
            examples=["chatlmp sweep results sw-3f2a9c01d4e5",
                      "chatlmp sweep results sw-3f2a9c01d4e5 --sql \"select rating, avg(opf_lambda) from scenarios "
                      "group by rating order by rating\""],
            next=["chatlmp sweep summarize <run>"]))
register(Op("sweep.summarize", "Each metric's spread and its slope and R² against each parameter; for recorded arrays, "
            "the elements that move most (where prices move)", SummarizeIn, run_summarize, group="scale",
            case_of=_sweep_case,
            examples=["chatlmp sweep summarize sw-3f2a9c01d4e5", "chatlmp sweep summarize sw-3f2a9c01d4e5 --limit 20"],
            next=["chatlmp sweep results <run> --sql \"…\""]))
register(Op("sweep.list", "Recent sweeps, newest first", ListIn, run_list, group="scale",
            examples=["chatlmp sweep list"],
            next=["chatlmp sweep summarize <run>", "chatlmp sweep status <run>"]))
