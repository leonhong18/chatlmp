# Lab (L)

*Part of the [Chat LMP documentation](../../index.md).*

> **Engine:** Chat LMP's own kernels solve this by default, on the case's PyPSA Network; `--engine pypsa` (or the Lab panel's engine rows) runs PyPSA's solvers instead, for comparison ([pypsa.md](../../pypsa.md#the-end-state)).

**What it answers:** which shortcuts is the engine taking right now, what does each cost in accuracy and save in
time, and how do you switch back to the exact method? The Lab panel lists every shortcut the approximation lab has
measured, on any case.

![The Lab panel on Texas2k: a summary line, then one card per shortcut with its kind, error, speedup, default, verdict and the exact method it replaces (Thermal dark)](../../screenshots/thermal-dark-lab.webp)<br><sub>[© OpenStreetMap contributors, ODbL](https://www.openstreetmap.org/copyright)</sub>

## The rule: 0.1% and 10×

A shortcut is on by default only when it stays within **about 0.1%** of the exact method on the metric that matters,
with a **10× or better** speedup. Each card carries a kind badge:

| Badge | Kind | How it is judged |
|---|---|---|
| **exact** | same answer to solver tolerance, only faster | on when it is faster |
| **approx.** | changes the answer (for example DC flows in place of AC) | must pass 0.1% / 10× |
| **model** | a modelling choice or result (voltage controls in AC, market-regressed shift factors, confidence tiers) | reported, not held to the rule |

Two verdicts from the committed run: DC power flow instead of AC on Texas2k is 104× faster but puts the worst branch
36.7% of its rating off, so it stays a separate mode; checking only the DC top 25 outages in AC misses 83.2% of the
outages that violate, which is why [Contingency](contingency.md) runs full AC N-1 by default.

## Reading a card and toggling

The top line counts the shortcuts active, how many are exact, and how many were measured and kept off. Each card
gives the **error** on the metric printed under it, the **speedup**, the **default**, the lab's **verdict** and the
**Exact:** method it replaces. A shortcut the session can turn off has a switch; the others say **built in** or
**research**. A switch changes only the open session; reopening the case returns to the lab's defaults.

`uv run python -m chatlmp.lab` re-measures everything and rewrites `docs/approximations.json` and `.md`. It is a
maintainer step after engine changes, not part of a study: a long run, best on a quiet machine, since its speedups are
measured.

## From an agent

There is no lab command. Agent runs use the lab's defaults, and the defaults are part of every run hash. Two
shortcuts are options on commands instead: `n1 --ac-top-k 25` runs the labelled fast screen, and `ac --method fdxb`
the fast-decoupled solver:

```
$ uv run chatlmp ac --case texas2k --method fdxb --limit 1 --format table
converged       True
summary.load_mw               49,775.5
summary.losses_mw             1,044
summary.iterations            23
summary.method                fast-decoupled
…
```

The catalogue and a session's switches are `GET /api/approximations` and `GET`/`PUT
/api/sessions/{sid}/approximations` ([HTTP reference](../../reference/http.md#core-cases-sessions-solve-and-edit)).
CLI: [`ac`](../../reference/cli.md#chatlmp-ac), [`n1`](../../reference/cli.md#chatlmp-n1).

## See also

- [approximations.md](../../approximations.md): every experiment and its numbers
- [Power flow](../concepts/power-flow.md): DC against AC
- [Solve](solve.md): the DC / AC Newton switch
