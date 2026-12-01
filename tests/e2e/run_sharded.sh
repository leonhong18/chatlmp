#!/bin/bash
# Run the full headless smoke test split across n shards. Each shard gets its OWN dev server (own API/UI ports,
# own data, agent and plug-in store dirs - a fresh sandbox `tests/e2e/sandbox.py make` clones from CHATLMP_DATA) and
# its own CHATLMP_WORKERS budget, sized from its own segments' declared worker needs (smoke.py's segment registry,
# `--plan n --workers T`): the shard holding the heaviest pool user gets most of it, a segment that reserves a
# share gets that, every other shard a floor of 1.
# Previously every shard ran against one shared server: their jobs queued behind each other on its one worker
# pool and could race on its shared mutable state (sessions, uploads, runs) - the likely cause of three flaky
# gate runs in a row (varying crash points, an unexplained 404) under real load; a later gate then found a
# pool-heavy segment timing out on a 1-worker shard for the same reason. Cuts wall time close to 1/n on an idle
# machine; under CPU contention the gain is smaller (no measured numbers yet - the quiet-machine timing run is
# still pending). Asserts nothing beyond what `uv run pytest -m e2e` already asserts: same check keys.
#
# Usage: tests/e2e/run_sharded.sh <n>
#
# Needs CHATLMP_DATA pointed at a data directory to build each shard's sandbox from - `uv run python
# tests/e2e/sandbox.py make <dir>` made one earlier, or it is the app's own data directory (docs/data.md).
# Each shard clones its OWN sandbox from it with `sandbox.py make` (APFS clonefile, instant, copy-on-write,
# never a write back to the source): `smoke.py`'s `Guard` then refuses to run against a server whose stores
# (data, agents' runs, each plug-in's) are not proven to be inside one of these, so a shard can never silently land a
# write in shared data the way a hand-rolled symlink/clone recipe once did (it happened for real, through a
# symlinked sandbox - see docs/testing.md "The e2e sandbox"). CHATLMP_API_PORT and CHATLMP_UI_PORT
# (defaults 8770/5180, as scripts/dev uses) are the base; shard i uses base + i. CHATLMP_WORKERS (default
# 10) is the total split across shards below, not added per shard.
#
# Extensions pass through unchanged, to every shard's scripts/dev and smoke.py: CHATLMP_PROJECT (the uv project whose
# environment runs the API, the sandbox, the plan, the shards and the merge; default this repository's), CHATLMP_UI_EXT
# (the UI's extensions) and CHATLMP_E2E_EXT (the smoke's). Unset, none: the core alone. A plug-in package's own wrapper
# sets them; give absolute paths (the smoke runs from this repository's root).
#
# macOS ships bash 3.2 (no `wait -n`, no associative arrays), so this waits on each shard's PID in turn instead
# of racing them, and uses parallel indexed arrays instead of a map.
set -euo pipefail

N="${1:?usage: tests/e2e/run_sharded.sh <n>}"
case "$N" in (''|*[!0-9]*) echo "n must be a positive integer, got '$N'" >&2; exit 2 ;; esac
if [ "$N" -lt 1 ]; then echo "n must be >= 1, got $N" >&2; exit 2; fi

ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
# the environment every Python step below runs in, as scripts/dev runs the API: with a plug-in's project, its sandbox
# layout and stores are known to sandbox.py and smoke.py's guard (an absolute path: uv runs them from ROOT)
PROJECT="$(cd "${CHATLMP_PROJECT:-$ROOT}" && pwd)"
PY=(uv run --project "$PROJECT" --directory "$ROOT" python)  # a command, not a function: `&` keeps its PID to kill
OUT="$ROOT/docs/screenshots"
mkdir -p "$OUT"
# smoke.py's own per-shard/merge JSON (smoke.shard{i}of{n}.json, smoke.json) lands under .smoke-output/ unless
# --refresh-docs/CHATLMP_SMOKE_REFRESH_DOCS=1 is set, which this script never does - only the stdout logs
# below are actually written under docs/screenshots/ (by this script's own `>` redirections).
rm -f "$ROOT/.smoke-output"/smoke.shard*of*.json "$OUT"/shard-*.stdout.log "$OUT"/server-*.stdout.log

# Each also read under its deprecated earlier name (GRID_STUDIO_<X>, packages/solver/src/chatlmp/legacy.py).
BASE_DATA="${CHATLMP_DATA:-${GRID_STUDIO_DATA:-}}"
[[ -n "$BASE_DATA" ]] || { echo "run_sharded.sh needs CHATLMP_DATA pointed at a data directory to clone shards from" >&2; exit 2; }
API_BASE="${CHATLMP_API_PORT:-${GRID_STUDIO_API_PORT:-8770}}"
UI_BASE="${CHATLMP_UI_PORT:-${GRID_STUDIO_UI_PORT:-5180}}"
TOTAL_WORKERS="${CHATLMP_WORKERS:-${GRID_STUDIO_WORKERS:-10}}"

WORK="$(mktemp -d "${TMPDIR:-/tmp}/run_sharded.XXXXXX")"

echo "run_sharded: $N shards, $(uptime)" >&2

# Each shard's own sandbox, made by `tests/e2e/sandbox.py make` (not hand-rolled): it clones BASE_DATA with
# APFS clonefile cloning (instant, copy-on-write - never a link, so no write ever reaches BASE_DATA or the real
# data behind it), starts uploads, runs and each installed plug-in's state empty, and writes a sandbox.json beside it
# that `smoke.py`'s Guard checks before letting a shard's server run at all.
make_shard_sandbox() {  # $1 = destination dir (must not exist yet); sets SHARD_DATA and SHARD_ENV (every store's variable)
  local dest="$1" out rc=0
  set +e
  out="$("${PY[@]}" tests/e2e/sandbox.py make "$dest" --from "$BASE_DATA")"
  rc=$?
  set -e
  if [ "$rc" -ne 0 ]; then
    echo "tests/e2e/sandbox.py make $dest failed:" >&2
    echo "$out" >&2
    cleanup
    exit 1
  fi
  SHARD_DATA="$(echo "$out" | sed -n 's/^export CHATLMP_DATA=//p')"
  SHARD_ENV="$(echo "$out" | sed -n 's/^export //p')"
  if [ -z "$SHARD_DATA" ]; then
    echo "tests/e2e/sandbox.py make $dest did not print the expected environment:" >&2
    echo "$out" >&2
    cleanup
    exit 1
  fi
}

# Per-shard worker split: `smoke.py --plan n --workers T` prints one line per shard, "<i> <workers> <segment> ...",
# sized from the segments' own declarations (smoke.py `worker_split`: a floor of 1 each; a segment that reserves a
# count gets it out of the spare; the rest goes to the shard holding a segment that asks for it, an extension's full
# AC N-1 over a large case, say), so this script names no segment. The plan, every shard and the merge read the
# extensions `CHATLMP_E2E_EXT` names (smoke.py; unset or empty: none) alike: each inherits this environment.
PLAN="$("${PY[@]}" tests/e2e/smoke.py --plan "$N" --workers "$TOTAL_WORKERS")"
workers_for() {  # $1 = shard index (1-based)
  echo "$PLAN" | awk -v i="$1" '$1 == i { print $2 }'
}

SERVER_PIDS=()
PIDS=()
cleanup() {
  kill "${SERVER_PIDS[@]:-}" "${PIDS[@]:-}" 2>/dev/null || true
  rm -rf "$WORK"
}
trap 'cleanup; exit 130' INT
trap 'cleanup; exit 143' TERM

for ((i = 1; i <= N; i++)); do
  make_shard_sandbox "$WORK/shard$i"
  api_port=$((API_BASE + i))
  ui_port=$((UI_BASE + i))
  workers="$(workers_for "$i")"
  echo "shard $i: API $api_port, UI $ui_port, $workers worker(s), data $SHARD_DATA" >&2
  (
    while IFS= read -r line; do export "$line"; done <<<"$SHARD_ENV"  # the data directory and every store a plug-in adds
    CHATLMP_API_PORT="$api_port" CHATLMP_UI_PORT="$ui_port" CHATLMP_WORKERS="$workers" exec "$ROOT/scripts/dev"
  ) >"$OUT/server-$i.stdout.log" 2>&1 &
  SERVER_PIDS+=($!)
done

for ((i = 1; i <= N; i++)); do
  api_port=$((API_BASE + i))
  up=0
  for _ in $(seq 1 60); do
    if curl -sf --max-time 2 "http://127.0.0.1:$api_port/api/health" >/dev/null 2>&1; then up=1; break; fi
    sleep 1
  done
  if [ "$up" -ne 1 ]; then
    echo "shard $i's dev server never answered on port $api_port; see $OUT/server-$i.stdout.log" >&2
    cleanup
    exit 1
  fi
done

for ((i = 1; i <= N; i++)); do
  ui_port=$((UI_BASE + i))
  CHATLMP_UI_URL="http://127.0.0.1:$ui_port" "${PY[@]}" tests/e2e/smoke.py --shard "$i/$N" >"$OUT/shard-$i.stdout.log" 2>&1 &
  PIDS+=($!)
done

STATUS=0
for ((i = 0; i < N; i++)); do
  pid="${PIDS[$i]}"
  if ! wait "$pid"; then
    echo "shard $((i + 1))/$N (pid $pid) exited non-zero; see $OUT/shard-$((i + 1)).stdout.log" >&2
    STATUS=1
  fi
done

kill "${SERVER_PIDS[@]:-}" 2>/dev/null || true
wait "${SERVER_PIDS[@]:-}" 2>/dev/null || true

MERGE_STATUS=0
"${PY[@]}" tests/e2e/smoke.py --merge "$N" || MERGE_STATUS=$?
if [ "$STATUS" -eq 0 ] && [ "$MERGE_STATUS" -eq 0 ]; then
  rm -f "$OUT"/shard-*.stdout.log "$OUT"/server-*.stdout.log  # a clean run's per-shard logs are noise; a failed one keeps them to debug
else
  echo "a shard or the merge failed; its log(s) are kept at $OUT/shard-*.stdout.log and $OUT/server-*.stdout.log" >&2
fi

rm -rf "$WORK"
echo "run_sharded: done, $(uptime)" >&2
exit $((STATUS || MERGE_STATUS))
