# Concepts

*Part of the [Chat LMP documentation](../../index.md).*

Chat LMP has one model of work, shared by the UI, the CLI and the MCP server. You open a **case** (a network
and its metadata). You pick a **target**: the case, optionally a saved **snapshot**, and an ordered list of
**edits** (open a line, scale a load, re-rate a branch). Every command then solves that edited network from
scratch: nothing is learned and nothing is carried over from an earlier solve, so shift factors and flows always
follow the topology and impedances in front of them. Each result carries its **provenance** (engine fingerprint,
case fingerprint, edits, topology hash, run hash), and the run hash addresses a cache, so asking the same question
twice is free. Work that takes more than a second or two (N-1, SCOPF, time series, sweeps, tuning) runs as a **job**
with an id, progress, cancel and resume.

## Reading order

| Page | What it covers |
|---|---|
| [Cases](cases.md) | What a case is, the built-in cases and what each is good for, how to name a bus or a branch |
| [Edits and snapshots](edits-and-snapshots.md) | Targets, the edit vocabulary, snapshot ids, and moving a session between an agent and the UI |
| [Power flow](power-flow.md) | DC and AC power flow as implemented: assumptions, reactive limits, islands, losses, divergence |
| [Sensitivities](sensitivities.md) | PTDF, LODF and OTDF from the solved network (multi-element outages included), dLMP and finite differences |
| [Contingencies](contingencies.md) | N-1 as Chat LMP runs it: a DC screen, then full AC on every outage, scored on what each outage causes |
| [OPF and SCOPF](opf-and-scopf.md) | The DC-OPF, λ and lossless LMPs, binding constraints, and the security-constrained dispatch with reserves |
| [Sweeps and tuning](sweeps-and-tune.md) | Scenario designs on the worker pool, Parquet results, and optimisers whose every step is a solve |
| [Data and provenance](data-and-provenance.md) | Where data lives, run hashes, the cache, the provenance block and a case's caveats |

Every case is a PyPSA Network and Chat LMP's own kernels solve it by default; pages that describe how results are
computed say which engine runs ([pypsa.md](../../pypsa.md#the-end-state)).

Start with the first three if you are new to the tool. The rest can be read in any order: each page says what it
assumes and links back.

## See also

- [Getting started](../getting-started.md)
- [The tools, one page each](../tools/index.md)
- [Glossary](../glossary.md)
- [The agent interface](../../agents.md)
- [CLI reference](../../reference/cli.md)
