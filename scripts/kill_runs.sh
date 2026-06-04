#!/usr/bin/env bash
#
# Emergency stop for an abandoned ocevolve run.
#
# Kills the processes ocevolve spawns and removes the scratch worktrees / run
# dirs it leaves behind. SAFE: it only targets `ocevolve run` and
# `opencode serve` (the headless servers ocevolve starts) — never a plain
# interactive `opencode`, so your own OpenCode session/app is untouched.
#
# Usage:
#   scripts/kill_runs.sh                 # ask for confirmation, then clean up
#   scripts/kill_runs.sh -y              # no prompt
#   scripts/kill_runs.sh -n              # dry run: show what would happen
#   scripts/kill_runs.sh [repo ...]      # also `git worktree prune` these repos
#
# Pass the target repo path(s) if you abandoned a run against a real repo, so
# its stale linked-worktree entries get pruned.
#
# Written for portability (works on the bash 3.2 that ships with macOS): no
# `mapfile`, no `set -u`/`set -e` (a cleanup script should never abort midway).
set -o pipefail

DRY=0
ASSUME_YES=0
REPOS=""

for arg in "$@"; do
  case "$arg" in
    -n|--dry-run) DRY=1 ;;
    -y|--yes)     ASSUME_YES=1 ;;
    -h|--help)    sed -n '2,21p' "$0"; exit 0 ;;
    *)            REPOS="$REPOS $arg" ;;
  esac
done

say() { printf '%s\n' "$*"; }
run() { if [ "$DRY" = 1 ]; then say "  [dry-run] $*"; else eval "$*"; fi; }

# Temp roots ocevolve writes into (worktrees, .oclog files, run dirs).
TEMP_ROOTS=""
for cand in "${TMPDIR:-}" "/tmp"; do
  [ -n "$cand" ] && [ -d "$cand" ] || continue
  case " $TEMP_ROOTS " in *" ${cand%/} "*) ;; *) TEMP_ROOTS="$TEMP_ROOTS ${cand%/}" ;; esac
done
TEMP_ROOTS="${TEMP_ROOTS# }"

# --- 1. inventory --------------------------------------------------------
RUN_PIDS="$(pgrep -f 'ocevolve run'   2>/dev/null | tr '\n' ' ')"
SERVE_PIDS="$(pgrep -f 'opencode serve' 2>/dev/null | tr '\n' ' ')"
ALL_PIDS="$(printf '%s %s' "$RUN_PIDS" "$SERVE_PIDS" | xargs 2>/dev/null)"

say "== ocevolve emergency stop =="
say "ocevolve run PIDs:   ${RUN_PIDS:-none}"
say "opencode serve PIDs: ${SERVE_PIDS:-none}"
say "temp roots scanned:  $TEMP_ROOTS"
[ -n "$REPOS" ] && say "repos to prune:     $REPOS"
[ -z "$ALL_PIDS" ] && say "(no ocevolve/opencode-serve processes running)"

if [ "$DRY" = 0 ] && [ "$ASSUME_YES" = 0 ]; then
  printf 'Proceed with kill + cleanup? [y/N] '
  read -r reply
  case "$reply" in y|Y|yes|YES) ;; *) say "aborted."; exit 0 ;; esac
fi

# --- 2. kill processes (TERM, then KILL stragglers) ----------------------
if [ -n "$ALL_PIDS" ]; then
  say "-- terminating $ALL_PIDS"
  run "kill $ALL_PIDS 2>/dev/null || true"
  if [ "$DRY" = 0 ]; then
    sleep 2
    for pid in $ALL_PIDS; do
      if kill -0 "$pid" 2>/dev/null; then
        say "-- force-killing $pid"
        kill -9 "$pid" 2>/dev/null || true
      fi
    done
  fi
fi

# --- 3. remove scratch worktrees / run dirs / logs -----------------------
# Names ocevolve generates: ocevolve-it<N>-*, ocevolve-eval-*, ocevolve-base-*
# (worktrees); ocevolve-run-*/ocevolve-pairsum-*/ocevolve-live* (run dirs);
# ocevolve-*.oclog (server logs).
for root in $TEMP_ROOTS; do
  [ -d "$root" ] || continue
  find "$root" -maxdepth 1 -name 'ocevolve-*' 2>/dev/null | while IFS= read -r path; do
    [ -n "$path" ] || continue
    say "-- removing $path"
    run "rm -rf '$path'"
  done
done

# --- 4. prune stale worktree registrations in named repos ----------------
for repo in $REPOS; do
  if git -C "$repo" rev-parse --git-dir >/dev/null 2>&1; then
    say "-- git worktree prune in $repo"
    run "git -C '$repo' worktree prune"
  else
    say "-- skip $repo (not a git repo)"
  fi
done

if [ "$DRY" = 1 ]; then say "== done (dry run) =="; else say "== done =="; fi
