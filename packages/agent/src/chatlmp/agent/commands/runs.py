"""Runs commands: list, show, open (docs/runs.md). The same index the UI's Runs page reads (`agent/runs.py`):
every job, sweep, tune and snapshot, with the command that reproduces each and a way to open its network in the UI."""
from __future__ import annotations

from pydantic import Field

from .. import runs as R
from ..ops import Input, Op, Output, register


class ListIn(Input):
    kind: str | None = Field(None, description="only these kinds, comma-separated: " + ", ".join(R.KIND_TITLES)
                             + ", or a plug-in command's (the result's `kinds` names every kind)")
    state: str | None = Field(None, description="only these states, comma-separated: " + ", ".join(R.STATES))
    case: str | None = Field(None, description="only runs on this case id (comma-separated for several)")
    limit: int = Field(50, ge=1, le=10000, description="rows returned (newest first); `matched` counts them all")


class ListOut(Output):
    runs: list[dict] = Field(description="id, kind, command, state, case, label, cli (the command that reproduces it), "
                                         "created, updated, elapsed_s, progress {done, total, eta_s}, error, snapshot")
    total: int = Field(description="every run in the index")
    matched: int = Field(description="runs that pass the filters (before `limit`)")
    counts: dict = Field(description="the whole index tallied by kind and by state")
    cases: list[str]
    active: int = Field(description="queued or running jobs")
    root: str = Field(description="where public cases' runs live (uploads keep theirs under the upload)")


class IdIn(Input):
    id: str = Field(description="a run id (n1-…, sw-…, tu-…, ts-…, …) or a snapshot id (`runs list`)")


class ShowIn(IdIn):
    limit: int = Field(20, ge=1, le=10000, description="rows of the run's tables (sweep scenarios, N-1 outages, …)")


class ShowOut(Output):
    id: str
    kind: str
    state: str
    case: str | None
    inputs: dict | None = Field(description="the inputs the job ran with (null for a snapshot)")
    reproduce: str | None = Field(description="the CLI command that runs it again")
    same_run: bool | None = Field(description="whether `reproduce` gives this run id again, so a finished run answers "
                                              "from its stored result: false after an engine change or a case rebuild, "
                                              "and always for a command whose every request is a new run "
                                              "(`per_request`); null when that cannot be told")
    per_request: bool | None = Field(None, description="whether every request of the job's command is a new run "
                                                       "(null for a snapshot)")
    mcp: dict | None = Field(description="the same run as an MCP tool call: {tool, arguments}")
    edit_lines: list[str] = Field(description="the edits of the run's network, each as `--edit` text")
    provenance: dict | None
    open: dict = Field(description="whether `runs open` can put its network in the UI, and what it opens; `stale` "
                                   "says why it cannot (the reasons `snapshot list` gives)")


class OpenIn(IdIn):
    scenario: int | None = Field(None, ge=0, description="a sweep's scenario index (default 0; `runs show` lists them)")


class OpenOut(Output):
    snapshot: str = Field(description="the snapshot id holding the run's case and edits")
    case: str
    edits: list[dict]
    ui: str = Field(description="the UI link: the network view with these edits in the undo history")
    cli: str


def run_list(inp: ListIn, ctx) -> dict:
    return R.list_runs(inp.kind, inp.state, inp.case, inp.limit)


def run_show(inp: ShowIn, ctx) -> dict:
    return R.show_run(inp.id, inp.limit)


def run_open(inp: OpenIn, ctx) -> dict:
    return R.open_run(inp.id, inp.scenario)


register(Op("runs.list", "Every job, sweep, tune and snapshot, newest first, as the UI's Runs page lists them", ListIn,
            run_list, output=ListOut, group="runs",
            examples=["chatlmp runs list", "chatlmp runs list --kind sweep,tune --state done",
                      "chatlmp runs list --case texas2k --limit 5"],
            next=["chatlmp runs show <id>", "chatlmp runs open <id>"]))
register(Op("runs.show", "One run: inputs, the command that reproduces it, provenance, and its detail (a sweep's "
            "summary and scenarios, a tune's trace, N-1's worst outages)", ShowIn, run_show, output=ShowOut, group="runs",
            examples=["chatlmp runs show sw-3f2a9c01d4e5", "chatlmp runs show n1-3f2a9c01d4e5 --limit 50"],
            next=["chatlmp runs open <id>", "chatlmp jobs results <id>"]))
register(Op("runs.open", "Save a run's network (a job's case and edits, a sweep scenario, a tune's best point) as a "
            "snapshot and print its UI link", OpenIn, run_open, output=OpenOut, group="runs", side_effects=True,
            examples=["chatlmp runs open n1-3f2a9c01d4e5", "chatlmp runs open sw-3f2a9c01d4e5 --scenario 7"],
            next=["chatlmp ui <snapshot>", "chatlmp ac --snapshot <snapshot>"]))
