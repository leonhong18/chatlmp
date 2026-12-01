"""Job commands: list, status, wait, cancel, resume, results (docs/agents.md, "Jobs")."""
from __future__ import annotations

import time

from pydantic import Field

from ... import brand
from .. import jobs as J
from .. import store
from ..errors import AgentError
from ..ops import Input, JobHandle, Op, register


class ListIn(Input):
    limit: int = Field(30, ge=1, le=1000, description="how many jobs, newest first")


class IdIn(Input):
    id: str = Field(description="a job id (n1-…, bc-…, sw-…, tu-…)")


class WaitIn(IdIn):
    timeout_s: float = Field(600, ge=0, description="give up (exit 6, job still running) after this long")


class ResultsIn(IdIn):
    limit: int = Field(10, ge=1, le=100000, description="rows of each ranked list")
    full: bool = Field(False, description="include every element's values (columnar)")


class ResumeIn(IdIn):
    wait_s: float = Field(0, ge=0, description="wait this long for it to finish (0 = return at once)")


def run_list(inp: ListIn, ctx) -> dict:
    return {"jobs": J.list_jobs(inp.limit)}


def run_status(inp: IdIn, ctx) -> dict:
    d = store.find_run(inp.id)
    return J.handle(J.status(d), d)


def run_wait(inp: WaitIn, ctx) -> dict:
    """The handle once the job is done; a job that ended any other way is an error with its own exit code."""
    d = store.find_run(inp.id)
    end = time.time() + inp.timeout_s
    while True:
        doc = J.status(d)
        if doc["state"] not in J.ACTIVE:
            break
        if time.time() >= end:
            raise AgentError("pending", f"job {inp.id} is still {doc['state']}", f"`{brand.COMMAND} jobs wait {inp.id}` again",
                             {"progress": doc.get("progress")})
        time.sleep(0.3)
    c = brand.COMMAND
    if doc["state"] == "failed":
        raise J.job_error(doc)
    if doc["state"] in ("cancelled", "lost"):
        why = "was cancelled" if doc["state"] == "cancelled" else "stopped: its process died"
        again = f"`{c} jobs resume {inp.id}` runs it again (a sweep keeps the scenarios it finished)"
        kept = doc["state"] == "cancelled" and J._has_result(d)  # `jobs results` answers a lost job with no results
        raise AgentError("cancelled", f"job {inp.id} {why}",
                         f"`{c} jobs results {inp.id}` has what finished; {again}" if kept else again,
                         {"state": doc["state"], "progress": J._final_progress(doc["state"], doc.get("progress"))})
    return J.handle(doc, d)


def run_cancel(inp: IdIn, ctx) -> dict:
    return J.cancel(store.find_run(inp.id))


def run_resume(inp: ResumeIn, ctx) -> dict:
    out, _ = J.resume(store.find_run(inp.id), detach=inp.wait_s == 0, wait_s=inp.wait_s or None)
    return out


def run_results(inp: ResultsIn, ctx) -> dict:
    return J.results(store.find_run(inp.id), inp)


register(Op("jobs.list", "Recent jobs, newest first, with state and progress", ListIn, run_list, group="jobs",
            examples=["chatlmp jobs list", "chatlmp jobs list --limit 5 --format table"],
            next=["chatlmp jobs status <id>", "chatlmp jobs results <id>"]))
register(Op("jobs.status", "One job's state, progress and ETA", IdIn, run_status, output=JobHandle, group="jobs",
            examples=["chatlmp jobs status sw-3f2a9c01d4e5"], aliases=["job_status"],
            next=["chatlmp jobs wait <id>  (until it finishes)", "chatlmp jobs results <id>  (once done)"]))
register(Op("jobs.wait", "Wait for a job to finish: exit 0 when done, 6 if still running at the timeout, 7 if it was "
            "cancelled or died, the job's own error if it failed", WaitIn, run_wait, output=JobHandle, group="jobs",
            examples=["chatlmp jobs wait n1-3f2a9c01d4e5 --timeout-s 120"], mcp=False,
            next=["chatlmp jobs results <id> --limit 20"]))
register(Op("jobs.cancel", "Cancel a job: finished work is kept", IdIn, run_cancel, output=JobHandle, group="jobs",
            examples=["chatlmp jobs cancel sw-3f2a9c01d4e5"], aliases=["job_cancel"],
            next=["chatlmp jobs results <id>  (what finished)", "chatlmp jobs resume <id>  (continue it)"]))
register(Op("jobs.resume", "Restart a cancelled, failed or lost job; finished scenarios come from the cache", ResumeIn,
            run_resume, group="jobs", examples=["chatlmp jobs resume sw-3f2a9c01d4e5"], aliases=["job_resume"],
            next=["chatlmp jobs wait <id>", "chatlmp jobs results <id>"]))
register(Op("jobs.results", "A finished job's result (re-presented with --limit / --full)", ResultsIn, run_results,
            group="jobs", examples=["chatlmp jobs results n1-3f2a9c01d4e5 --limit 50"], aliases=["job_results"],
            next=["chatlmp jobs results <id> --full  (every row, columnar)",
                  "chatlmp sweep results <id> --sql \"select …\"  (a sweep's Parquet tables)"]))
