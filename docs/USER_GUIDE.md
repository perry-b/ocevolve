# ocevolve — User Guide

How to install ocevolve, point it at a project, run an evolution, and read the
results. For *how it works* see [ARCHITECTURE.md](ARCHITECTURE.md); for API-level
detail see [INTERNALS.md](INTERNALS.md).

---

## 1. What you need

| Requirement | Why | Check |
|-------------|-----|-------|
| **Python 3.11+** | Runtime | `python3 --version` |
| **[uv](https://github.com/astral-sh/uv)** | Env + runner | `uv --version` |
| **[OpenCode](https://opencode.ai) CLI** on PATH | The mutation operator | `opencode --version` |
| An **authenticated model** in OpenCode | To run agentic mutations | `opencode auth` (the free `opencode/*` zen models need no API key) |
| **Docker** *(optional)* | Sandbox the evaluator | `docker info` |

Install uv on macOS with `brew install uv` (or the official installer).

---

## 2. Install

```bash
git clone <this-repo> ocevolve     # or: cd into it
cd ocevolve
uv sync                            # creates .venv and installs deps
uv run ocevolve --version          # sanity check
```

All `ocevolve` commands run through `uv run` from the repo root, e.g.
`uv run ocevolve validate -c config.yaml`.

---

## 3. The mental model in 60 seconds

- ocevolve optimizes a **target** — a git repository that can score itself.
- Each candidate version of the whole project is a **git commit** (the "genome").
- A round-robin loop repeatedly: picks a parent genome, hands its checkout to an
  **OpenCode agent** to make one focused improvement, commits the result,
  **scores** it, and files it into a quality-diversity database.
- Your starting branch is never modified. At the end you get one squashed branch,
  **`evolve/result`**, whose diff is the net optimization.

Three things you must provide in the target:
1. **Evolvable code** — what the agent is allowed to change.
2. **A protected harness** — tests + an evaluator the agent must *not* change.
3. **An evaluator** that prints a **metrics JSON** the engine reads.

---

## 4. Quickstart with a bundled example

Two example targets ship with the repo: `examples/prime_sieve` (naive primality)
and `examples/pair_sum` (naive O(n²) pair counting). Each has an obvious
algorithmic win for the agent to find.

The examples live *inside* this (non-git) repo, so the helper script
materializes one into its own throwaway git repo and runs the engine against it:

```bash
# scripts/evolve_example.sh [model] [iterations] [islands] [target_ms]
scripts/evolve_example.sh opencode/minimax-m3-free 6 2 50
```

Watch the event stream. With a reachable `target_ms`, the run stops with
`stopped: goal` once the agent discovers the fast version, and prints the
`evolve/result` diff at the end.

> The bottleneck is the OpenCode session, not the evaluator. If your model is
> slow, lower the iteration count or use a faster/authenticated model.

---

## 5. Anatomy of a target project

A minimal target looks like:

```
my_target/
├── solver.py            # evolvable code (the agent changes this)
├── evaluate.py          # the evaluator (PROTECTED — emits metrics JSON)
└── tests/
    └── test_solver.py   # correctness oracle (PROTECTED)
```

### 5.1 The evaluator contract

The evaluator is any command. By contract it prints a **single JSON object on
the last non-empty line of stdout** (or writes it to a file — see
`evaluator.output`). Keys are metrics; only numeric values are used.

It must include:
- the metric named in your config's `goal.metric` (e.g. `runtime_ms`);
- every metric named in `map_elites.features`;
- ideally a `combined_score` (see below).

Example metrics line:
```json
{"runtime_ms": 156.0, "correctness": 1.0, "code_size_bytes": 431, "combined_score": -156.0}
```

Exit code may be nonzero on a correctness failure — the engine still reads the
metrics (so it can record a failed candidate); it only treats *unparseable / no
numeric metrics / timeout / unrunnable* as an evaluation failure.

### 5.2 Emit a correctness-gated `combined_score`

`combined_score` is the fitness the engine maximizes. **Gate it on
correctness**, or the agent can "win" by breaking the code so it returns
instantly. Pattern:

```python
combined_score = -runtime_ms if correct else -1e12   # minimize runtime, but only if correct
```

If you omit `combined_score`, ocevolve injects one from your goal
(`+value` for maximize, `-value` for minimize) — but that version is *not*
correctness-aware, so emitting your own is strongly recommended.

### 5.3 Make correctness independent

Put the ground-truth check inside the **protected** evaluator/tests, computed by
a *different* method than the solver (e.g. a reference implementation, or known
expected outputs for fixed seeded inputs). Because the agent cannot edit
protected paths, it cannot weaken the correctness check. The bundled `pair_sum`
example does this: `evaluate.py` counts pairs with an independent O(n) hashmap
reference and compares.

---

## 6. Writing the config

Config is YAML. Validate it any time with
`uv run ocevolve validate -c config.yaml`. A fully annotated example
(`config.example.yaml` in the repo) targets `examples/prime_sieve`:

```yaml
target:
  path: /abs/path/to/my_target     # the target git repo
  start_ref: HEAD                  # read-only starting point
  protected_paths: ["tests/**", "evaluate.py"]   # the agent must not touch these

goal:
  metric: runtime_ms               # a key the evaluator emits
  direction: minimize              # or "maximize"
  target_value: 50.0               # early-stop when best crosses this (null = no goal stop)

budget:
  max_iterations: 8                # agentic iterations (excludes the baseline)
  # max_wall_seconds: 1800         # optional wall-clock cap

islands:
  count: 2                         # few islands — agentic mutation is expensive
  population_size: 10
  migration_interval: 2            # migrate every N generations
  migration_rate: 0.2

map_elites:
  features:                        # MAP-Elites grid axes — must be metric names
    - {metric: runtime_ms, bins: 5}
    - {metric: code_size_bytes, bins: 5}

mutation:
  max_diff_lines: 400              # reject oversized children
  max_files_changed: 5
  prompt_template_path: /abs/path/to/ocevolve/prompts/default.md
  inspirations: {top_performers: 2, diverse_outliers: 2}

opencode:
  host: 127.0.0.1
  request_timeout_seconds: 400
  models:                          # tried in order, with fallback
    - {provider: opencode, name: minimax-m3-free, weight: 1.0}

evaluator:
  command: ["python", "evaluate.py"]
  cwd_relative_to_target: "."
  timeout_seconds: 60
  output: stdout_json              # or "file" with output_path

checkpoint:
  dir: /abs/path/to/run/checkpoints   # keep OUTSIDE the target repo
  interval: 3

# optional — defaults shown
sandbox:
  enabled: false
  kind: none                       # docker | e2b(not yet)
anti_cheat:
  clean_harness: true
  verify_checksums: true
  revalidate_suspicious: true
  suspicious_factor: 10.0
  revalidation_runs: 2
  revalidation_tolerance: 0.25
```

Tips:
- Keep the **config and `checkpoint.dir` outside the target repo** so they don't
  become part of the genome.
- `prompt_template_path` is user-editable — tune the instructions to your domain.
  Slots `{goal}`, `{parent_metrics}`, `{inspirations}`, `{artifacts}` are filled
  in automatically.
- `feature` `min`/`max` are advisory; only `bins` matters (the engine auto-scales).

---

## 7. Running

```bash
uv run ocevolve validate --config config.yaml   # check the schema first
uv run ocevolve run --config config.yaml         # run; events stream live
uv run ocevolve run --config config.yaml --quiet # only the final summary
```

### Reading the event stream

```
[baseline] commit=… metrics={'runtime_ms': 156.0, 'correctness': 1.0, …}
[rejected] iteration=1 island=0 reason=no_changes
[accepted] iteration=2 island=0 commit=… parent=… model=minimax-m3-free metrics={'runtime_ms': 1.3, …}
[migrated] iteration=2
[checkpoint] iteration=3
[finalized] commit=… result_commit=…
=== run complete ===
stopped:    goal
iterations: 2 (1 accepted)
rejections: {'no_changes': 1}
start:      …
best:       … {'runtime_ms': 1.3, 'correctness': 1.0, …}
result:     evolve/result (…)
```

`rejections` tallies why children were dropped — see the
[rejection taxonomy](INTERNALS.md#rejection-taxonomy-reason-on-rejected-tallied-in-runresultrejections).

### The result

```bash
# the net optimization (single squashed commit on evolve/result)
git -C /path/to/my_target diff main evolve/result

# the full archive of every candidate (hidden refs)
git -C /path/to/my_target for-each-ref refs/evolve/
git -C /path/to/my_target log --all --oneline
```

`evolve/result`'s parent is your original start commit and its tree is the
winner's exact tree, so the diff is the clean net change with no intermediate
agent noise.

---

## 8. Tuning the search

| Want | Change |
|------|--------|
| Stop as soon as "good enough" | Set `goal.target_value` |
| More exploration / diversity | More `islands.count`, more `map_elites` dimensions/bins |
| Share good solutions sooner | Lower `islands.migration_interval` |
| Tighter, more reviewable diffs | Lower `mutation.max_diff_lines` / `max_files_changed` |
| Richer prompt context | Increase `mutation.inspirations.*` |
| Resilience to a flaky model | List several `opencode.models` (fallback order) |
| Cap total time | Set `budget.max_wall_seconds` |

Because agentic iterations are expensive, prefer **few islands, small
populations, few iterations, and a goal target** over OpenEvolve-scale defaults.

---

## 9. Sandboxing the evaluator (Docker)

To run scoring in an isolated, network-less container (recommended for
unattended runs of untrusted output):

```yaml
sandbox:
  enabled: true
  kind: docker
  image: python:3.11-slim     # must contain whatever your evaluator needs
  network: none               # no network during scoring
  memory: 512m                # optional
  cpus: 1.0                   # optional
```

The working tree is bind-mounted at `/work`; your `evaluator.command` runs there.
Make sure the image has your evaluator's runtime/dependencies (the bundled
examples are pure stdlib, so `python:3.11-slim` suffices). The Docker daemon must
be running.

---

## 10. Anti-cheat: setting `protected_paths`

List **everything that defines "correct" and "fast"** — your tests and your
evaluator — so the agent optimizes the real code rather than the scoring. With
the defaults (`clean_harness`, `verify_checksums` on), the engine:

- rejects any child that diffs a protected path;
- independently checksums the protected fileset;
- scores from a fresh checkout with the protected harness restored to pristine;
- re-validates suspiciously large improvements.

Gitignore-style globs: `["tests/**", "evaluate.py"]`. If you see lots of
`protected_paths` rejections, your agent is trying to edit the harness — tighten
the prompt, or confirm the protected set is what you intend.

---

## 11. Checkpoints & resuming

The database is checkpointed to `checkpoint.dir` every `checkpoint.interval`
iterations and at the end of a run (per-program JSON + metadata, OpenEvolve's
format). The genome *content* lives in the target repo's git objects under
`refs/evolve/*`, independent of the checkpoint. (A turnkey `--resume` CLI flag is
not yet wired; the pieces — `EvolutionDatabase.load` + the surviving refs — are
in place.)

---

## 12. Troubleshooting

| Symptom | Cause / fix |
|---------|-------------|
| `target.path … is not a git repo or start_ref … is invalid` | `git init` the target and commit, or fix `start_ref`. |
| `stopped: no_baseline` | The evaluator failed on the start commit. Run it by hand: `uv run python /target/evaluate.py` and fix it until it prints metrics with `correctness: 1.0`. |
| Run hangs after `[baseline]` | The OpenCode session is slow (common on free models). Wait, or switch to a faster/authenticated model, or lower `request_timeout_seconds`/iterations. |
| Many `[rejected] reason=mutation_failed detail=request_error` | Transient model/network errors. Add more `opencode.models` for fallback, or retry. |
| Many `reason=no_changes` | The agent isn't editing. Improve the prompt template; confirm the model can use tools. |
| `reason=protected_paths` / `checksum_mismatch` | The agent edited tests/evaluator. Expected if it's trying to cheat; otherwise check your `protected_paths`. |
| `reason=oversized` | The change exceeded the diff limits; raise `max_diff_lines`/`max_files_changed` or tighten the prompt to "one focused change". |
| `reason=unstable_metric` | A big improvement didn't reproduce across re-runs (flaky/gamed). If your metric is legitimately noisy, raise `revalidation_tolerance`. |
| `opencode` not found | Install OpenCode and ensure it's on PATH. |
| Provider auth errors | `opencode auth`; use a `provider/model` you've authenticated (free `opencode/*` zen models need no key). |
| Docker sandbox errors | `docker info` (daemon up?); ensure `image` has your evaluator's dependencies. |

---

## 13. Stopping and cleaning up

If you abandon a run, use the emergency-stop script. It kills only
`ocevolve run` and `opencode serve` — **never your interactive `opencode`** —
and removes scratch worktrees/run dirs:

```bash
scripts/kill_runs.sh            # confirm, then kill + clean
scripts/kill_runs.sh -y         # no prompt
scripts/kill_runs.sh -n         # dry run (preview)
scripts/kill_runs.sh -y /path/to/target-repo   # also prune that repo's stale worktrees
```

To fully reset a target after a run, remove the evolve refs/branch and run
artifacts:

```bash
rm -rf /path/to/target/.git /path/to/run/checkpoints   # or delete the target copy
```

---

## 14. Cost & timing expectations

- Execution is **serial by design**: one OpenCode session at a time. Wall-clock
  time ≈ (iterations × per-session time) + evaluation time. Search *quality* does
  not depend on parallelism.
- The dominant cost is the agentic session (model time/tokens), not evaluation.
- Use `goal.target_value` and a modest `max_iterations` to bound cost; the engine
  stops early when the goal is met.
