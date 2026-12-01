# chatlmp-solver

Chat LMP's engine as a Python library. It holds the case model (every grid case is a `pypsa.Network` with a
MATPOWER-layout array view), the importers, the case registry, the editable `Session`, and the kernels for DC and AC
power flow with voltage controls, sensitivities (PTDF, LODF, OTDF), full AC N-1, DC-OPF, SCOPF, transfer capability,
hosting, hourly time series and the OpenStreetMap region builder. It is the bottom of the component order
solver ← agent layer ← server ← UI. It depends on no other component, and the agent layer (`chatlmp-agent`) and the
server (`chatlmp-server`) build on it. Its import names are sub-packages of the `chatlmp` namespace: `chatlmp.model`,
`engine`, `controls`, `pypsa_model`, `importers`, `cases`, `osm_region`, `timeseries`, `session`, `edit_list`,
`approx`, `inputs`, `plugins`, `config`, `brand`, `legacy`, `lab`, `testing`, `base`, `present` and `bundled`.

## Install

From a checkout, into an environment of its own (Python 3.13 or later):

```
uv pip install packages/solver        # plain pip works too: every dependency is on PyPI
uv pip install 'packages/solver[testing]'   # adds pytest, for chatlmp.testing
```

Inside the repository's workspace, `uv sync` installs every component editable, with the development tools. The full
product (the `chatlmp` command, the API and the UI) is the root distribution: `uv tool install --from <checkout> chatlmp`.

## Data

Cases are read from the data directory, `$CHATLMP_DATA` (default: the platform's user data directory), never from
git. The public sample cases (Texas2k, IEEE 118 and IEEE 300, about 7 MB) come from a script in the checkout, run in
an environment that holds the solver:

```
python scripts/fetch_cases.py         # into $CHATLMP_DATA/cases/
```

[docs/data.md](../../docs/data.md) lists every source and its terms. A model file needs no data directory: the
importers read PSS/E RAW, CIM/CGMES, MATPOWER, PowerWorld AUX and PyPSA networks straight from disk
([docs/import.md](../../docs/import.md)). Plug-in packages add their own cases; `CHATLMP_PLUGINS=` (empty) loads none.

## Use it

A DC and an AC power flow and a DC-OPF on IEEE 118:

```python
from chatlmp.session import Session

s = Session("ieee118")
dc = s.solve("dc")["dc"]    # DCResult: branch flows pf (MW), angles theta (rad), unit output pg
ac = s.solve("ac")["ac"]    # ACResult: converged, iterations, vm, va, losses_mw
r = s.opf()                 # OPFResult: status, objective ($/h), lmp per bus, lam (reference-bus price)
print(ac.converged, ac.iterations, round(ac.losses_mw, 1))   # True 6 132.5
print(r.status, round(r.objective), round(r.lam, 2))         # Optimal 126619 39.49

s.apply({"op": "branch_status", "branch": 6, "on": False})   # an edit: branch 6 out of service
print(abs(s.solve("dc")["dc"].pf).max())                     # the flows after it
s.undo()
```

A model file from disk, solved with the kernels directly (no data directory):

```python
from pathlib import Path
from chatlmp.engine.acpf import ac_power_flow
from chatlmp.engine.network import topology
from chatlmp.engine.opf import solve_dc_opf
from chatlmp.importers.build import build_case

case, report = build_case("my-model", "My model", [Path("model.raw")], Path("work"))
topo = topology(case)
print(ac_power_flow(case, topo).converged, solve_dc_opf(case, topo).status)
```

`python -m chatlmp.lab` runs the approximation lab, which measures every shortcut against the exact method; in a
checkout it rewrites `bundled/approximations.json` (the session defaults) and
[docs/approximations.md](../../docs/approximations.md).

## Tests

```
uv run pytest tests --component solver   # in the workspace
pytest tests                             # in an environment holding only the solver
```

The second leaves out the test modules of the components this environment does not hold, and says so in its summary.
The test-only dependencies are the `dev` dependency group: pytest, pandapower and pypower (the AC cross-checks). A
test that needs data the data directory does not hold skips with the reason. [docs/testing.md](../../docs/testing.md)
covers the data sandbox every run starts in.

## Public interface

| Import | What it offers |
|---|---|
| `chatlmp.cases` | `load_case(id)` (the `Case` arrays), `load_network(id)` (the `pypsa.Network`), `get_provider`, `providers()`, `default_case()`, `register` for a case provider |
| `chatlmp.session` | `Session(case_id)`: edits (`apply`, `undo`, `redo`, `rewrite`), `solve("dc" \| "ac")`, `opf()`, `scopf()`, `contingency()`, `ptdf()`, `lodf()` |
| `chatlmp.engine` | the kernels over a `Case` and its `network.topology`: `dcpf`, `acpf`, `opf`, `scopf`, `contingency`, `sensitivity`, `transfer`, `hosting`, `n11`, and `parallel` (the process pool) |
| `chatlmp.model` | `case.Case` and the MATPOWER column constants; `costs.offer_curves`, the offer pieces every dispatch LP takes; `typical`, the default line and transformer parameters |
| `chatlmp.pypsa_model` | `build` (the one Network builder), `view` (the array view), `export`, and `edits` and `refs` (add, remove and set on a session's own Network) |
| `chatlmp.importers` | `build.build_case` (files to a `Case` and an `ImportReport`), `build.import_upload` (an upload under the data directory) |
| `chatlmp.controls` | `adapter`: tap changers and switched shunts around any AC solver ([voltage-controls.md](../../docs/voltage-controls.md)) |
| `chatlmp.osm_region` | `build_network(Extract, RegionConfig, Hooks)`: OpenStreetMap ways to a bus-branch network ([osm-region.md](../../docs/osm-region.md)) |
| `chatlmp.timeseries` | `provider.HourlyInputs` (a source of hourly inputs) and `runner` (one SCOPF per hour) ([timeseries.md](../../docs/timeseries.md)) |
| `chatlmp.plugins`, `chatlmp.inputs` | `Plugin`, what a plug-in adds (entry-point group `chatlmp.plugins`; [extending.md](../../docs/extending.md#plug-ins)); `Need`, an input a feature reads |
| `chatlmp.approx`, `chatlmp.config` | `default_settings()`, the shortcuts and the engine per operation; the paths and settings (`CHATLMP_DATA` and the rest) |
| `chatlmp.base` | typed errors (`errors.AgentError`), canonical JSON and fingerprints (`hashing`), result frames (`frame`), element identity (`identity`), the artefact store (`store`), `testhooks` |
| `chatlmp.present` | the result payloads (network, solves, N-1, PTDF, FCITC, hosting) the API returns and the agent commands build on |
| `chatlmp.bundled` | the packaged data: `approximations.json` and `examples/` |
| `chatlmp.testing` | the test sandbox and the pytest plug-in `chatlmp.testing.pytest_plugin`; `SandboxExtension` for a plug-in's suite ([testing.md](../../docs/testing.md#plug-in-packages-tests)) |

Which engine solves each operation, the kernels or PyPSA, is set out once in
[docs/pypsa.md "The end state"](../../docs/pypsa.md#the-end-state). The agent layer's `chatlmp.agent.errors`,
`hashing`, `frame`, `identity`, `store`, `testhooks` and `bundled_examples` are aliases of `chatlmp.base.*` and
`chatlmp.bundled`: the same module objects, present where the agent layer is installed.

## See also

The repository's [README](../../README.md), and [docs/architecture.md "Components"](../../docs/architecture.md#components)
for how the components fit together. The next component up is the [agent layer](../agent/README.md).
