"""Discovery (guide, doctor, commands, schema, edits, version), cases and snapshots."""
from __future__ import annotations

import json
import os
import shlex
import textwrap
import urllib.error
import urllib.request
from pathlib import Path
from typing import Literal

from pydantic import Field, field_validator, model_validator

from ... import brand, config, legacy, plugins  # noqa: F401  (config first: it adopts the settings' earlier names)
from ...present.results import attribution  # the credit a case's data asks for: every export writes it
from .. import store
from ..errors import EXIT, MEANING, AgentError
from ..hashing import SCHEMA_VERSION, engine_fingerprint, tool_version
from ..ops import BRIEF_CHARS, Input, Op, Output, register, registry
from ..target import TargetIn, edits_view, load_case_checked, make_snapshot, resolve, snapshot_staleness

# scripts/dev's ports (parallel worktrees move them with these variables)
UI_URL = f"http://127.0.0.1:{os.environ.get('CHATLMP_UI_PORT', '5180')}"
API_URL = f"http://127.0.0.1:{os.environ.get('CHATLMP_API_PORT', '8770')}"


# ---- discovery -------------------------------------------------------------------------------------------
class NoIn(Input):
    pass


class CommandsIn(Input):
    group: str | None = Field(None, description="only this group's commands (`groups` lists them), e.g. solve or jobs")


def run_commands(inp: CommandsIn, ctx) -> dict:
    from ..ops import owner

    ops = registry()
    rows = [
        {"command": op.name.replace(".", " "), "tool": op.tool_name, "group": op.group, "summary": op.brief,
         "long": op.long, "example": op.examples[0] if op.examples else None, "plugin": owner(op.name)}
        for op in sorted(ops.values(), key=lambda o: (o.group, o.name))] + [
        {"command": "mcp", "tool": None, "group": "agents", "summary": "the MCP server on stdio (docs/agents.md); not "
                                                                        "a command with a schema: `mcp --help` lists "
                                                                        "its flags",
         "long": False, "example": f"{brand.COMMAND} mcp", "plugin": plugins.CORE}]
    groups: dict[str, int] = {}
    for r in rows:
        groups[r["group"]] = groups.get(r["group"], 0) + 1
    if inp.group is not None:
        if inp.group not in groups:
            raise AgentError("invalid_input", f"no command group {inp.group!r}",
                             f"groups: {', '.join(sorted(groups))}")
        rows = [r for r in rows if r["group"] == inp.group]
    return {"name": brand.DISPLAY_NAME, "cli": brand.COMMAND,
            "groups": dict(sorted(groups.items())), "commands": rows,  # group: count (a mapping, never cut by the cap)
            "summaries": f"one line each, at most {BRIEF_CHARS} characters (a longer one ends in …): "
                         f"`{brand.COMMAND} schema <command>` gives the whole",
            "next": [f"{brand.COMMAND} schema <command>", f"{brand.COMMAND} <command> --help"]}


class SchemaIn(Input):
    command: str = Field(description="a command name, e.g. dc, opf, 'sweep run' or sweep.run")


def run_schema(inp: SchemaIn, ctx) -> dict:
    from ..ops import get

    if inp.command.strip() == "mcp":  # listed by `commands`, but the server, not a command with inputs and a result
        raise AgentError("usage", "`mcp` starts the MCP server on stdio: it has no input or output schema of its own",
                         f"`{brand.COMMAND} mcp --help` lists its flags; each of its tools takes and returns what its "
                         f"command does (`{brand.COMMAND} schema <command>`)")
    op = get(inp.command.strip().replace(" ", "."))
    return {"for": op.name, "summary": op.summary, "input": op.input_schema(), "output": op.output_schema(),
            "long": op.long, "examples": op.examples, "next": op.next}


def run_edits(inp, ctx) -> dict:
    from ..target import EDIT_RECIPES

    return {"edits": edits_view(),
            "recipes": [{**r, "example": f'{brand.COMMAND} dc --case texas2k --edit "{r["edit"]}"'} for r in EDIT_RECIPES],
            "shorthand": '--edit "<op> key=value …"; groups as kind:id (source=area:7); JSON objects also accepted',
            "branch_refs": "a case row, a name, or from-to[-ckt] in external bus numbers",
            "identity": "results name elements as edits take them: `bus` the number, `branch`/`gen` the case row "
                        "(null for an element an edit added), `key` the name (docs/flexibility.md, \"Identity\")"}


def run_version(inp, ctx) -> dict:
    return {"name": brand.DISPLAY_NAME, "cli": brand.COMMAND, "mcp_server": brand.MCP_SERVER,
            "version": tool_version(), "engine": engine_fingerprint(), "schema_version": SCHEMA_VERSION}


# ---- guide and doctor -------------------------------------------------------------------------------------
def launch() -> list[str]:
    """The command line that runs this install's CLI (append `mcp` for the server): `uv run --directory <checkout>`
    when it runs from its own source checkout (`config.REPO` holding the workspace's `pyproject.toml` and
    `packages/`, as `config.checkout()` finds it); otherwise the installed console script, by name when the one on PATH
    is this install's, else by its path; else this Python calling the CLI's entry point. Never a folder of an
    installed package (whose parent is site-packages, not a project)."""
    import shutil
    import sys

    from ... import config

    pkg = __name__.split(".")[0]
    repo = config.REPO
    if (repo / "pyproject.toml").is_file() and (repo / "packages").is_dir():
        return ["uv", "run", "--directory", str(repo), brand.COMMAND]
    bin_dir = Path(sys.executable).parent  # the environment's own scripts (a venv, a `uv tool` install)
    script = next((p for p in (bin_dir / brand.COMMAND, bin_dir / f"{brand.COMMAND}.exe") if p.is_file()), None)
    if script is not None:
        on_path = shutil.which(brand.COMMAND)
        same = on_path is not None and Path(on_path).resolve() == script.resolve()
        return [brand.COMMAND] if same else [str(script)]
    return [sys.executable, "-c", f"import sys; from {pkg}.agent.cli import main; sys.exit(main())"]


def _launch() -> str:
    """How an MCP client starts the server (`launch()`, then `mcp`), as one shell line."""
    import shlex

    return shlex.join([*launch(), "mcp"])


def guide_text() -> str:
    """The one-page guide: plain text like --help, the one output that is not JSON (docs/agents.md, "Start here")."""
    from ...config import DATA

    from ..mcp import shell_only

    c, ops = brand.COMMAND, registry()
    shell = ", ".join(f"`{w}`" for w in shell_only())
    jobs =", ".join(o.name.replace(".", " ") for o in sorted(ops.values(), key=lambda o: o.name) if o.long)
    codes = "\n".join(f"  {EXIT[k]}  {k:<15} {MEANING[k]}" for k in sorted(EXIT, key=lambda k: (EXIT[k], k)))
    eight = [("dc --case texas2k", "DC power flow: the most loaded branches"),
             ('ac --case texas2k --edit "branch_status branch=1834 on=false"',
              "AC power flow: flows, voltages, losses"),
             ("opf --case texas2k", "DC-OPF: lambda, LMPs, binding constraints"),
             ("ptdf --case texas2k --source area:7 --sink area:4", "transfer factors and the first limit in MW"),
             ("lodf --case texas2k --outage 1834", "outage factors and post-outage flows"),
             ("n1 --case texas2k --detach", "full AC N-1 over every outage (a job)"),
             ("sweep run examples/sweeps/corridor.yaml", "many scenarios into Parquet (a job)"),
             ("tune run examples/tune/first-overload.yaml", "an optimiser over inputs (a job)")]
    lines = [f"  {c} {cmd}" for cmd, _ in eight]
    w = max(len(x) for x in lines if len(x) < 70) + 2  # a longer command puts its description on the next line
    eight = "\n".join(x.ljust(w) + d if len(x) < w else f"{x}\n{'':{w}}{d}" for x, (_, d) in zip(lines, eight))
    return f"""\
{brand.DISPLAY_NAME} ({c}): power flow, contingency analysis, sensitivities, sweeps and tuning on local network
models, from a shell or over MCP. Every number a network command gives (dc, ac, opf, ptdf, n1, sweeps, tunes) is
a real solve of the network as edited: nothing is learned or interpolated. A plug-in's commands can be other models
(estimated from data rather than solved): read each one's summary (`{c} commands`) and its
plug-in's own guide (PLUG-INS below) before quoting a number. Nothing leaves 127.0.0.1.

OUTPUT
  Each command prints one JSON document on stdout; progress and logs go to stderr. A solve's result is already
  compact (a summary and the top --limit rows, default 10), so there is no need to cut it with head. A listing is
  whole and can be long: `commands --group <group>` gives one group's commands.
    --limit N                      more or fewer rows in each ranked list
    --full                         every bus, branch and unit, as columns
    --format table                 aligned text, for people
    --format parquet --out DIR     every element table as a Parquet file
  NaN and infinity are null. Every solve and job result carries `provenance` (engine, case, edits, run hash, cache)
  and, on a case with one, `notice`: repeat it, whole, with the result. An OPF status "Optimal (3 limits relaxed at
  penalty)" means its prices carry the penalty: say so. This guide and --help are the only outputs not in JSON.

TARGETS, EDITS AND SNAPSHOTS
  A network command acts on a target: a case or a snapshot, plus edits applied in order.
    --case texas2k                 a case id (required): `{c} cases list`; `{c} doctor` says which are built
    --snapshot 7c1e9a2f04b1        a saved case + edits
    --edit "<op> key=value ..."    repeatable; a JSON object works too
  Edit ops: branch_status, branch_rating, branch_impedance, constraint_limit, load_scale, transfer, gen_p, gen_v,
  gen_status, renewables, cost_model, reset. `{c} edits` gives each one's fields. For example
    --edit "branch_status branch=1834 on=false"    --edit "load_scale area=7 factor=1.1"
  A branch is its case row (1834), its name or from-to[-ckt] in bus numbers (5001-5002-1); a bus is its number; a
  unit is its case row or name. Results name elements the same way (`branch`/`gen` the case row, `key` the name),
  so a row you read is a reference you can edit. Sources and sinks are kind:id: bus:5001, area:7, zone:3, buses:1,2,3 or system:0. Find elements:
    {c} cases show texas2k --elements branch --query houston --limit 5
  `{c} snapshot create --case texas2k --edit ... --label ...` saves a target and prints its id (a hash of the
  case and edits); `{c} ui <id>` opens it in the UI. The same target and inputs give the same run hash, and
  results are cached by it, so asking again is free.

EIGHT COMMANDS
{eight}
  Sweep and tune specs are YAML (`{c} schema 'sweep run'`); the repo's examples/ has one of each. Then
  `{c} commands` lists all {len(ops) + 1} commands, one line each, `{c} <command> --help` gives flags, examples
  and the next step, and `{c} schema <command>` gives the whole summary and the input and output JSON Schemas.

JOBS
  Long commands are jobs: {jobs}.
  In the foreground they wait (progress on stderr); --detach returns the job handle at once and --wait S returns
  it after S seconds. The same command twice finds the same job.
    {c} n1 --case texas2k --detach         {{"job": "n1-...", "state": "queued", ...}}
    {c} jobs wait <job> --timeout-s 300    the handle when done (exit 0), or exit 6 while it still runs
    {c} jobs results <job> --limit 20      the result
  `jobs status`, `jobs cancel` (finished work is kept) and `jobs resume` do what they say. Where a sandbox stops
  the worker pool from starting, jobs run serially in their own process: exact, slower, and provenance.pool says so.

EXIT CODES
  Every non-zero exit prints {{"error": {{"code", "message", "fix"}}}}: do what the fix says. A diverged AC solve (5),
  an unfinished job's handle (6) and a cancelled job's partial result (7) print the result with `error` beside it.
  0  ok
{codes}

MCP
  `{c} mcp` serves the same commands as MCP tools on stdio with the same schemas; a tool's arguments are the
  JSON fields of `{c} schema <command>`. It lists the core tools (dc, opf, n1, jobs_status, ...) and `run`,
  which runs any other command by name; `--all-tools` lists each as its own tool. Only from a shell:
  {shell}. Connect Claude Code with
    claude mcp add {brand.MCP_SERVER} -- {_launch()}
  or give any MCP client that command. A long tool waits up to wait_s (20 s), then returns its handle: poll
  jobs_status, then fetch jobs_results.

PLUG-INS
{_plugin_lines(ops)}

DATA
  Cases are read from $CHATLMP_DATA (else the settings file, else the platform default), here
    {DATA}
  Results, snapshots and jobs are written under $CHATLMP_AGENT_DATA (or the same directory), here
    {store.agent_root()}
  An uploaded model keeps its own results under its upload. `{c} doctor` checks the setup and lists the
  inputs the installed features read that are missing (the test cases need none), each with the docs section on
  getting it (a page in the source repository of the package that added it, not installed with the tool).
"""


def _plugin_lines(ops: dict) -> str:
    """The guide's PLUG-INS section: every loaded plug-in (one that adds no commands of its own, as a package served by
    another's commands, says so), the command words it adds, and its own guide: the command its `Plugin.guide` names,
    else an op of its own named `<word>.guide`."""
    from ..ops import owner

    c, out = brand.COMMAND, []
    for p in plugins.loaded():
        mine = sorted((o for o in ops.values() if owner(o.name) == p.name), key=lambda o: o.name)
        out.append(f"  {p.title or p.name} ({p.name})")
        if mine:
            words = sorted({o.name.split(".")[0] for o in mine})
            groups = sorted({o.group for o in mine})
            out.append(f"    adds {len(mine)} commands: {', '.join(f'`{w}`' for w in words)}")
            out.append(f"    in the groups {', '.join(groups)} (`{c} commands --group <group>` lists one)")
        else:
            out.append("    adds no commands of its own" + (f" (it needs {', '.join(p.requires)})" if p.requires else ""))
        named = " ".join(p.guide.split())
        own = sorted(o.name.replace(".", " ") for o in mine if o.name.endswith(".guide"))
        if named and _is_document(named):  # a page to read, never printed as a command to run
            where = "" if named.startswith(("http://", "https://")) else " (a page in its package's source repository)"
            out.append(f"    start with its guide, {named}{where}"
                       + (f"; then {', '.join(f'`{c} {g}`' for g in own)}" if own else ""))
        elif named or own:
            out.append(f"    start with {', '.join(f'`{c} {g}`' for g in ([named] if named else own))}")
    if not out:
        return ("  None installed. Plug-in packages (a market's, for example) add their own commands, and their own "
                "guide,\n  and are listed here once installed (`doctor` names the loaded ones).")
    return "\n".join(["  Installed plug-ins add their own commands; `doctor` names each one's package:", *out])


def _is_document(guide: str) -> bool:
    """Whether a plug-in's `guide` names a page to read (a URL, or one path ending .md, .rst, .txt or .html) rather
    than the command that prints its guide (plugins.py `Plugin.guide`)."""
    if guide.startswith(("http://", "https://")):
        return True
    return " " not in guide and Path(guide).suffix.lower() in (".md", ".rst", ".txt", ".html")


class GuideOut(Output):
    text: str = Field(description="the guide, as plain text")


def run_guide(inp, ctx) -> dict:
    return {"text": guide_text()}


class DoctorIn(Input):
    ui: bool = Field(True, description="check whether the UI and API answer on 127.0.0.1 (one short request each)")


class DoctorOut(Output):
    ok: bool = Field(description="at least one case is available and results can be written")
    data: dict = Field(description="the data directory (cases) and the agent directory (results, snapshots, jobs), "
                                   "where each was set, the per-user settings file with the variables it supplied, "
                                   "and `earlier_names`: each variable set under its deprecated earlier name, "
                                   "{current name: earlier name} (docs/architecture.md \"Earlier names\")")
    plugins: list[dict] = Field(description="the plug-ins loaded, in load order (docs/extending.md \"Plug-ins\"): "
                                            "name, title, module, where it was found (an entry point, or "
                                            "CHATLMP_PLUGINS), its distribution's version and the plug-ins it "
                                            "requires; every case, input and feature below names its `plugin` "
                                            "(\"core\" for the core's own)")
    cases: list[dict] = Field(description="every case: id, available, the reason when it is not, uploaded, the "
                                          "plugin that registered it, and the notice its provider declares (null "
                                          "when none)")
    workers: dict = Field(description="the worker pool's size, where it comes from, and whether it runs as processes "
                                      "or (where none can start, as in an agent sandbox) serially in-process")
    versions: dict = Field(description="tool, engine, schema and the main libraries")
    interfaces: dict = Field(description="the CLI on PATH, the MCP launch command, the UI and API")
    pypsa: dict = Field(description="the default engine of each of dc, ac and opf (`engines`: the kernel, unless the "
                                    "approximation lab's accuracy gate sends one back to PyPSA; its results file and "
                                    "run date are `lab`); when a PyPSA OPF runs in a short-lived process (`isolate`: "
                                    "the CHATLMP_PYPSA_ISOLATE mode and the case size it starts at); and the PROJ "
                                    "fork guard: installed in this process (null before a Network is built) and "
                                    "available (docs/pypsa.md)")
    inputs: list[dict] = Field(description="every input the features read (the core's basemap, and each installed "
                                           "plug-in's, such as downloads, build outputs or local databases): "
                                           "present, what is missing, the features that "
                                           "need it or run with less without it, how to get it, `doc`, the docs "
                                           "section that explains it, and the `plugin` that added it")
    features: dict = Field(description="each feature (the core's basemap, and each installed plug-in's cases, views "
                                       "and tools): `ready` (it runs now: for one built from data, once its build "
                                       "output exists), the `missing` inputs it cannot "
                                       "be built or run without, the absent inputs it runs `degraded_without`, and "
                                       "the `plugin` that added it")
    problems: list[str] = Field(description="what is wrong or missing, each with what to do (an absent optional "
                                            "input is listed under `inputs`, not here)")


def _writable(path: Path) -> bool:
    """Whether `path` (or, if it does not exist yet, the nearest directory above it) can be written; creates nothing."""
    p = Path(path)
    while not p.exists() and p.parent != p:
        p = p.parent
    return os.access(p, os.W_OK)


def _answers(url: str) -> bool:
    try:
        with urllib.request.urlopen(url, timeout=0.5):
            return True
    except Exception:
        return False


def run_doctor(inp: DoctorIn, ctx) -> dict:
    import platform
    import shutil
    from importlib.metadata import PackageNotFoundError, version

    from ...cases import providers
    from ...config import DATA, FROM_SETTINGS, SETTINGS_FILE
    from ...engine import parallel

    c, agent = brand.COMMAND, store.agent_root()
    problems = []
    env = os.environ.get
    def set_by(var: str, default: str) -> str:
        return "the settings file" if var in FROM_SETTINGS else var if env(var) else default

    data = {"dir": str(DATA), "exists": DATA.is_dir(),
            "set_by": set_by("CHATLMP_DATA", "default (the platform's user data directory)"),
            "agent_dir": str(agent), "agent_dir_writable": _writable(agent),
            "agent_set_by": set_by("CHATLMP_AGENT_DATA", "the data directory"),
            "settings_file": None if SETTINGS_FILE is None else str(SETTINGS_FILE),
            "settings_file_exists": SETTINGS_FILE is not None and SETTINGS_FILE.is_file(),
            "from_settings": sorted(FROM_SETTINGS), "earlier_names": dict(sorted(legacy.ADOPTED.items()))}
    if not data["exists"]:
        problems.append(f"the data directory {DATA} does not exist: set CHATLMP_DATA (in the environment or in "
                        f"the settings file {SETTINGS_FILE}) to where the cases are, or download the public cases "
                        f"there with `{c} cases fetch` (`{c} cases import <file>` imports a model of your own)")
    if not data["agent_dir_writable"]:
        problems.append(f"results cannot be written under {agent}: set CHATLMP_AGENT_DATA to a writable directory")
    from .. import testhooks

    if env(testhooks.VAR):  # the settings file and the earlier name set it as the environment does
        where = legacy.ADOPTED.get(testhooks.VAR) or set_by(testhooks.VAR, "")
        problems.append(f"{testhooks.VAR} is set (by {where}): the test-only hooks are on, so a job can stop at a "
                        "pause point until it is killed; unset it (it is for the agent hardening tests only, "
                        "docs/testing.md)")
    from ...cases import notice_of, owner as case_owner

    loaded = plugins.summary()
    cases = []
    for p in providers():
        ok, why = p.available()
        cases.append({"id": p.id, "available": ok, "reason": why or None,
                      "uploaded": bool(getattr(p, "uploaded", False)), "plugin": case_owner(p.id),
                      "notice": notice_of(p)})
    first = next((x["id"] for x in cases if x["available"]), None)
    no_case = (f"download the public cases with `{c} cases fetch` (docs/data.md), import a model of your own with "
               f"`{c} cases import <file>`, or point CHATLMP_DATA at a directory that has them")
    theirs = [x for x in cases if x["plugin"] != plugins.CORE and not x["uploaded"] and x["reason"]]
    if theirs:  # an installed plug-in's cases come its own way: each one's reason says how (its provider's words)
        owners = sorted({x["plugin"] for x in theirs})
        no_case += (f"; the installed plug-ins' cases ({', '.join(owners)}) come their own way, each one's `reason` in "
                    f"`cases` says how, for {theirs[0]['id']}: {theirs[0]['reason']}")
    if first is None:
        problems.append(f"no case is available: {no_case}")
    parallel.pool()  # creating it starts no process; it says whether processes can start here
    pool = {"count": parallel.workers(), "cpus": os.cpu_count(),
            "set_by": "CHATLMP_WORKERS" if env("CHATLMP_WORKERS") else "default (CPUs - 2, at most 10)",
            "mode": "serial" if parallel.FALLBACK else "processes", "reason": parallel.FALLBACK}
    if parallel.FALLBACK:
        problems.append(f"no process pool can start here ({parallel.FALLBACK}; an agent sandbox?): jobs run one task "
                        "at a time in their own process, exact but slower; run outside the sandbox for full speed")
    libs = {}
    for lib in ("numpy", "scipy", "highspy", "pypsa", "linopy", "pydantic", "pyarrow", "duckdb"):
        try:
            libs[lib] = version(lib)
        except PackageNotFoundError:
            libs[lib] = None
    versions = {"tool": tool_version(), "engine": engine_fingerprint(), "schema_version": SCHEMA_VERSION,
                "python": platform.python_version(), **libs}
    from ...approx import engine_defaults
    from ...pypsa_model import fork_guard_status

    from ...pypsa_model import isolate

    try:
        iso = {"mode": isolate.mode(), "min_buses": isolate.ISOLATE_BUSES}
    except ValueError as e:
        iso = {"mode": None, "min_buses": isolate.ISOLATE_BUSES}
        problems.append(f"{e} (docs/pypsa.md)")
    from ...approx import lab_results
    from ...config import APPROX_RESULTS

    lab = {"results": None if APPROX_RESULTS is None else str(APPROX_RESULTS),
           "generated": lab_results().get("generated")}
    if APPROX_RESULTS is None:
        problems.append("no approximation-lab results (docs/approximations.json, or the wheel's "
                        "chatlmp/approximations.json): the session defaults are the built-in ones; "
                        "reinstall the tool")
    # imports neither PyPSA nor pyproj
    pypsa = {"engines": engine_defaults(), "lab": lab, "isolate": iso, "fork_guard": fork_guard_status()}
    if not pypsa["fork_guard"]["available"]:
        problems.append("no PROJ library is bundled with pyproj (a conda or system PROJ?): the fork guard cannot be "
                        "installed, so job runners and pool workers started after a Network is built may crash; "
                        "install pyproj's wheel (docs/pypsa.md)")
    interfaces = {"cli": shutil.which(c), "mcp": _launch(), "ui": UI_URL, "api": API_URL}
    if not interfaces["cli"]:
        problems.append(f"`{c}` is not on PATH: run it as `uv run {c}` in the repo, or install it with "
                        f"`uv tool install --from <repo> {c}`")
    if inp.ui:
        interfaces["ui_running"] = _answers(UI_URL)
        interfaces["api_running"] = _answers(f"{API_URL}/api/health")
    from ...inputs import report

    inputs, features = report()
    out = {"ok": first is not None and data["agent_dir_writable"], "data": data, "plugins": loaded, "cases": cases,
           "workers": pool, "versions": versions, "interfaces": interfaces, "pypsa": pypsa, "inputs": inputs,
           "features": features, "problems": problems}
    if first is None:
        raise AgentError("unavailable", f"no case is available in {DATA}", no_case, out)
    out["next"] = [f"{c} guide", f"{c} dc --case {first}"]
    unready = {k for k, f in features.items() if not f["ready"]}
    if unready:  # each input's own page (its package's guide), never one page for every package's inputs
        guides = sorted({r["doc"].split("#")[0] for r in inputs if not r["present"]})
        if guides:
            out["next"].append(f"{', '.join(guides)}: how to get each missing input (`inputs[].doc` names the section)")
        else:  # every input is here and a feature still waits for its build
            guides = sorted({r["doc"].split("#")[0] for r in inputs if unready & set(r["needed_for"])})
            out["next"].append(f"{', '.join(guides) or 'the plug-in guide of each feature not ready'}: how to build "
                               "each feature not ready (`features` names them)")
    if interfaces.get("ui_running") is False:
        out["next"].append("scripts/dev in the repo starts the UI (optional)")
    from ...config import UNREAD_LEGACY_SETTINGS

    if UNREAD_LEGACY_SETTINGS is not None:
        out["next"].append(f"the settings file under the earlier name, {UNREAD_LEGACY_SETTINGS}, is no longer read "
                           f"(the new one, {SETTINGS_FILE}, is): move anything it still sets there, then delete it")
    if legacy.ADOPTED:  # still read until 0.2.0: a reminder, not a problem
        out["next"].append(f"rename the deprecated {', '.join(sorted(set(legacy.ADOPTED.values())))} to "
                           f"{', '.join(sorted(legacy.ADOPTED))} (environment or settings file; docs/architecture.md "
                           "\"Earlier names\")")
    return out


register(Op("guide", "How the tool works, in one page of plain text: targets and edits, eight commands, jobs, exit "
            "codes, MCP and where data lives (start here)", NoIn, run_guide, None, GuideOut,
            group="discover", examples=["chatlmp guide", "chatlmp guide --format json"],
            next=["chatlmp doctor  (which cases are built)", "chatlmp commands  (every command)"]))
register(Op("doctor", "Check the setup: the data directory, which cases are available and why not, which data "
            "inputs are missing and the doc section on getting each, workers, versions, the CLI on PATH, and whether "
            "the UI answers (exit 4 when no case is available)", DoctorIn,
            run_doctor, None, DoctorOut, group="discover",
            examples=["chatlmp doctor", "chatlmp doctor --no-ui --format table"],
            next=["chatlmp guide", "chatlmp cases list"]))
register(Op("commands", "Every command with a one-line summary (--group for one group's)", CommandsIn, run_commands,
            group="discover", narrow=("group",), examples=["chatlmp commands", "chatlmp commands --group jobs"],
            next=["chatlmp schema <command>", "chatlmp <command> --help"]))
register(Op("schema", "The input and output JSON Schemas of a command", SchemaIn, run_schema, group="discover",
            examples=["chatlmp schema opf", "chatlmp schema 'sweep run'"],
            next=["chatlmp <command> --input @inputs.json  (the whole input as one JSON document)"]))
register(Op("edits", "The edit vocabulary (ops, fields and their schemas)", NoIn, run_edits, group="discover",
            examples=["chatlmp edits"],
            next=['chatlmp dc --case <id> --edit "branch_status branch=<k> on=false"',
                  'chatlmp dc --case texas2k --edit "set branch=1834 rate=78.1"  (a line derated to 80%: the recipes)',
                  'chatlmp opf --case texas2k --edit "set gen=12 pmax=398.3" --edit "gen_status gen=13 on=false"',
                  'chatlmp snapshot create --case <id> --edit "..." --label "..."']))
register(Op("version", "Tool, engine and schema versions", NoIn, run_version, group="discover",
            examples=["chatlmp version"], next=["chatlmp doctor  (the whole setup)"]))


# ---- cases -----------------------------------------------------------------------------------------------
def run_cases_list(inp, ctx) -> dict:
    from ...cases import notice_of, owner, providers

    out = []
    for p in providers():
        ok, why = p.available()
        out.append({"id": p.id, "title": p.title, "available": ok, "reason": why or None,
                    "uploaded": bool(getattr(p, "uploaded", False)), "description": p.description,
                    "plugin": owner(p.id), "notice": notice_of(p)})
    return {"cases": out, "next": [f"{brand.COMMAND} cases show <id>"]}


class CasesShowIn(Input):
    id: str = Field(description="a case id")
    case: str | None = Field(None, description="the case id, as every other command takes it (instead of the "
                                               "positional id)")
    elements: Literal["bus", "branch", "gen", "area", "zone"] | None = Field(None, description="list elements of one kind")
    query: str | None = Field(None, description="filter elements by name, label, fuel or number (case-insensitive)")
    limit: int = Field(25, ge=1, le=100000)

    @model_validator(mode="before")
    @classmethod
    def _case_is_id(cls, data):
        """`--case <id>` names the case as it does everywhere else; given with a different positional id, refused."""
        if isinstance(data, dict) and data.get("case") is not None:
            if data.get("id") is not None and data["id"] != data["case"]:
                raise AgentError("invalid_input", f"two cases named: {data['id']!r} and --case {data['case']!r}",
                                 f"give one: `{brand.COMMAND} cases show {data['case']}`")
            data = {**data, "id": data["case"]}
        return data


def run_cases_show(inp: CasesShowIn, ctx) -> dict:
    import numpy as np

    from ...model.case import BASE_KV, BUS_AREA, PMAX, RATE_A, ZONE

    c = load_case_checked(inp.id)
    # the areas that hold buses, as `case.areas` counts them; an area the case names but no bus is in is listed apart
    held = {int(a) for a in np.unique(c.bus[:, BUS_AREA])}
    empty = {str(k): v for k, v in sorted(c.area_names.items()) if int(k) not in held}
    out = {"case": c.summary(), "kind": c.meta.get("kind", "grid"),
           "areas": {str(k): v for k, v in sorted(c.area_names.items()) if int(k) in held},
           **({"areas_without_buses": empty} if empty else {}),
           "zones": {str(k): v for k, v in sorted(c.zone_names.items())} if len(c.zone_names) <= 200 else
           {"count": len(c.zone_names)},
           "cost_models": sorted(c.meta.get("cost_models", {})), "renewables": c.meta.get("pmax_nameplate") is not None,
           "contingency_list": len(c.meta.get("contingencies") or []) or None,
           "caveats": c.meta.get("caveats")}
    from ...cases import notice

    text = notice(inp.id)
    if text is not None:  # as on every result on the case
        out["notice"] = text
    if inp.elements:
        from ...pypsa_model import build  # the builder's names, without PyPSA (tests/test_startup.py)

        grid = c.meta.get("kind") != "market"
        keys = {"bus": build.bus_names, "branch": build.branch_names, "gen": build.gen_names}.get(inp.elements)
        keys = keys(c) if keys is not None and grid else None
        q = (inp.query or "").lower()
        rows = []
        if inp.elements == "bus":
            for i in range(c.nb):
                r = {"bus": int(c.bus[i, 0]), **({"key": keys[i]} if keys else {}), "name": c.bus_names[i],
                     "kv": float(c.bus[i, BASE_KV]),
                     "area": int(c.bus[i, BUS_AREA]), "zone": int(c.bus[i, ZONE])}
                if not q or q in r["name"].lower() or q == str(r["bus"]):
                    rows.append(r)
        elif inp.elements == "branch":
            kv = c.branch_kv()
            for k in range(c.nl):
                lab = c.branch_label(k)
                if not q or q in lab.lower() or q in f"{int(c.branch[k, 0])}-{int(c.branch[k, 1])}" or q == str(k) \
                        or (keys and q == keys[k].lower()):
                    rows.append({"branch": k, **({"key": keys[k]} if keys else {}), "label": lab, "from": int(c.branch[k, 0]), "to": int(c.branch[k, 1]),
                                 "ckt": c.branch_ckt[k].strip(), "kv": float(kv[k]), "kind": str(c.branch_kind[k]),
                                 "rating": float(c.branch[k, RATE_A])})
        elif inp.elements == "gen":
            for g in range(c.ng):
                b = c.gen_bus[g]
                r = {"gen": g, **({"key": keys[g]} if keys else {}), "bus": int(c.bus[b, 0]), "name": c.bus_names[b],
                     "fuel": c.gen_fuel[g], "pmax": float(c.gen[g, PMAX])}
                if not q or q in r["name"].lower() or q in r["fuel"].lower() or q == str(g) or q == r.get("key", "").lower():
                    rows.append(r)
        else:
            names = c.area_names if inp.elements == "area" else c.zone_names
            col = BUS_AREA if inp.elements == "area" else ZONE
            for k in sorted(set(c.bus[:, col].astype(int))):
                name = names.get(k, f"{inp.elements} {k}")
                if not q or q in name.lower() or q == str(k):
                    m = c.bus[:, col] == k
                    rows.append({inp.elements: k, "name": name, "buses": int(m.sum()),
                                 "load_mw": round(float(c.bus[m, 2].sum()), 1)})
        out["elements"] = {"kind": inp.elements, "matched": len(rows), "rows": rows[: inp.limit]}
    return out


class ImportIn(Input):
    files: list[str] = Field(min_length=1, description="paths of the model files (RAW, CIM/CGMES, MATPOWER, AUX; "
                                                       "with .con/.mon/.sub, costs; a PyPSA .nc with its sidecar, "
                                                       "or a PyPSA CSV folder's files; zips are expanded), each "
                                                       "with its own file name")
    title: str | None = None


def run_cases_import(inp: ImportIn, ctx) -> dict:
    from ...cases import uploads as U
    from ...importers.build import import_upload as _import

    paths = [Path(f).expanduser() for f in inp.files]
    folders = [str(p) for p in paths if p.is_dir()]
    if folders:  # an upload takes files: a folder's own files are named one by one (a shell glob)
        raise AgentError("invalid_input", f"{', '.join(folders)}: a directory, not a model file",
                         f"name the files in it: `{brand.COMMAND} cases import {shlex.quote(folders[0])}/*.csv` for "
                         "a PyPSA CSV folder; for CGMES, each profile's .xml or a zip of them (docs/import.md)")
    missing = [str(p) for p in paths if not p.is_file()]
    if missing:
        raise AgentError("not_found", f"no such file: {', '.join(missing)}",
                         "check the path (a relative one starts in the working directory); "
                         f"`{brand.COMMAND} cases import` takes the model's own files (docs/import.md)")
    names: dict[str, list[str]] = {}
    for p in paths:  # case-folded: on macOS `Model.raw` and `model.raw` are one file
        names.setdefault(U.safe_name(p.name).casefold(), []).append(str(p))
    same = [f"{n} ({', '.join(ps)})" for n, ps in names.items() if len(ps) > 1]
    if same:  # one would overwrite the other in the upload
        raise AgentError("invalid_input", f"several files named alike: {'; '.join(same)}",
                         "give each file its own name (copy or rename one)")
    uid = U.create(inp.title)
    try:
        for p in paths:
            with open(p, "rb") as fh:
                U.add_file(uid, p.name, iter(lambda: fh.read(1 << 20), b""))
        res = _import(uid)
    except Exception as e:
        U.delete(uid)  # nothing half-made is left behind: the CLI has no way to remove it
        raise AgentError("invalid_input", f"import failed: {type(e).__name__}: {e}",
                         "see docs/import.md for the formats and companions each importer reads") from None
    rep = res["report"]
    return {"case": res["case"], "report": {k: rep.get(k) for k in ("format", "version", "counts", "warnings", "skipped",
                                                                    "notes", "ms")},
            "sealed": "the model and everything derived from it stay under " + str(U.upload_path(uid)),
            "next": [f"{brand.COMMAND} ac --case {res['case']['id']}"]}


class ExportIn(Input, TargetIn):
    to: Literal["raw", "m", "pypsa", "psse", "matpower"] = Field(
        "raw", description="PSS/E RAW v33 (raw, or psse), MATPOWER .m (m, or matpower), or a PyPSA netCDF (pypsa: the "
                           "session's Network with its edits and operating point; a .gs.json.gz sidecar beside it when "
                           "the case needs one)")
    path: str = Field(description="the file to write (a .nc for --to pypsa)")

    @field_validator("to")
    @classmethod
    def _format_name(cls, v: str) -> str:
        return {"psse": "raw", "matpower": "m"}.get(v, v)  # the summary's names for the two text formats


def run_cases_export(inp: ExportIn, ctx) -> dict:
    r = resolve(inp)
    from ..target import session_for

    s = session_for(r)
    out = Path(inp.path).expanduser()
    if inp.to == "pypsa":
        return _export_pypsa(inp, r, s)
    out.parent.mkdir(parents=True, exist_ok=True)
    c = s.case.copy()
    # bake the working state into the tables: status, dispatch, setpoints, loads
    c.branch[:, 10] = s.state.branch_on.astype(float)
    c.gen[:, 7] = s.state.gen_on.astype(float)
    c.gen[:, 1], c.gen[:, 5], c.gen[:, 8] = s.state.pg, s.state.vg, s.state.pmax
    c.bus[:, 2], c.bus[:, 3] = s.pd, s.qd
    note = attribution(s.case)
    from ...cases import notice

    text = notice(r.case_id)  # the case's notice rides in the file as a comment its readers skip
    if inp.to == "raw":
        from ...importers.psse_write import write_raw

        out.write_text(write_raw(c, note, text))
    else:
        out.write_text(_write_m(c, note, text))
    return {"written": str(out), "format": inp.to, "case": r.case_id, "state": r.snapshot_id, "edits": len(r.edits),
            "buses": c.nb, "branches": c.nl, **({"attribution": note} if note else {}),
            **({"notice_kept": NOTICE_KEPT[inp.to]} if text else {}),
            "next": [f"{brand.COMMAND} cases import {shlex.quote(str(out))}  (open the written file as an uploaded case)"]}


# Where an exported file keeps the case's notice, whole, and what reads it back (`importers.build.carried_notice`).
NOTICE_KEPT = {
    "raw": "whole, as the file's second heading line (\"Notice: …\"); PSS/E itself shows only the first 60 characters of "
           "a heading line, so read the notice in the file or in this result; `cases import` reads it back",
    "m": "whole, as `%` comment lines after the function line (\"% Notice: …\"), which MATPOWER readers skip; `cases "
         "import` reads it back",
    "pypsa": "whole, in the network's metadata (`n.meta[\"notice\"]`); `cases import` reads it back",
}


def _export_pypsa(inp: ExportIn, r, s) -> dict:
    from ...pypsa_model import io
    from ...pypsa_model.export import session_network

    if s.net is None:
        raise AgentError("invalid_input", f"{r.case_id} is a PTDF-form market case: it has no network to export",
                         "export a grid case (texas2k, ieee118, ieee300, an upload)")
    out = Path(inp.path).expanduser()
    if out.suffix.lower() != ".nc":
        raise AgentError("invalid_input", f"--to pypsa writes netCDF: {out.name} should end in .nc",
                         f"--path {out.with_suffix('.nc')}")
    out.parent.mkdir(parents=True, exist_ok=True)
    from ...cases import notice

    n = session_network(s)
    note, text = attribution(s.case), notice(r.case_id)
    # beside the network's own metadata, where any PyPSA user reading the file sees them
    n.meta = {**n.meta, **({"attribution": note} if note else {}), **({"notice": text} if text else {})}
    files = io.save(n, out)
    return {"written": str(out), "sidecar": files["sidecar"], "format": "pypsa", "case": r.case_id,
            "state": r.snapshot_id, "edits": len(r.edits), "buses": len(n.buses),
            "branches": len(n.lines) + len(n.transformers), "stamp": files["stamp"][:12],
            **({"attribution": note} if note else {}), **({"notice_kept": NOTICE_KEPT["pypsa"]} if text else {}),
            "next": [f"{brand.COMMAND} cases import {out}" + (f" {files['sidecar']}" if files["sidecar"] else "")]}


def _write_m(c, note: str | None = None, notice: str | None = None) -> str:
    """The case as a MATPOWER file; `note` (the data's attribution) and `notice` (the case's notice, cases/__init__.py)
    as `%` comment lines after the function line, which every MATPOWER reader skips, so the case reads back the same."""
    def mat(a, name):
        rows = "\n".join("\t" + "\t".join(repr(float(x)) for x in row) + ";" for row in a)
        return f"mpc.{name} = [\n{rows}\n];\n"

    s = f"function mpc = {c.id.replace('-', '_')}\n"
    if note:
        s += f"% {' '.join(note.split())}\n"
    if notice:
        s += "".join(f"% {line}\n" for line in textwrap.wrap(f"Notice: {' '.join(notice.split())}", 100,
                                                             break_long_words=False, break_on_hyphens=False))
    s += f"mpc.version = '2';\nmpc.baseMVA = {c.base_mva!r};\n"
    s += mat(c.bus[:, :13], "bus") + mat(c.gen[:, :21], "gen") + mat(c.branch[:, :13], "branch")
    if c.gencost is not None:
        s += mat(c.gencost, "gencost")
    return s


register(Op("cases.list", "Every case provider and whether it is available", NoIn, run_cases_list, group="cases",
            examples=["chatlmp cases list"], next=["chatlmp cases show <id>", "chatlmp dc --case <id>"]))
register(Op("cases.show", "A case's size, areas, zones and elements (search with --query)", CasesShowIn, run_cases_show,
            group="cases", examples=["chatlmp cases show texas2k",
                                     "chatlmp cases show texas2k --elements branch --query 345 --limit 5",
                                     "chatlmp cases show texas2k --elements area"],
            next=["chatlmp dc --case <id>", 'chatlmp ac --case <id> --edit "branch_status branch=<k> on=false"']))
register(Op("cases.import", "Import a model (RAW, CIM/CGMES, MATPOWER, AUX with companions, or PyPSA) as an uploaded case",
            ImportIn, run_cases_import, group="cases", mcp=False, side_effects=True,
            examples=["chatlmp cases import model.raw model.con model.mon --title 'My model'",
                      "chatlmp cases import network.nc  # a PyPSA netCDF (with network.gs.json.gz when it has one)",
                      "chatlmp cases import ac-dc-meshed/*.csv --title 'AC-DC meshed'  # a PyPSA CSV folder"],
            next=["chatlmp ac --case upload-<id>", "chatlmp cases show upload-<id>"]))
register(Op("cases.export", "Write a target (case + edits, baked in) as PSS/E RAW, MATPOWER or a PyPSA netCDF", ExportIn,
            run_cases_export, group="cases", mcp=False, side_effects=True,
            examples=["chatlmp cases export --case ieee118 --edit \"load_scale area=1 factor=1.1\" --to m --path /tmp/x.m",
                      "chatlmp cases export --case texas2k --edit \"branch_status branch=1834 on=false\" --to pypsa "
                      "--path /tmp/texas2k.nc"],
            next=["chatlmp cases import <path>  (open the written file as an uploaded case)"]))


class FetchIn(Input):
    # `id` is optional (none: every public case) though positional, which the CLI gives only to a required field
    model_config = {"json_schema_extra": lambda schema: schema.pop("required", None)}
    id: list[str] = Field(description="the public cases to download: texas2k, ieee118, ieee300 (none: all three)")
    from_zip: str | None = Field(None, description="a Texas2k (ACTIVSg2000) zip already downloaded, used instead of "
                                                   "the network")

    @model_validator(mode="before")
    @classmethod
    def _every_case(cls, data):
        from ...cases.fetch import CASES

        return {**data, "id": list(CASES)} if isinstance(data, dict) and not data.get("id") else data


class FetchOut(Output):
    fetched: list[dict] = Field(description="each case written: `case`, `dir` (its folder), `url`, `sha256`, `terms` "
                                            "and `files` (SOURCE.txt records the source, checksum and terms)")
    data_dir: str = Field(description="the data directory the cases went into (CHATLMP_DATA)")
    next: list[str]


def run_cases_fetch(inp: FetchIn, ctx) -> dict:
    from ...cases import fetch as F
    from ...config import DATA

    c = brand.COMMAND
    own = f"`{c} cases import <file>` imports a model of your own"
    unknown = [i for i in inp.id if i not in F.CASES]
    if unknown:
        raise AgentError("invalid_input", f"no public case {', '.join(map(repr, unknown))} to fetch",
                         f"the public cases: {', '.join(F.CASES)}; {own}")
    zipped = None
    if inp.from_zip is not None:
        if F.ZIP_CASE not in inp.id:
            raise AgentError("invalid_input", f"--from-zip is a {F.ZIP_CASE} archive, and {F.ZIP_CASE} is not asked for",
                             f"`{c} cases fetch {F.ZIP_CASE} --from-zip {shlex.quote(inp.from_zip)}`")
        zipped = Path(inp.from_zip).expanduser()
        if not zipped.is_file():
            raise AgentError("not_found", f"--from-zip {inp.from_zip}: no such file",
                             "check the path (a relative one starts in the working directory)")

    def offline(cid: str) -> str:
        """The way to get `cid` without this download: its own (the archive for the zip case, the file saved by hand
        for the others), then a model of one's own."""
        spec = F.CASES[cid]
        if cid == F.ZIP_CASE:
            way = (f"`{c} cases fetch {F.ZIP_CASE} --from-zip <zip>` with the ACTIVSg2000 archive downloaded elsewhere "
                   f"({F.ZIP_PAGE})")
        else:
            way = f"download {spec['url']} elsewhere and save it as {Path(DATA) / 'cases' / cid / spec['name']}"
        return f"offline, for {cid}: {way}; {own}"

    fetched: list[dict] = []
    failed: list[dict] = []
    for cid in dict.fromkeys(inp.id):  # every case asked for: one that fails stops none of the others
        try:
            fetched.append(F.fetch(cid, zipped if cid == F.ZIP_CASE else None))
        except F.FetchError as e:
            why = ("the source changed or the download was cut short: try again" if e.kind == "checksum" and
                   not (zipped and cid == F.ZIP_CASE) else
                   "that zip is not the published archive" if e.kind == "checksum" else
                   "check the network and try again")
            failed.append({"case": cid, "error": str(e), "fix": f"{why}; {offline(cid)}"})
    if failed:
        got = f" ({', '.join(x['case'] for x in fetched)} fetched)" if fetched else ""
        raise AgentError("unavailable", "could not fetch " + "; ".join(f"{x['case']}: {x['error']}" for x in failed)
                         + got, " | ".join(x["fix"] for x in failed),
                         {"fetched": fetched, "failed": failed})
    return {"fetched": fetched, "data_dir": str(DATA),
            "next": [f"{c} doctor  (which cases are available)", f"{c} dc --case {fetched[0]['case']}"]}


register(Op("cases.fetch", "Download the public test cases (Texas2k, IEEE 118, IEEE 300) into the data directory, "
            "checksum-checked, each with a SOURCE.txt of its URL, checksum and terms (it reaches the internet; "
            "--from-zip takes a Texas2k archive downloaded elsewhere)", FetchIn, run_cases_fetch, None,
            FetchOut, group="cases", mcp=False, side_effects=True,
            examples=["chatlmp cases fetch", "chatlmp cases fetch texas2k ieee118",
                      "chatlmp cases fetch texas2k --from-zip ACTIVSg2000.zip"],
            next=["chatlmp doctor", "chatlmp dc --case ieee118"]))


# ---- snapshots -------------------------------------------------------------------------------------------
class SnapshotCreateIn(Input, TargetIn):  # Input: an unknown argument (a misspelt `edits`) is refused
    label: str | None = None


def run_snapshot_create(inp: SnapshotCreateIn, ctx) -> dict:
    from ..target import session_for

    r = resolve(inp)
    session_for(r)  # the edits must apply cleanly before they are saved
    doc = make_snapshot(r, inp.label)
    return {"snapshot": doc["id"], "case": doc["case"], "edits": doc["edits"], "label": doc["label"],
            **kept_label(doc), "ui": f"{UI_URL}/?snapshot={doc['id']}",
            "next": [f"{brand.COMMAND} opf --snapshot {doc['id']}", f"{brand.COMMAND} ui {doc['id']}"]}


def kept_label(doc) -> dict:
    """`existing` and a note when `store.save_snapshot` found the snapshot already stored: the same case and edits are
    one snapshot, so its first label stays and a new one is not applied. Empty for a snapshot this call stored."""
    if not getattr(doc, "existing", False):
        return {}
    return {"existing": True, "note": f"snapshot {doc['id']} already holds this case and these edits; its label "
                                      f"{doc['label']!r} was kept"}


class SnapshotIdIn(Input):
    id: str


def run_snapshot_show(inp: SnapshotIdIn, ctx) -> dict:
    doc = store.load_snapshot(inp.id)
    return {**doc, "ui": f"{UI_URL}/?snapshot={doc['id']}"}


def run_snapshot_list(inp, ctx) -> dict:
    """Every snapshot; `stale` says why one no longer opens (`target.snapshot_staleness`: "fingerprint scheme
    changed" for one stored before the PyPSA rebuild, "case rebuilt", "case unavailable"), null when it opens."""
    current: dict = {}
    return {"snapshots": [{k: d.get(k) for k in ("id", "case", "label", "created")}
                          | {"edits": len(d.get("edits", [])), "stale": snapshot_staleness(d, current)}
                          for d in store.list_snapshots()]}


class PullIn(Input):
    session: str | None = Field(None, description="a UI session id (default: the most recently used)")
    api: str = Field(API_URL, description="the running Chat LMP API (127.0.0.1 only)")


def _local(url: str) -> str:
    from urllib.parse import urlsplit

    example = f"e.g. --api {API_URL} (where the API listens; that is the default)"
    u = urlsplit(url)
    try:
        port = u.port
    except ValueError:  # a port that is not a number, or out of range
        raise AgentError("invalid_input", f"--api {url}: not a valid port", example) from None
    if u.scheme not in ("http", "https") or not u.hostname:
        raise AgentError("invalid_input", f"--api {url}: not an http URL", example)
    if u.hostname not in ("127.0.0.1", "localhost") or u.username or u.password:
        raise AgentError("refused", f"{url} is not on this machine", "the agent interface only talks to 127.0.0.1")
    if u.scheme != "http":
        raise AgentError("invalid_input", f"--api {url}: the {brand.DISPLAY_NAME} API speaks plain http on this "
                                          "machine, not https", example)
    return f"http://{u.hostname}:{port or 80}"


def _not_ours(api: str, what: str) -> AgentError:
    """Something answers at `api`, but not as this tool's API does."""
    return AgentError("unavailable", f"the server at {api} is not the {brand.DISPLAY_NAME} API ({what})",
                      f"point --api at the {brand.DISPLAY_NAME} API (default {API_URL}; `scripts/dev` in a checkout "
                      "prints where it listens)")


def run_snapshot_pull(inp: PullIn, ctx) -> dict:
    api = _local(inp.api)
    try:
        if inp.session is None:
            with urllib.request.urlopen(f"{api}/api/sessions", timeout=5) as r:
                try:
                    sessions = json.load(r)["sessions"]
                except (ValueError, KeyError, TypeError):
                    sessions = None
                if not isinstance(sessions, list):
                    raise _not_ours(api, "GET /api/sessions gave no session list")
            if not sessions:
                raise AgentError("not_found", "the running UI has no session open", "open a case in the UI first")
            sid = sessions[0]["id"]
        else:
            sid = inp.session
        req = urllib.request.Request(f"{api}/api/sessions/{sid}/snapshot", data=b"{}", method="POST",
                                     headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=30) as r:
            doc = json.load(r)
    except AgentError:
        raise
    except urllib.error.HTTPError as e:  # the API answered: pass its own refusal through
        try:
            body = json.loads(e.read() or b"{}")
        except (ValueError, AttributeError, OSError):
            body = None
        detail = body.get("detail") if isinstance(body, dict) else None
        if e.code in (404, 405) and (not isinstance(detail, str) or detail in ("Not Found", "Method Not Allowed")):
            # this API's own 404 names the session it lacks; a missing route (or a page that is not JSON) is another
            # server on the port
            raise _not_ours(api, f"HTTP {e.code} for {e.url or 'its session routes'}") from None
        detail = detail or e.reason
        code = {400: "invalid_input", 404: "not_found", 409: "invalid_input", 422: "invalid_input"}.get(e.code,
                                                                                                        "unavailable")
        if e.code == 403:
            code = "refused"
        raise AgentError(code, f"the {brand.DISPLAY_NAME} API at {api} refused the hand-off (HTTP {e.code}): {detail}",
                         f"pick a session that has a network with `--session <id>` (`GET {api}/api/sessions` lists "
                         "them, newest first)" if e.code in (400, 404, 409) else
                         f"see the API's log; `{brand.COMMAND} doctor` checks the setup") from None
    except Exception as e:
        raise AgentError("unavailable", f"could not reach the {brand.DISPLAY_NAME} API at {api}: {e}",
                         "start the UI and its API (`scripts/dev` in a checkout), open a case in it, then pull again; "
                         "or pass --api with the address it listens on") from None
    return {**doc, "next": [f"{brand.COMMAND} opf --snapshot {doc['snapshot']}"]}


class UiIn(Input):
    id: str = Field(description="a snapshot id")


def run_ui(inp: UiIn, ctx) -> dict:
    doc = store.load_snapshot(inp.id)
    up = False
    try:
        with urllib.request.urlopen(f"{API_URL}/api/health", timeout=1):
            up = True
    except Exception:
        pass
    return {"url": f"{UI_URL}/?snapshot={doc['id']}", "snapshot": doc["id"], "case": doc["case"], "ui_running": up,
            "next": [] if up else ["start the UI with `scripts/dev`, then open the url"]}


register(Op("snapshot.create", "Save a case + edits as a snapshot addressed by its hash", SnapshotCreateIn,
            run_snapshot_create, group="snapshots", side_effects=True,
            examples=['chatlmp snapshot create --case texas2k --edit "load_scale area=5 factor=1.1" --label "west +10%"'],
            next=["chatlmp opf --snapshot <id>", "chatlmp ui <id>"]))
register(Op("snapshot.show", "One snapshot: its case, edits and UI link", SnapshotIdIn, run_snapshot_show, group="snapshots",
            examples=["chatlmp snapshot show 7c1e9a2f04b1"],
            next=["chatlmp opf --snapshot <id>", "chatlmp ui <id>"]))
register(Op("snapshot.list", "Every saved snapshot, newest first", NoIn, run_snapshot_list, group="snapshots",
            examples=["chatlmp snapshot list"],
            next=["chatlmp snapshot show <id>", "chatlmp dc --snapshot <id>"]))
register(Op("snapshot.pull", "Save the running UI's session as a snapshot (hand a UI session to an agent)", PullIn,
            run_snapshot_pull, group="snapshots", mcp=False, side_effects=True, examples=["chatlmp snapshot pull"],
            next=["chatlmp opf --snapshot <id>"]))
register(Op("ui", "The UI link for a snapshot (open an agent's run in the UI)", UiIn, run_ui, group="snapshots",
            examples=["chatlmp ui 7c1e9a2f04b1"], next=["open the url in a browser (scripts/dev starts the UI)"]))
