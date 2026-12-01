# Compare two states and carry the difference as a patch

*Part of the [Chat LMP documentation](index.md).*

`chatlmp compare` puts two states of one case side by side under the same solve. It reports what moved: the
summary deltas, the elements that moved most in each table, and the elements switched in or out of service. It also
gives the **patch**, the edit list that turns base into other, which any targeted command can apply with
`--edits-file`. It is a CLI command and an MCP tool (`compare`). The UI's Baseline control is the second half of this
work and comes later.

```
uv run chatlmp snapshot create --case texas2k --edit "load_scale area=5 factor=1.1" --label "west +10%"     # → A
uv run chatlmp snapshot create --snapshot A --edit "branch_rating branch=2947 mva=400"                    # → B
uv run chatlmp compare --base A --other B --command opf --limit 5
uv run chatlmp compare --base A --other B --patch-out patch.json
uv run chatlmp snapshot create --snapshot A --edits-file patch.json                                        # → B again
```

## States

`--base` and `--other` each name a **state**: a case and an ordered edit list. Each can be given as one of these:

| Form | Example | The state |
|---|---|---|
| a snapshot id | `b15dc271982c` | its case and edits |
| a targeted job | `sc-45968615a5fc`, `n1-…`, `atc-…`, `ho-…`, `ts-…` | the job's target as it was resolved when the job started |
| a tune | `tu-45ec2ff21389` | its best point (the tune's best snapshot) |
| a sweep scenario | `sw-3ebaa6f9c3c4/4` | scenario 4's case and filled-in edits |
| a case id | `texas2k` | the case with no edits |

`--base` defaults to other's case with no edits, so `compare --other B` means "B against the case". Both states
must be of one case and one build of it. A job made on an earlier build of the case is refused (exit 4), as a
snapshot is. Comparing different cases is out of scope.

`compare` saves both states as snapshots, which is idempotent because snapshots are content-addressed. Each side
then has a `snapshot` id and a `ui` link, and the patch has a base it can name.

## The solve and its options

`--command dc|ac|opf|scopf` picks the solve for both states. If it is omitted, a run's own command is used when it
is one of these four (a scopf job, or a sweep or tune over `opf`). Otherwise the solve is `dc`. Two runs with
different commands need `--command`.

`--options '{"monitor_min_kv": 345}'` gives the solve's own inputs for both states, as listed by
`chatlmp schema <command>` without `case`, `snapshot` or `edits`. Without `--options`:

- a run of the chosen command keeps its own inputs. That includes the engine: sweeps and tunes solve dc, ac and opf
  on the kernels unless their spec names an `engine`, so their scenarios and points are compared on the kernels too;
- a side that is not such a run takes the other side's run inputs, so a snapshot compared with a scopf job is solved
  with the job's options;
- otherwise both sides use the command's defaults (for dc, ac and opf, the kernel: [pypsa.md](pypsa.md) "The end
  state").

`--options '{"engine": "kernel"}'` solves both states on Chat LMP's kernels instead.

Each side's `options` field lists the non-default inputs it was solved with. When the two sides differ, a note says
that the patch carries edits only.

Each state is solved through the run cache. A state solved before, for example by the job you are comparing, costs
nothing. For a long scopf on a large case, run each side as a job first (`scopf --snapshot <id> --detach`);
`compare` then reads both from the cache.

## What it returns

| Field | What it holds |
|---|---|
| `solve`, `base`, `other` | the command, and each side's ref, kind, snapshot, label, edit count, options, UI link and solve status (`converged`, or `status` and `certified`) |
| `summary` | every numeric scalar of the two results by its selector path (`lambda`, `summary.max_loading`, `reserves.mcpc.RRS`), as `{base, other, delta}`; element ids such as `summary.max_loading_branch` have no delta; timings and solver counters are left out |
| `changed` | per table and column, how many elements differ at the shown precision |
| `movers` | the elements that moved most, by \|delta\|: `branch.p`, `branch.loading`, `branch.mu` (opf), `bus.lmp`, `bus.vm` (ac), `gen.p`, and `pair.shadow_price` (scopf: binding (element, contingency) pairs, with `in` saying which state binds them); `--limit` rows each, unmoved elements left out |
| `switched` | branches and units switched (`branch.on`, `gen.on`) and buses energised or de-energised (`bus.live`) |
| `patch` | `exact`, `apply_to`, `edits`, `file` and the `apply` command (below) |
| `tables` | with `--full`: every element's `<col>_base`, `<col>_other` and `<col>_delta`, columnar |
| `provenance` | the tool and engine, a run hash over both solves' run hashes, `cached` (both solves were cache hits), the case and its fingerprint, and per side the snapshot, edits, run hash, topology hash and (dc, ac, opf) the engine that solved |

`--format parquet --out <dir>` writes the same delta tables (`bus.parquet`, `branch.parquet`, `gen.parquet`,
`pair.parquet` for scopf). `--format table` prints the result for people.

Values carry the API's precision. In `movers`, the delta is the difference of the shown values, so base + delta =
other as printed. The tables keep full precision.

**Matching elements.** Rows are matched on their identity ([flexibility.md](flexibility.md), "Identity"): a bus by
its external number, a branch or a unit by its component name (`key`), which no edit changes. Each row also shows its
case row (`branch`, `gen`; null for an element one state's edits added), and element ids such as
`summary.max_loading_branch` (a case row) and `summary.max_loading_key` (its name) are listed for both states without a
delta. A scopf pair is matched on component names: the monitored branch's `key` (an interface's name) and the names
of the branches and units its contingency takes out (the pair table's `outaged` and `tripped`), never on labels,
which twin circuits share, nor on the contingency id, a position in that state's own list. When either state's edits
add or remove elements, each branch is labelled from its own state. Only the result tables are compared, never the engine's internals. An element present in one state
only is kept and marked in an `in` column (`both`, `base` or `other`), with nulls on the side that lacks it. A scopf
pair that binds in one state only has shadow price 0 in the other.

**A diverged AC side** has no flows. `converged` is false, the command exits 5 with an `error` beside the result (as
`ac` does), `movers` is empty and a hint says which side diverged. Columns present in one result only never count as
changed.

## The patch

The patch is the edit list that turns base into other:

- **exact** (`exact: true`): other's edits start with base's edits. The patch is the edits other adds, applied on top
  of base.
- **otherwise**: the patch is other's whole edit list, applied to the bare case.

Either way, applying the patch where it says gives other's state, and so other's snapshot id. `--patch-out
<file>` writes it as a document:

```json
{"format": "edit-patch", "version": 1, "case": "texas2k", "case_fp": "49df23258777",
 "from": "b15dc271982c", "to": "d89cf61a7ba5", "exact": true, "apply_to": "b15dc271982c",
 "edits": [{"op": "branch_rating", "branch": 2947, "mva": 400.0, "which": "a"}]}
```

`--patch-out` writes a new file or replaces an earlier patch. It never overwrites any other file (exit 8). A patch of
an uploaded model is not written outside its upload; the edits are still in the result's `patch.edits`.

### `--edits-file` on every targeted command

Every command that takes a target (`dc`, `ac`, `opf`, `scopf`, `n1`, `snapshot create`, `cases export`, …) takes
`--edits-file <file>`. Its edits are applied after the snapshot's edits and after any `--edit`. The file is JSON and
holds either:

- a list of edits, as objects or `"<op> key=value …"` strings;
- a patch. A patch applies only to the state it was made for: `apply_to` must be the state that the snapshot and
  `--edit`s give. Otherwise it is refused (exit 2) with the flags that do apply it (`--snapshot <base>`, or
  `--case <case>` for a patch on the bare case). To reuse a patch's edits elsewhere, copy its `edits` into a plain
  list.

The file is read when the command starts, in the current directory. A job stores the edits themselves, never the
path, so a detached runner does not depend on where it was started. Errors give the line number or the item's
position and never quote the file's text. Over MCP the field is `edits_file`; an MCP client can also pass
`patch.edits` straight into `edits`.

In a sweep or tune spec, `inputs: {edits_file: <file>}` is read the same way when the spec is loaded (relative to the
current directory) and its edits join the spec's `edits`, after the spec's own. The stored spec holds the edits, so a
detached run needs no file, and editing the file makes a new run rather than returning the old one. A patch there
must apply to the spec's state, so the spec's own edits cannot vary it with parameters.

## The patch format will follow the engine

Since 2026-10-19 Chat LMP is rebuilt on PyPSA (the case model is now a pypsa Network, which
the kernels solve on: [pypsa.md](pypsa.md) "The end state") and that edits will follow PyPSA's add/remove component
API. The patch format
therefore lives in one module, `packages/agent/src/chatlmp/agent/patch.py`. It compares edits as opaque canonical JSON, and
the specification of the format will land there. `compare` itself depends only on result tables keyed by element, so it
is already ready for components that one state adds or removes.

## Examples

```
chatlmp compare --other B --command ac --limit 5                            # B against the bare case, AC
chatlmp compare --base sw-3ebaa6f9c3c4/0 --other sw-3ebaa6f9c3c4/4           # two scenarios of a sweep (opf)
chatlmp compare --base sc-45968615a5fc --other B                            # a scopf job's state and options vs B
chatlmp compare --base A --other B --command scopf --options '{"monitor_min_kv": 345}'
chatlmp compare --base A --other B --command opf --format parquet --out /tmp/delta
```
