# Data and provenance

*Part of the [Chat LMP documentation](../../index.md).*

Chat LMP uses public data only, keeps all of it outside git, and says on every solve and job result what it was computed
from.

## Where data lives

Everything sits under `$CHATLMP_DATA` (default the platform's user data directory: `~/Library/Application Support/chatlmp` on macOS, `~/.local/share/chatlmp` on Linux); the repository holds code
and generated docs only. `uv run chatlmp doctor` prints where it is.

| Directory | Written by | Holds |
|---|---|---|
| `cases/` | `scripts/fetch_cases.py`, `scripts/fetch_test_models.py` | the sample cases (Texas2k, IEEE 118/300) and the public importer test models |
| `basemap/` | `scripts/extract_basemap.sh` | `texas.pmtiles`, the map's tiles (optional: the map draws without it) |
| `cache/` | the app | schematic layouts for cases without coordinates |
| `uploads/<id>/` | **Open case…**, `cases import` | models you opened, and everything derived from them |
| `runs/` | the CLI, the MCP server, sweeps and tunes | jobs (`runs/<id>/`) and the result cache (`runs/cache/`) |
| `snapshots/` | `snapshot create`, the hand-off | saved case + edits |

`CHATLMP_AGENT_DATA` moves `runs/` and `snapshots/` to a directory of their own, with `edits/`, the folder where an
MCP agent may write edit files. A plug-in keeps its own folders beside these, and `chatlmp doctor` lists each input a
feature reads, whether it is there, and the guide that says how to get it. Sources, licences and the fetch commands are
in [data.md](../../data.md).

**Uploads stay on this machine.** A licensed planning model may be CEII. An upload lives under `uploads/<id>/` with
its own runs, snapshots and cache (never the shared cache), and deleting it deletes them. The MCP server refuses an
uploaded case unless started with `--allow-uploads`. ERCOT's own models (SSWG, NOM, CRR) are never fetched,
committed or used in tests; development uses public test files ([import.md](../../import.md)).

## The provenance block

Every solve and job result carries one (discovery, case, snapshot and listing commands answer without one):

```
$ uv run chatlmp opf --case texas2k --limit 1
{"command": "opf", …,
 "provenance": {"tool": {"name": "chatlmp", "version": "0.1.0", "engine": "42b00ab808c0"},
  "run": "0cad87b55aaca149", "cached": true, "created": "2026-11-30T13:21:44+00:00",
  "case": {"id": "texas2k", "fingerprint": "37611f9e7a8a"}, "snapshot": null, "edits": [],
  "state": "1bb0f3623bda", "topology": "15a24cc4da94",
  "data": {"source": "…/cases/texas2k/Texas2000_June2016.m",
           "terms": "Synthetic; free for commercial or non-commercial use (TAMU). Cite Birchfield et al., …"},
  "engine": {"name": "kernel", "pypsa": "1.2.4"}}}
```

- **`tool.engine`**: a hash of every source file of the engine.
- **`case.fingerprint`**: a hash of the case's tables and the metadata solves read; a rebuilt case gets a new one.
- **`snapshot`** and **`edits`**: the target the command solved, edits in the order they applied.
- **`state`** and **`topology`**: the edited working state, and the in-service branches and units only.
- **`data`**: the source files and their terms. A time-series result adds `inputs`, where each input's hours came from
  (`"load: file"`, …).
- **`engine`** (on `dc`, `ac`, `opf` and `scopf`, the results with an engine choice): which engine solved, `kernel`
  (Chat LMP's own) or `pypsa` (`--engine pypsa`), and the PyPSA release the case model is
  ([pypsa.md](../../pypsa.md#the-end-state)).
- **`run`**: the **run hash**, a SHA-256 of engine, case fingerprint, edits, command and inputs.
  Presentation flags (`--format`, `--limit`) are left out, so this `--limit 1` call hit the cache of an earlier
  `opf --case texas2k` (`cached: true`, same run hash).

**Why an engine edit misses the cache.** The engine hash is part of every run hash, so any code change, even a
comment, gives new run hashes and fresh solves. A cached result can never outlive the code that made it.
`--no-cache` forces a solve anyway.

## Caveats a case carries

`cases show` prints a case's `caveats` beside its size: what its data cannot tell you. The samples carry none
(`"caveats": null`), and the [Cases](cases.md#the-cases) table lists what each is not. An imported model's import
report says what was read, what was approximated and what was left out ([import.md](../../import.md)); a case a
plug-in adds lists its own.

## See also

- [Data, sources and terms](../../data.md)
- [Cases](cases.md) and [Opening a case](../tools/open-case.md)
- [Chat LMP for agents](../../agents.md): the run hash, jobs and output conventions
- CLI: [`chatlmp doctor`](../../reference/cli.md#chatlmp-doctor), [`chatlmp cases show`](../../reference/cli.md#chatlmp-cases-show)
