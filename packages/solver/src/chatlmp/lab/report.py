"""Render lab results as docs/approximations.md."""
from __future__ import annotations


def _ms(v):
    if v is None:
        return "—"
    if v < 1:
        return f"{v * 1000:.0f} µs"
    if v < 1000:
        return f"{v:.1f} ms"
    return f"{v / 1000:.1f} s"


def _err(e, metric):
    if e is None:
        return "—"
    if metric and "pu" in metric:
        return f"{e:.1e} pu"
    if metric and ("SF error" in metric or "LODF error" in metric):
        return f"{e:.4f}"
    if e == 0:
        return "0"
    if e < 1e-6:
        return f"{e:.1e}"
    return f"{e * 100:.3g}%"


def _partial(out: dict) -> str:
    if not out.get("only"):
        return ""
    prev = out.get("previous") or {}
    full = (f" of {prev['generated']} ({prev['workers']} worker processes, {prev['runtime_s']} s)"
            if prev.get("generated") else "")
    return f"; re-ran only {', '.join(out['only'])}, the other rows are the last full run{full}"


def _speed(r: dict, digits: int = 1) -> str:
    """A row's speedup, marked when it was measured under load (lab.__main__.hold_speed), with the speed its verdict
    rests on."""
    if not r.get("speedup"):
        return "—"
    s = f"{r['speedup']:.{digits}f}×"
    p = r.get("provisional")
    if not p:
        return s
    basis = (r.get("speed_basis") or {}).get("speedup")
    held = f"; verdict on {basis:.{digits}f}×" if basis else ""
    return f"{s} *(provisional: load {p['load_avg'][0]:g} on {p['cpus']} CPUs{held})*"


def _loaded(out: dict) -> str:
    rows = [r for r in out["experiments"] if r.get("provisional")]
    if not rows:
        return ""
    loads = sorted({r["provisional"]["load_avg"][0] for r in rows})
    return ("\n\n> **Speed figures marked provisional were measured under load** (1-minute load "
            f"{', '.join(f'{x:g}' for x in loads)} as the lab started, on {rows[0]['provisional']['cpus']} CPUs; quiet "
            "is under a quarter of the CPUs). They measure the machine, not the code: no default moved on them. Each "
            "verdict that rests on speed is held at the row's last speed measured before a loaded run (the figure after "
            "\"verdict on\"; that run's load went unrecorded before 2026-11-11); errors and exactness are this run's. "
            "Re-run the lab on a quiet machine to replace them.")


ENGINE_ROWS = ("engine_dc", "engine_ac", "engine_opf", "engine_scopf")


def _engine_defaults(rows: list[dict]) -> list[str]:
    """The per-operation engine table: the kernel solves each operation by default, and its rows here are the accuracy
    gate on that (lab/engine.py)."""
    eng = [r for r in rows if r["id"] in ENGINE_ROWS]
    if not eng:
        return []
    L = ["## Engine defaults", "",
         "The kernel solves `dc`, `ac`, `opf` and `scopf` by default (the decision of 2026-10-20, \"Our "
         "engine solves\"; docs/pypsa.md \"The end state\"), and PyPSA's solvers are one setting (`engine`) away. "
         "These rows are the accuracy gate on that: the kernel must be exact against PyPSA within the exactness "
         "suite's tolerances, on the base case and three outages that island nothing, on every case; an operation "
         "that fails falls back to PyPSA until the kernel is fixed. Speed is reported but no longer sets a default "
         "(the 10× rule did until 2026-10-20). **The click** is the map click the requirement priced (\"a map "
         "click at about 2 s on PyPSA against 0.03 s on the native kernel\"): an outage, then the re-solve, a new "
         "topology for both engines (median of three outages), both in this process (PyPSA's OPF is not isolated for "
         "the comparison; decided 2026-10-20). A fresh session's first solve (what an agent command pays) and each "
         "engine's steady state (a cached solve; for the OPF a re-solve after a load change, where each engine "
         "re-solves the LP it kept) are shown beside it. For the OPF, exact means the LMPs, the dispatch and the "
         "objective within the exactness suite's tolerances (1e-6 $/MWh, 1e-3 MW, 1e-6 relative) and the same "
         "binding and violated branches; for the SCOPF, λ, the LMPs and the objective to 1e-6 relative "
         "(penalty-priced rows put LMPs near $1M/MWh) with both runs certified, and its steady state is one re-run "
         "after a load change (each engine builds its SCOPF LP per run).", "",
         "| Operation | Case | Click: kernel | Click: PyPSA | Speedup | Exact | First: kernel | First: PyPSA | "
         "Steady: kernel | Steady: PyPSA | Default |",
         "|---|---|---:|---:|---:|---|---:|---:|---:|---:|---|"]
    for r in eng:
        d = r.get("details") or {}
        first, steady = d.get("first_ms") or {}, d.get("steady_ms") or {}
        sp = _speed(r, 0)
        L.append(f"| `{r['id'].removeprefix('engine_')}` | {r['case']} | {_ms(r['approx_ms'])} | "
                 f"{_ms(r['exact_ms'])} | {sp} | {'yes' if d.get('exact_ok') else '**no**'} ({_err(r['error'], r['error_metric'])}) | "
                 f"{_ms(first.get('kernel'))} | {_ms(first.get('pypsa'))} | {_ms(steady.get('kernel'))} | "
                 f"{_ms(steady.get('pypsa'))} | {'**kernel**' if r['adopted'] else 'pypsa'} |")
    L.append("")
    for rid in ENGINE_ROWS:
        r = next((x for x in eng if x["id"] == rid), None)
        if r is not None:
            mark = " (its speeds are provisional: measured under load)" if r.get("provisional") else ""
            L.append(f"- `{rid.removeprefix('engine_')}`: {r['verdict'].split('; ', 1)[-1]}{mark}.")
    if not all(r["adopted"] for r in eng):
        L.append("")
        L.append("**The accuracy gate fails** for an operation marked `pypsa`: PyPSA, the referee, solves it by "
                 "default until the kernel is exact again (`tests/test_pypsa_exact.py` and `tests/test_scopf_pypsa.py` "
                 "name the disagreement).")
    L.append("")
    return L


def markdown(out: dict) -> str:
    rows = out["experiments"]
    L = []
    L.append("# Approximation lab")
    L.append("")
    L.append("> Generated by `uv run python -m chatlmp.lab` on "
             f"{out['generated']} ({out['machine']}, {out['workers']} worker processes"
             f"{', quick mode' if out['quick'] else ''}; run time {out['runtime_s']} s"
             f"{'; load average ' + ' → '.join(map(str, out['load_avg'])) if out.get('load_avg') else ''}"
             f"{_partial(out)}). "
             "Re-run it after engine changes; the session defaults read `docs/approximations.json`." + _loaded(out))
    L.append("")
    L.append("The rule: adopt a shortcut as the default only when it stays within **about 0.1%** of the "
             "exact method on the metric that matters, with a **10× or better** speedup, and keep the exact "
             "method one toggle away. The lab applies it to two kinds of shortcut:")
    L.append("")
    L.append("- **Exact reformulations** give the same answer to solver tolerance (factor reuse, warm starts, LODF "
             "screening in the DC model, direct HiGHS assembly, parallel sweeps). They are adopted whenever they are faster.")
    L.append("- **Approximations** change the answer (DC for AC, sparse or compressed PTDFs, DC shortlists for AC "
             "contingencies, regressed shift factors). They must pass 0.1% / 10×.")
    L.append("")
    L.append("Errors are measured where they matter: branch flows as a share of the branch rating, LMPs as a share "
             "of system λ, contingency rankings as the share of truly violating outages a shortlist misses, and "
             "shift factors in absolute terms.")
    L.append("")
    L.append("## Verdicts")
    L.append("")
    L.append("| Shortcut | Kind | Case | Error | Metric | Exact | Shortcut | Speedup | Default |")
    L.append("|---|---|---|---:|---|---:|---:|---:|---|")
    def esc(x: str) -> str:
        return str(x).replace("|", "\\|")

    for r in rows:
        sp = _speed(r)
        dflt = "**on**" if r["adopted"] else "off"
        L.append(f"| {esc(r['title'])} | {r['kind']} | {r['case']} | {_err(r['error'], r['error_metric'])} | {esc(r['error_metric'])} | "
                 f"{_ms(r['exact_ms'])} | {_ms(r['approx_ms'])} | {sp} | {dflt} |")
    L.append("")
    L += _engine_defaults(rows)
    L.append("## Findings")
    L.append("")
    seen = set()
    for r in rows:
        key = (r["id"], r["case"])
        if key in seen:
            continue
        seen.add(key)
        L.append(f"### {r['title']} · {r['case']}")
        L.append("")
        if r.get("provisional"):
            L.append(f"*Measured under load (load {r['provisional']['load_avg'][0]:g} on {r['provisional']['cpus']} "
                     "CPUs): every speed and time below is provisional.*")
            L.append("")
        L.append(r["summary"])
        L.append("")
        L.append(f"*Verdict:* {r['verdict']}.")
        d = r.get("details") or {}
        if r["id"] == "n1_ac_shortlist" and "recall" in d:
            L.append("")
            L.append("| DC shortlist size | Share of AC-violating outages caught |")
            L.append("|---:|---:|")
            for k, v in d["recall"].items():
                L.append(f"| top {k} | {v * 100:.1f}% |")
            L.append("")
            L.append(f"Full AC N-1: {d['outages']:,} outages, {d['violators']} with violations, "
                     f"{_ms(d['full_ac_wall_ms'])} wall time; DC screen alone {_ms(d['dc_screen_ms'])}; "
                     f"one AC outage solve ≈ {_ms(d['per_outage_ac_ms'])}.")
        if r["id"] == "ptdf_lowrank" and "ranks" in d:
            L.append("")
            L.append("| Rank | Max flow error (% of rating) | Relative flow error (2-norm) | Speedup vs dense |")
            L.append("|---:|---:|---:|---:|")
            for x in d["ranks"]:
                L.append(f"| {x['rank']} | {x['err_pct']:.0f}% | {x.get('rel2_pct', float('nan')):.1f}% | {x['speedup']:.1f}× |")
        if r["id"] == "regression_sf" and "per_constraint" in d:
            L.append("")
            L.append("| Constraint (most often binding) | Runs binding | 95th pct. abs. SF error |")
            L.append("|---|---:|---:|")
            for x in d["per_constraint"]:
                L.append(f"| {esc(x['constraint'])} | {x['runs']} | {x['p95_abs_err']:.4f} |")
        if r["id"] == "sf_tiers" and "tiers" in d:
            L.append("")
            L.append("| Quantity | Pairs or rows | Tier | Count | Median abs. error | 90th pct. | 95th pct. |")
            L.append("|---|---|---|---:|---:|---:|---:|")
            for x in d["tiers"]:
                q = "— | — | —" if x["median"] is None else f"{x['median']:.4f} | {x['p90']:.4f} | {x['p95']:.4f}"
                L.append(f"| {x['metric']} | {x['group']} | {x['tier']} | {x['count']:,} | {q} |")
            L.append("")
            L.append("No case in this repository is learned from market outputs, so none carries these tier labels: "
                     "the row measures what each label would stand for in a network estimated that way, on this "
                     "case's own physics.")
        if r["id"] == "dc_vs_ac":
            L.append("")
            L.append(f"Median branch error {d.get('median_err_pct', 0):.2f}% of rating, 95th percentile "
                     f"{d.get('p95_err_pct', 0):.2f}%; on branches loaded above 50% the median relative error is "
                     f"{d.get('median_rel_err_heavy_pct', 0):.1f}%. AC losses: {d.get('ac_losses_mw', 0):.0f} MW.")
        L.append("")
    L.append("## What runs by default")
    L.append("")
    on = sorted({r["title"] for r in rows if r["adopted"]})
    off = sorted({r["title"] for r in rows if not r["adopted"]})
    L.append("On (each is exact to tolerance, or passes the rule):")
    L.append("")
    for t in on:
        L.append(f"- {t}")
    L.append("")
    L.append("Off by default, one toggle away in the Lab panel or `PUT /api/sessions/{id}/approximations`:")
    L.append("")
    for t in off:
        L.append(f"- {t}")
    L.append("")
    L.append("## Method notes")
    L.append("")
    L.append("- Timings are medians of repeated runs in one process, after one warm-up call; wall times for "
             "parallel sweeps include process-pool dispatch.")
    # no lab row measures the agreement with PowerWorld (tests/test_powerflow.py does): the page names the test's bounds
    # and where the measured figures are, never a figure of its own that could drift from them
    L.append("- AC references use Newton-Raphson at 1e-8 p.u. mismatch with generator reactive limits enforced; on "
             "the Texas2k base case they reproduce PowerWorld's stored solution within the bounds "
             "`tests/test_powerflow.py` holds (5e-4 p.u., 0.05°, 0.5 MW; the README's accuracy table gives the "
             "measured figures).")
    L.append("- Contingency reference: every in-service branch outaged and solved with full AC, warm-started from the "
             "base case. An outage counts as violating if any branch exceeds its rating, any bus leaves its voltage "
             "band, or Newton-Raphson does not converge.")
    L.append("- The regression experiment simulates SCED-style runs (area loads ±15%, wind 25–95% of nameplate), "
             "rounds LMPs to cents as published, and regresses λ − LMP on signed shadow prices without an intercept "
             "(the published form, LMP = λ − Σ SF·SP).")
    L.append("- The tier experiment adds post-contingency rows (monitored element l, outage k) to the same LP, with "
             "SF_post(·, l | k) = PTDF_l + LODF(l, k)·PTDF_k, regresses on every published shadow price, perturbs "
             "reactances by exp(N(0, 0.35²)) for the prior, and MAP-calibrates log-reactances to the observed rows "
             "(LODF(l, k) = SF_post(c, l | k) − SF_post(d, l | k)). LODF errors count pairs with |LODF| > 0.05.")
    L.append("")
    return "\n".join(L)
