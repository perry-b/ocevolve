#!/usr/bin/env bash
#
# End-to-end demo: evolve the bundled prime_sieve example with a real OpenCode
# session. The example ships inside this (non-git) repo, so we materialize it
# into a throwaway git repo, generate a portable run config, and invoke
# `ocevolve run` against it.
#
# Usage:
#   scripts/evolve_example.sh [model] [iterations] [islands] [target_ms]
#
# Defaults: model=opencode/minimax-m3-free iterations=8 islands=2 target_ms=50
# The model must be authenticated in OpenCode (see `opencode auth`). The free
# opencode/* zen models need no API key.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
MODEL="${1:-opencode/minimax-m3-free}"
ITERS="${2:-8}"
ISLANDS="${3:-2}"
TARGET_MS="${4:-50}"
PROVIDER="${MODEL%%/*}"
MODEL_NAME="${MODEL#*/}"

RUN_DIR="$(mktemp -d "${TMPDIR:-/tmp}/ocevolve-run-XXXXXX")"
REPO="$RUN_DIR/prime"
mkdir -p "$REPO/tests"
cp "$ROOT/examples/prime_sieve/sieve.py"           "$REPO/sieve.py"
cp "$ROOT/examples/prime_sieve/evaluate.py"        "$REPO/evaluate.py"
cp "$ROOT/examples/prime_sieve/tests/test_sieve.py" "$REPO/tests/test_sieve.py"

git -c user.name=ocevolve -c user.email=ocevolve@local -C "$REPO" init -q -b main
git -c user.name=ocevolve -c user.email=ocevolve@local -C "$REPO" add -A
git -c user.name=ocevolve -c user.email=ocevolve@local -C "$REPO" commit -q -m "initial: naive prime sieve"

CONFIG="$RUN_DIR/config.yaml"
cat > "$CONFIG" <<YAML
target:
  path: $REPO
  start_ref: HEAD
  protected_paths: ["tests/**", "evaluate.py"]
goal:
  metric: runtime_ms
  direction: minimize
  target_value: $TARGET_MS
budget:
  max_iterations: $ITERS
islands:
  count: $ISLANDS
  population_size: 10
  migration_interval: 2
  migration_rate: 0.2
map_elites:
  features:
    - {metric: runtime_ms, bins: 5}
    - {metric: code_size_bytes, bins: 5}
mutation:
  max_diff_lines: 400
  max_files_changed: 5
  prompt_template_path: $ROOT/prompts/default.md
opencode:
  host: 127.0.0.1
  port: 4096
  request_timeout_seconds: 400
  models:
    - {provider: $PROVIDER, name: $MODEL_NAME, weight: 1.0}
evaluator:
  command: ["python", "evaluate.py"]
  timeout_seconds: 60
checkpoint:
  dir: $RUN_DIR/checkpoints
  interval: 3
anti_cheat:
  clean_harness: true
  verify_checksums: true
  revalidate_suspicious: true
YAML

echo "run dir:  $RUN_DIR"
echo "target:   $REPO"
echo "model:    $PROVIDER/$MODEL_NAME"
echo "config:   $CONFIG"
echo "----------------------------------------------------------------"

cd "$ROOT"
uv run ocevolve run --config "$CONFIG"

echo "----------------------------------------------------------------"
echo "=== evolve/result diff vs start (sieve.py) ==="
git -C "$REPO" --no-pager diff main evolve/result -- sieve.py || true
echo "================================================================"
echo "artifacts left in: $RUN_DIR"
