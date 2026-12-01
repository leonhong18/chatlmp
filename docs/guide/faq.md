# FAQ

*Part of the [Chat LMP documentation](../index.md).*

### Is this ERCOT's network model?

No. ERCOT's own models (SSWG planning cases, the Network Operations Model, CRR models) are CEII and Chat LMP
never fetches, contains or tests with one. Texas2k is Texas A&M's synthetic grid on the ERCOT footprint: real town
names, invented lines. A model you are licensed to use opens with **Open case…** and stays on this machine
([import.md](../import.md)).

### How accurate is it?

The engine is pinned to independent references in the tests: AC to PYPOWER, pandapower and PowerWorld's stored
Texas2k solution, DC-OPF LMPs to PyPSA, SCOPF and FCITC to brute force. The table is in the README's "How accurate
is it?" section, at the repository root.

### Does it do AC OPF?

Not in this release, nor AC security constraints or area interchange. The OPF is a DC-OPF, with a
security-constrained mode; AC Newton-Raphson confirms N-1 outages and the most limiting transfer pairs.
See [concepts/opf-and-scopf.md](concepts/opf-and-scopf.md). An AC solve of an imported PSS/E model does run its
voltage controls: on-load tap changers (COD 1) and switched shunts (MODSW 1 and 2), in the UI, the CLI and as the base
of N-1 ([voltage-controls.md](../voltage-controls.md)).

### Why are the LMPs lossless?

Because ERCOT's are. ERCOT prices LMP = λ − Σ shift factor × shadow price (Nodal Protocols §22 Att. P) and
recovers losses through loss factors in load settlement, not in the price. Chat LMP's LMPs have an energy and a
congestion component and no loss component. See [glossary: LMP](glossary.md#lmp).

### Why is the DC-OPF a linear program?

Cost curves become piecewise-linear offers so the LP's duals (LMPs, shadow prices) are exact, on either engine
(HiGHS's QP path reported the bounded Texas2k QP as unbounded); see [data.md](../data.md), "Modelling choices that
change numbers".

### What does "the network never learns" mean?

Every number from a network tool is a real solve of the loaded, edited network: shift factors, LODFs and OTDFs are
solved from its topology on every run. Tuning and sweeps change inputs (ratings, impedances, loads), never the
factors. See [agents.md](../agents.md).

### Can I load my own PSS/E model? Does it leave the machine?

Yes: **Open case…** takes PSS/E RAW v29-35 (node-breaker included) with `.con`, `.mon` and `.sub`, CIM/CGMES,
MATPOWER and PowerWorld AUX. Uploads go to `$CHATLMP_DATA/uploads/<id>/`, never into git. The app listens on
127.0.0.1 only and sends nothing out, and the MCP server refuses uploads unless started with `--allow-uploads`.
See [import.md](../import.md) and [tools/open-case.md](tools/open-case.md).

### How does it compare to PowerWorld, PSS/E, PyPSA or Dayzer?

It reads their formats (RAW, AUX, MATPOWER) and runs the usual network studies (AC/DC power flow, N-1, transfer
capability, OPF, time steps), with a CLI and an MCP server: JSON schemas, typed errors, hashed and cached runs. Every
grid case is a PyPSA Network, so PyPSA's own studies run on it; what Chat LMP adds to plain PyPSA, measured, is in
[Chat LMP or plain PyPSA?](../why-not-plain-pypsa.md). Of market simulation it has the hourly time series (no
coupling between hours). What the agent interface offers is in
[agents.md](../agents.md#what-the-agent-interface-offers).

### Which cases are there?

Three samples: Texas2k (TAMU's 2,007-bus synthetic grid), IEEE 118 and IEEE 300, fetched by
`scripts/fetch_cases.py`. Then any model you open: your own, or the public PSS/E and CGMES test models
`scripts/fetch_test_models.py` downloads. Nothing opens on its own: pick a case in the welcome view; the CLI and MCP
need `--case`. A plug-in package can add more. See [concepts/cases.md](concepts/cases.md).

### How do I hand a UI session to an agent, and back?

In the UI, `/` then **Hand this session to an agent** saves the session as a snapshot and copies the command that
runs it (`chatlmp snapshot pull` does the same from the CLI). The other way, `chatlmp ui <snapshot>` prints a
link, `/?snapshot=<id>`, that opens the case with the agent's edits in the undo history.
See [concepts/edits-and-snapshots.md](concepts/edits-and-snapshots.md).

### Does it need the internet?

Only to install (uv, npm) and to fetch the public test cases and the basemap once. At run time the API and UI
listen on 127.0.0.1, and the CLI and MCP server solve in-process.

### Which generator costs does the OPF use?

"Studio" costs by default: a documented fuel table (nuclear about $9/MWh, coal about $24, gas $24-60 by unit size,
hydro $6, wind about $0.5). The June-2016 Texas2k file gives every unit the same placeholder cost, so an OPF on it
would only redistribute flow. The edit `cost_model model=case` switches to the file's costs. See
[data.md](../data.md).

### Why does Texas2k's wind read 40% of nameplate?

The case dispatches 5.0 GW of 12.7 GW nameplate, so Chat LMP treats the dispatch as available wind and keeps
nameplate for the wind slider. Near full nameplate (98% and up in this build) AC with reactive limits has no
solution on this synthetic grid; DC still solves. See [troubleshooting.md](troubleshooting.md#ac-does-not-converge).

### Are the time-series hours coupled?

No. Each hour is an independent security-constrained dispatch on that hour's topology and inputs: no ramps, storage
state of charge or unit commitment. See [timeseries.md](../timeseries.md).

### Why does N-1 give two violation counts?

Outages are scored on the violations they cause. A base case with violations of its own would hand them to every
outage, so `with_new_violations` counts only the outages that cause one, and `with_violations` also counts those
that repeat the base case's. On Texas2k the two are equal: its base case has none. See
[concepts/contingencies.md](concepts/contingencies.md).

## See also

- [Getting started](getting-started.md)
- [Glossary](glossary.md)
- [Troubleshooting](troubleshooting.md)
- [Concepts](concepts/index.md)
- the README, at the repository root
