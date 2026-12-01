"""Run the approximation lab and write its results, each owner's rows to its own file: the core's to the solver's
packaged `chatlmp/bundled/approximations.json` (`docs/approximations.json` links to it) and docs/approximations.md, a
plug-in's to its `Plugin.lab_results` (and the Markdown page beside it)."""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import platform
import sys
import time
from pathlib import Path

from .. import bundled
from ..config import REPO
from ..engine import parallel as par
from .. import plugins
from ..plugins import LabRow
from . import RULE_ERROR, RULE_SPEEDUP, engine_source, scopf as SC, experiments as X, network as NW, tiers as T
from . import controls as VC, engine as EN, timeseries as TS, transfer as TR
from .experiments import verdict
from .report import markdown

RESULTS = Path(bundled.__file__).with_name("approximations.json")  # what config.approx_results reads

QUIET_SHARE = 0.25  # a machine is quiet when its 1-minute load is under this share of its CPUs as the lab starts


def now() -> str:
    """This moment as the results file writes it: UTC, with its offset ("2026-12-01T01:28:24+00:00"), so a stamp says
    the same instant wherever it is read and carries no trace of the machine's time zone."""
    return dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")


def quiet_load() -> float:
    return QUIET_SHARE * (os.cpu_count() or 1)


def loaded_run(load: float) -> bool:
    """Whether other work loads the machine as the lab starts: its timings then measure the machine, not the code."""
    return load >= quiet_load()


def hold_speed(r: dict, p: dict | None, when: str | None, load: list[float]) -> None:
    """A row measured under load: its speedup is marked provisional, and a verdict that rests on speed is held at the
    row's speed before the loaded runs (`speed_basis`, carried until a quiet run replaces it). The error, and
    so every exactness verdict, is this run's: it does not depend on load. The engine rows' gate is accuracy only.
    The basis is the last speed measured by a run not marked loaded (runs before 2026-11-11 recorded no load)."""
    if not r.get("speedup"):
        return
    r["provisional"] = {"load_avg": load, "cpus": os.cpu_count()}
    basis = (p or {}).get("speed_basis")
    if basis is None and p and p.get("speedup") and not p.get("provisional"):
        basis = {"speedup": p["speedup"], "adopted": p["adopted"], "verdict": p["verdict"], "measured": when,
                 "details": {k: v for k, v in (p.get("details") or {}).items() if isinstance(v, (int, float, str))}}
    if basis is None:
        return
    r["speed_basis"] = basis
    if r["id"] in EN.OPS or r.get("error") is None:
        return
    free, _ = verdict(r["kind"], r["error"], r["speedup"])
    if free != r["adopted"]:  # the row set its own verdict (not the speed rule): leave it
        return
    held, why = verdict(r["kind"], r["error"], basis["speedup"])
    r["adopted"] = held
    r["verdict"] = (f"{why}, at the {basis['speedup']:.2f}× of {basis['measured']} (this run's {r['speedup']:.2f}× "
                    f"was measured under load {load[0]:g} on {os.cpu_count()} CPUs: provisional)")


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(prog="python -m chatlmp.lab")
    ap.add_argument("--quick", action="store_true", help="fewer repeats and samples")
    ap.add_argument("--only", help="re-run only these rows (comma-separated ids, e.g. engine_dc,engine_ac,engine_opf) "
                                   "and keep every other row of each results file as it is")
    args = ap.parse_args(argv)
    if not (REPO / "docs").is_dir():  # the results are the solver's packaged file and the checkout's docs page
        print("python -m chatlmp.lab writes chatlmp/bundled/approximations.json and docs/approximations.md of a "
              "checkout: run it from one", file=sys.stderr)
        return 2
    only = set(args.only.split(",")) if args.only else None
    q = args.quick
    rep = 3 if q else 7
    # the shortcuts are the kernels' (sessions solve on the kernel here); the engine rows ask for each engine
    os.environ["CHATLMP_ENGINE"] = "kernel"
    t0 = time.perf_counter()
    load0 = os.getloadavg()[0]
    source, started = engine_source(), now()
    res: list[tuple[plugins.Plugin | None, dict]] = []  # (owner: None for the core's rows, row)

    def run(owner, name, fn, *a):
        if only is not None and name not in only:
            return
        t = time.perf_counter()
        out = fn(*a)
        outs = out if isinstance(out, tuple) else (out,)
        pkg = fn.__module__.split(".")[0]  # a plug-in's row measures its own package too
        for o in outs:
            o["engine_package"], o["engine_source"], o["ran"] = pkg, engine_source(pkg), started
            res.append((owner, o))
            sp = f"{o['speedup']:.1f}x" if o.get("speedup") else "—"
            err = "—" if o.get("error") is None else f"{o['error']:.2e}"
            print(f"  {o['id']:<22} {o['case']:<8} err={err:<10} speedup={sp:<8} adopted={o['adopted']}  ({time.perf_counter() - t:.1f}s)")

    print("approximation lab" + (" (quick)" if q else ""))
    owners = [p for p, _ in plugins.hooks("lab_rows")]
    rows = [(None, r) for r in core_rows(q, rep)] + [(p, r) for p, fn in plugins.hooks("lab_rows") for r in fn(q)]
    for owner, r in sorted(rows, key=lambda x: x[1].order):  # stable: rows of one order keep their place
        run(owner, r.id, r.fn, *r.args)
    load1 = os.getloadavg()[0]
    par.shutdown()
    targets = [(None, RESULTS, REPO / "docs" / "approximations.md")]
    for p in owners:
        if p.lab_results is not None:
            targets.append((p, Path(p.lab_results), Path(p.lab_results).with_suffix(".md")))
        elif any(o is p for o, _ in res):
            print(f"plug-in {p.name!r} names no lab_results file: its rows were measured and written nowhere",
                  file=sys.stderr)
    for owner, path, page in targets:
        mine = [r for o, r in res if o is owner]
        if only is not None and not mine:
            continue  # none of this owner's rows re-ran: its file stays as it is
        out = write(mine, path, page, only=only, q=q, source=source, t0=t0, load=(load0, load1))
        print(f"wrote {_shown(path)} and {_shown(page)}: {len(out['experiments'])} rows, in {out['runtime_s']} s")
    return 0


def _shown(path: Path) -> str:
    try:
        return str(path.relative_to(REPO))
    except ValueError:
        return str(path)


def write(res: list[dict], path: Path, page: Path, *, only: set | None, q: bool, source: str, t0: float,
          load: tuple[float, float]) -> dict:
    """One owner's results file and page: its rows of this run, its other rows kept from its own file on a partial
    run, the speed hold against its own earlier rows, and the engine rows' verdicts over its own cases."""
    load0, load1 = load
    try:
        old = json.loads(path.read_text())
    except (OSError, ValueError):
        old = {}
    loaded = loaded_run(load0)
    if loaded:  # timings taken while other work loads the machine are not results (hold_speed)
        prior = {(r["id"], r["case"]): r for r in old.get("experiments", [])}
        full = (old.get("previous") or {}).get("generated") or old.get("generated")
        for r in res:
            p = prior.get((r["id"], r["case"]))
            # a row without its own date was measured by the last full run or a partial re-run since (unrecorded)
            when = p and (p.get("ran") or (old.get("generated") if r["id"] in (old.get("only") or [])
                                           else f"the run of {full} or a partial re-run after it"))
            hold_speed(r, p, when, [round(load0, 1), round(load1, 1)])
    if only is not None:  # the rows not re-run, as the last full run measured them
        ran = {r["id"] for r in res}
        res = [r for r in old.get("experiments", []) if r["id"] not in ran] + res
    EN.decide(res)  # the accuracy gate on each operation's kernel, from its rows on every case
    for r in res:  # every reader of a verdict (the page, the Lab panel, the API) sees a loaded speed as provisional
        if r.get("provisional") and "provisional" not in r["verdict"]:
            r["verdict"] += (f" (its speed was measured under load {r['provisional']['load_avg'][0]:g} on "
                             f"{r['provisional']['cpus']} CPUs: provisional)")
    for r in res:
        if r["id"] in EN.OPS:
            print(f"  {r['id']:<22} {r['case']:<8} default: {'kernel' if r['adopted'] else 'pypsa'}")

    # One row per shortcut for the UI: the Texas2k measurement where there is one.
    shortcuts: dict[str, dict] = {}
    for r in res:
        cur = shortcuts.get(r["id"])
        if cur is None or (r["case"] == "texas2k" and cur["case"] != "texas2k"):
            shortcuts[r["id"]] = {k: r[k] for k in ("adopted", "error", "error_metric", "speedup", "summary", "kind", "case", "verdict")}
            if r.get("provisional"):  # the panel shows the speed the verdict rests on, never a loaded one
                b = r.get("speed_basis") or {}
                shortcuts[r["id"]]["speedup"] = b.get("speedup")
                shortcuts[r["id"]]["provisional"] = True
                shortcuts[r["id"]]["summary"] = (
                    f"Measured under load {r['provisional']['load_avg'][0]:g} on {r['provisional']['cpus']} CPUs: the "
                    "speeds and times here are provisional"
                    + (f"; the verdict rests on the {b['speedup']:.2f}× of {b['measured']}" if b else "")
                    + ". " + r["summary"])
    out = {
        "generated": now(),
        "engine_source": source,  # lab.engine_source() of this run; each row has its own (a partial run keeps others')
        "only": sorted(only) if only else None,
        # a partial run's other rows: the full run that measured them
        "previous": (old.get("previous") or {k: old.get(k) for k in ("generated", "workers", "runtime_s")})
        if only else None,
        "machine": f"{platform.machine()} · {platform.system()} {platform.release()} · Python {platform.python_version()}",
        "workers": par.workers(),
        "quick": q,
        "rule": {"max_error": RULE_ERROR, "min_speedup": RULE_SPEEDUP},
        "runtime_s": round(time.perf_counter() - t0, 1),
        "load_avg": [round(load0, 1), round(load1, 1)],  # the machine's 1-minute load at start and end
        # measured under load (loaded_run): every speedup of this run is provisional, and speed verdicts are held
        "loaded": {"load_avg": round(load0, 1), "cpus": os.cpu_count(), "quiet_below": quiet_load()} if loaded else None,
        "shortcuts": shortcuts,
        "experiments": res,
    }
    path.write_text(json.dumps(out, indent=1, default=float))
    page.write_text(markdown(out))
    return out


def core_rows(q: bool, rep: int) -> list[LabRow]:
    """The core's rows on the public cases, in report order (`order` = 10 x position, so a plug-in's rows
    (`Plugin.lab_rows`) can sit between them)."""
    rows: list[tuple] = []
    for case in ("texas2k", "ieee300", "ieee118"):
        rows.append(("dc_vs_ac", X.dc_vs_ac, case, rep))
    rows += [("dc_lodf_n1", X.dc_lodf_n1, "texas2k", 150 if q else 400),
             ("dc_lodf_n1", X.dc_lodf_n1, "ieee300", 150),
             ("n1_shortlist", X.n1_shortlist, "texas2k"),
             ("sherman_morrison", X.sherman_morrison, "texas2k", 40 if q else 120),
             ("woodbury_n2", X.woodbury_n2, "texas2k", 30 if q else 100),
             ("otdf_woodbury", NW.otdf_woodbury, "texas2k", 30 if q else 100),
             ("dc_factor_reuse", X.dc_factor_reuse, "texas2k", rep),
             ("ac_warm_start", X.ac_warm_start, "texas2k"),
             ("fdlf", X.fdlf, "texas2k", rep),
             ("fdlf", X.fdlf, "ieee300", rep),
             ("ac_controls", VC.ac_controls, rep),
             ("ptdf_threshold", X.ptdf_threshold, "texas2k", rep),
             ("ptdf_lowrank", X.ptdf_lowrank, "texas2k", rep),
             ("incremental_dispatch", X.incremental_dispatch, "texas2k", rep),
             ("opf_direct_highs", X.opf_direct_highs, "texas2k", rep),
             ("scopf_cg", SC.scopf_cg, rep),
             ("scopf_cg_penalty", SC.scopf_cg_penalty, 1 if q else 3),
             ("fcitc_brute", TR.fcitc_brute, "texas2k", 1 if q else 3),
             ("regression_sf", X.regression_sf, "texas2k", 120 if q else 360),
             ("sf_tiers", T.sf_tiers, "texas2k", 120 if q else 240)]
    for case in ("texas2k", "ieee118", "ieee300"):
        for name, fn in (("engine_dc", EN.engine_dc), ("engine_ac", EN.engine_ac), ("engine_opf", EN.engine_opf)):
            rows.append((name, fn, case, 3))
    rows.append(("engine_scopf", EN.engine_scopf, "texas2k"))  # the cases with ratings to secure (docs/scopf.md "Speed")
    rows += [("opf_lp_reuse", EN.opf_lp_reuse, "texas2k"), ("pypsa_opf_reuse", EN.pypsa_opf_reuse, "texas2k"),
             ("pypsa_warm_start", EN.pypsa_warm_start, "texas2k")]
    out = [LabRow(r[0], r[1], tuple(r[2:]), order=10.0 * (k + 1)) for k, r in enumerate(rows)]
    # the time series' warm starts on the bundled synthetic day (after scopf_cg_penalty, where it has always stood)
    from ..timeseries.provider import SAMPLE

    out.append(LabRow("timeseries_warm", TS.timeseries_day, ("texas2k", SAMPLE), order=202))
    return out


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
