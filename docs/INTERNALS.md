# ocevolve — Internals & Technical Reference

> Supporting technical documentation for [ARCHITECTURE.md](ARCHITECTURE.md).
> This is the module-by-module reference: public APIs, data structures, the git
> ref layout, the database adapter and vendored OpenEvolve mapping, the event
> schema, the rejection taxonomy, and the configuration field reference.

Package layout (`src/ocevolve/`):

```
__init__.py        __version__
__main__.py        `python -m ocevolve` → cli.main()
cli.py             argparse CLI: validate, run
config.py          pydantic config models + load_config()
git_ops.py         git plumbing: worktrees, commits, refs, protected-path checks, squash
opencode_op.py     OpenCode server lifecycle + HTTP client + mutation w/ model fallback
database.py        adapter: Config→DatabaseConfig, Candidate→Program, EvolutionDatabase facade
evaluator.py       run the target's scoring command, parse metrics JSON
prompts.py         assemble the mutation prompt from the template
sandbox.py         Sandbox protocol + NoSandbox + DockerSandbox + build_sandbox
controller.py      EvolutionController: the serial loop, gates, stop conditions, finalize
_vendor/openevolve/ minimal vendored OpenEvolve ProgramDatabase (Apache-2.0)
```

---

## 1. `config.py` — configuration schema

All config is a pydantic v2 model tree loaded from YAML by
`load_config(path) -> Config`. The full field reference:

### `Config` (top level)

| Field | Type | Default | Notes |
|-------|------|---------|-------|
| `target` | `TargetConfig` | required | |
| `goal` | `GoalConfig` | required | |
| `budget` | `BudgetConfig` | defaults | |
| `islands` | `IslandsConfig` | defaults | |
| `map_elites` | `MapElitesConfig` | required | |
| `mutation` | `MutationConfig` | required | |
| `opencode` | `OpenCodeConfig` | required | |
| `evaluator` | `EvaluatorConfig` | required | |
| `checkpoint` | `CheckpointConfig` | required | |
| `sandbox` | `SandboxConfig` | defaults | |
| `anti_cheat` | `AntiCheatConfig` | defaults | |

### `TargetConfig`
| Field | Type | Default | Notes |
|-------|------|---------|-------|
| `path` | `Path` | required | The target git repository root |
| `start_ref` | `str` | `"HEAD"` | The read-only starting commit/branch |
| `protected_paths` | `list[str]` | `[]` | Gitignore-style globs the agent must not modify |

### `GoalConfig`
| Field | Type | Default | Notes |
|-------|------|---------|-------|
| `metric` | `str` | required | Key in the evaluator's output |
| `direction` | `"minimize" \| "maximize"` | required | |
| `target_value` | `float \| None` | `None` | Early-stop threshold; `None` disables goal stop |

### `BudgetConfig`
| Field | Type | Default | Notes |
|-------|------|---------|-------|
| `max_iterations` | `int` | `50` | Mutation iterations (excludes the baseline) |
| `max_wall_seconds` | `int \| None` | `None` | Optional wall-clock cap |

### `IslandsConfig`
| Field | Type | Default | Constraint |
|-------|------|---------|-----------|
| `count` | `int` | `3` | ≥ 1 |
| `population_size` | `int` | `20` | ≥ 1 (per island) |
| `migration_interval` | `int` | `10` | ≥ 1 (generations) |
| `migration_rate` | `float` | `0.1` | 0–1 |

### `MapElitesConfig` / `FeatureDim`
`features: list[FeatureDim]` (≥ 1). Each `FeatureDim`:
| Field | Type | Default | Constraint |
|-------|------|---------|-----------|
| `metric` | `str` | required | Must be a metric the evaluator emits |
| `bins` | `int` | required | ≥ 2 |
| `min` / `max` | `float \| None` | `None` | **Advisory only** — OpenEvolve auto-scales from observed values; only `bins` is forwarded |

### `MutationConfig` / `InspirationConfig`
| Field | Type | Default | Constraint |
|-------|------|---------|-----------|
| `max_diff_lines` | `int` | `200` | ≥ 1; oversized children rejected |
| `max_files_changed` | `int` | `5` | ≥ 1 |
| `prompt_template_path` | `Path` | required | The user-editable template |
| `inspirations.top_performers` | `int` | `2` | ≥ 0 |
| `inspirations.diverse_outliers` | `int` | `2` | ≥ 0 |

The number of inspirations requested from the DB is
`top_performers + diverse_outliers`.

### `OpenCodeConfig` / `ModelChoice`
| Field | Type | Default | Constraint |
|-------|------|---------|-----------|
| `host` | `str` | `"127.0.0.1"` | |
| `port` | `int` | `4096` | 1–65535; **note:** the controller's default operator passes `port=None` so a *free* port is chosen per mutation — this field is a documented default, not a hard binding |
| `request_timeout_seconds` | `int` | `600` | ≥ 1; the synchronous prompt timeout |
| `models` | `list[ModelChoice]` | required (≥ 1) | Tried in order with fallback |
| `ModelChoice.provider` | `str` | required | OpenCode provider id (e.g. `opencode`, `anthropic`) |
| `ModelChoice.name` | `str` | required | Model id |
| `ModelChoice.weight` | `float` | `1.0` | > 0 (reserved for weighted selection) |

### `EvaluatorConfig`
| Field | Type | Default | Notes |
|-------|------|---------|-------|
| `command` | `list[str]` | required (≥ 1) | argv, e.g. `["python", "evaluate.py"]` |
| `cwd_relative_to_target` | `str` | `"."` | Working dir within the worktree |
| `timeout_seconds` | `int` | `300` | ≥ 1 |
| `output` | `"stdout_json" \| "file"` | `"stdout_json"` | Where metrics are read from |
| `output_path` | `Path \| None` | `None` | Required iff `output == "file"` (validated) |

### `CheckpointConfig`
| Field | Type | Default | |
|-------|------|---------|--|
| `dir` | `Path` | required | Database checkpoint directory |
| `interval` | `int` | `5` (≥ 1) | Save every N iterations |

### `SandboxConfig`
| Field | Type | Default | Notes |
|-------|------|---------|-------|
| `enabled` | `bool` | `False` | |
| `kind` | `"none" \| "docker" \| "e2b"` | `"none"` | `e2b` not yet implemented |
| `image` | `str \| None` | `None` | Required for `docker` |
| `network` | `str` | `"none"` | Passed to `docker run --network` |
| `memory` | `str \| None` | `None` | e.g. `"512m"` |
| `cpus` | `float \| None` | `None` | e.g. `1.0` |

### `AntiCheatConfig`
| Field | Type | Default | Constraint |
|-------|------|---------|-----------|
| `clean_harness` | `bool` | `True` | Restore protected paths from start before scoring |
| `verify_checksums` | `bool` | `True` | Blob-hash the protected fileset vs start |
| `revalidate_suspicious` | `bool` | `True` | Re-run the evaluator on big jumps |
| `suspicious_factor` | `float` | `10.0` | > 1; improvement ratio that triggers re-validation |
| `revalidation_runs` | `int` | `2` | ≥ 1; extra re-runs |
| `revalidation_tolerance` | `float` | `0.25` | ≥ 0; allowed relative spread |

Cross-field validators: `output == "file"` ⇒ `output_path` set; `models` and
`map_elites.features` non-empty; the top-level YAML must be a mapping.

---

## 2. `git_ops.py` — the git layer

A thin, typed wrapper over `git` subprocess calls. No GitPython. Engine commits
use a fixed identity injected per-command (`-c user.name=ocevolve
-c user.email=ocevolve@local`); the user's git config is never touched.

### Ref namespaces

```
refs/heads/<start>                      the user's starting branch — READ-ONLY, never written
refs/evolve/candidates/<i>-<k>-<sha8>   every kept candidate (iteration i, island k)
refs/evolve/islands/<k>                  island k's champion
refs/evolve/best                         running global best
evolve/result                            the single visible deliverable (created at finalize)
```

`refs/evolve/*` are invisible to `git branch` but walkable via `git log --all`
and plumbing, and safe from GC. Helpers: `candidate_ref(i, k, sha)`,
`island_ref(k)`, constants `REF_BEST`, `RESULT_BRANCH`.

### Commit-message trailers

Each candidate commit carries static lineage facts as trailers:
`Evolve-Parent`, `Evolve-Island`, `Evolve-Iteration`, `Evolve-Model`. The squash
commit carries `Evolve-Lineage` (the real winning commit SHA).

### Functions

| Function | Purpose |
|----------|---------|
| `rev_parse(repo, ref) -> str` | Resolve a ref to a 40-char SHA |
| `worktree_add(repo, dest, parent_ref)` | `git worktree add --detach` (no branch); `dest` must not pre-exist |
| `worktree_remove(repo, dest, force=True)` | Remove a linked worktree |
| `commit_worktree(worktree, *, subject, trailers, allow_empty=False, exclude_globs=DEFAULT_COMMIT_EXCLUDES) -> str` | Stage (`git add -A` minus excludes) + commit; returns child SHA; raises `NothingToCommitError` if empty |
| `update_ref` / `delete_ref` / `list_refs(prefix)` | Manage refs under a prefix |
| `protected_paths_touched(repo, start, child, patterns) -> list[str]` | `git diff --name-only start child -- patterns`; nonempty ⇒ reject |
| `protected_paths_digest(repo, ref, patterns) -> {path: blob_sha}` | Content hashes via `git diff --raw` vs the empty tree |
| `protected_paths_match(repo, ref_a, ref_b, patterns) -> bool` | Digest equality |
| `restore_paths(worktree, from_ref, patterns)` | `git checkout from_ref -- :(glob)<pattern>…` to rebuild a pristine harness |
| `is_dirty(path) -> bool` | `git status --porcelain` non-empty (used to detect a no-change mutation) |
| `diff_stats(repo, parent, child) -> DiffStats` | `files_changed`, `lines_added`, `lines_removed`, `lines_total` |
| `finalize_squash(repo, *, winner_sha, start_ref, subject, lineage_sha=None, result_branch_name="evolve/result", force=False) -> str` | `git commit-tree <winner>^{tree} -p <start>` → result branch |

**`DEFAULT_COMMIT_EXCLUDES`** (never enter a genome): `**/__pycache__/**`,
`**/*.py[cod]`, `**/.pytest_cache/**`, `**/.mypy_cache/**`, `**/.ruff_cache/**`,
`**/.DS_Store`.

### Pathspec glob gotchas (important)

Git subcommands disagree on glob semantics for patterns like `tests/**`:

- `git add` and `git checkout` **support** `:(exclude,glob)` / `:(glob)` magic —
  used by `commit_worktree` (excludes) and `restore_paths`. The `,glob` magic is
  **required** for `**/` to match files at the repository root.
- `git ls-tree` does **not** support `:(glob)` magic at all — which is why
  `protected_paths_digest` computes hashes via `git diff --raw` against the empty
  tree instead, reusing the *same* pathspec engine as the diff-based gate.

---

## 3. `opencode_op.py` — the mutation operator

Drives a headless [OpenCode](https://opencode.ai) server over HTTP. Pure stdlib
(`urllib`); no `httpx`/`requests`. Verified against OpenCode 1.2.27
(`/doc` reports api version 0.0.3). Endpoint/field names move between releases —
confirm against your installed `/doc` if you upgrade.

### Server lifecycle — `OpenCodeServer` (context manager)

`OpenCodeServer(cwd, *, host, port=None, password=None, binary="opencode",
startup_timeout=60, request_timeout=600, env=None)`

- On `__enter__`: picks a free TCP port (if `port` is None), launches
  `opencode serve --port P --hostname H` with `cwd = worktree`, captures
  stdout/stderr to a temp `.oclog`, then polls `/global/health` until healthy or
  `startup_timeout` (raising `ServerStartError` with a log tail on failure or
  early exit).
- Exposes `.client` (an `OpenCodeClient`) and `.base_url`.
- On `__exit__`: SIGTERM the process, wait, SIGKILL if needed; delete the log.

The server operates on whatever project lives at its launch `cwd` — that is how
a server is bound to a specific candidate worktree. Serial execution makes "one
server, one port, one sandbox alive at a time" trivial.

### HTTP client — `OpenCodeClient`

| Method | Endpoint |
|--------|----------|
| `health()` | `GET /global/health` |
| `providers()` / `connected_providers()` | `GET /provider` (`.connected` lists authenticated providers) |
| `create_session(title)` | `POST /session` → session id (`ses_…`) |
| `prompt(session_id, text, provider, model, *, system, agent, timeout)` | `POST /session/{id}/message` (synchronous) → `{info, parts}` |

A prompt's `info.error` being null indicates success; assistant errors carry a
discriminator in `error.name` (e.g. `ProviderAuthError`, `MessageAbortedError`).

### Mutation with model fallback

`mutate_with_client(client, worktree, prompt_text, models, *, system, agent,
prompt_timeout, require_changes=True, check_dirty=git_ops.is_dirty,
session_title) -> MutationResult`

The fallback algorithm — tries each model in order, falling back on:

```
for model in models:
    create session; send prompt
    if transport error (OpenCodeError)        → record "request_error", next model
    if assistant error (info.error)           → record <error.name>, next model
    if require_changes and worktree is clean   → record "no_changes", next model
    else → SUCCESS (return MutationResult)
return failure (error_kind = last attempt's kind, or "all_models_failed")
```

`run_mutation(worktree, prompt_text, models, …)` wraps this with the full server
lifecycle (start → mutate → tear down). It is the controller's default operator.

### Data structures

- **`MutationResult`** — `success: bool`, `provider`, `model`, `session_id`,
  `text`, `cost`, `tokens_total`, `error_kind`, `error_detail`,
  `attempts: list[Attempt]`.
- **`Attempt`** — `provider`, `model`, `error_kind`, `detail` (the per-model
  failure trail).
- **`ModelLike`** — a structural protocol (`.provider`, `.name`); `ModelChoice`
  from config satisfies it.

---

## 4. `evaluator.py` — scoring

`run_evaluator(eval_cfg, workdir, sandbox=None) -> EvalResult`

Runs `eval_cfg.command` (via the `Sandbox`, default `NoSandbox`) with the
working directory `workdir / eval_cfg.cwd_relative_to_target`, then parses
metrics:

- `output == "stdout_json"`: the **last non-empty line** of stdout is parsed as
  a JSON object.
- `output == "file"`: `output_path` (relative to cwd) is read as JSON.

Only numeric values are kept; booleans are dropped (so `correctness: true` would
be ignored — emit `1.0`). 

**`EvalResult`** — `ok: bool`, `metrics: dict[str, float]`, `returncode`,
`stdout`, `stderr`, `error`. `ok` is `True` only when numeric metrics were
parsed. A nonzero exit code is **not** itself a failure: many evaluators exit
nonzero on correctness failure while still emitting metrics; the controller wants
that data. `ok` becomes `False` on timeout, an unrunnable command, unparseable
output, or no numeric metrics.

---

## 5. Database adapter & vendored OpenEvolve

### 5.1 Vendored subset

`src/ocevolve/_vendor/openevolve/` is a minimal, Apache-2.0 vendored copy of
OpenEvolve 0.2.27 (see its `NOTICE`/`LICENSE`):

| File | Relationship to upstream |
|------|---------------------------|
| `database.py` | Verbatim (2563 lines); only intra-package imports rewritten to relative |
| `config.py` | Trimmed to just `DatabaseConfig` (drops `dacite`/`yaml` coupling) |
| `utils/code_utils.py`, `utils/metrics_utils.py` | Verbatim |
| `novelty_judge.py` | Verbatim (two prompt strings; only used on the LLM-novelty path, never enabled) |
| `embedding.py` | **Stub** — upstream imports `openai` at load and provides an `EmbeddingClient`; ocevolve never enables embeddings, but `ProgramDatabase.__init__` imports the name unconditionally, so the stub satisfies the import without the dependency |

The only runtime dependency this adds is **numpy**. The heavy LLM/embedding/
novelty paths stay dormant because the relevant config (`embedding_model`,
`novelty_llm`) is left unset.

### 5.2 Config mapping — `build_database_config(cfg) -> DatabaseConfig`

| ocevolve config | → DatabaseConfig | Notes |
|-----------------|------------------|-------|
| `islands.count` | `num_islands` | |
| `islands.count × islands.population_size` | `population_size` | OE's population cap is global |
| `islands.population_size` | `archive_size` | |
| `islands.migration_interval` | `migration_interval` | |
| `islands.migration_rate` | `migration_rate` | |
| `[f.metric for f in map_elites.features]` | `feature_dimensions` | Evaluator metric names |
| `{f.metric: f.bins}` | `feature_bins` | Per-dimension bin counts |
| — | `diversity_metric = "feature_based"` | Disables code-edit-distance diversity |
| — | `embedding_model = None`, `novelty_llm = None` | Keeps LLM/embedding paths dormant |

### 5.3 The genome-SHA invariant

- `Candidate` (our type): `commit`, `metrics`, `island`, `iteration`,
  `parent_commit`, `model`, `metadata`.
- `to_program(candidate) -> Program` stores the commit SHA in **both** `Program.id`
  and `Program.code`, with lineage in `Program.metadata` (`island`, `model`, …).
- **Migration caveat:** OpenEvolve's `migrate_programs` clones an elite into an
  adjacent island as a *new* `Program` with `id = uuid4()` but `code = <original
  commit SHA>`. Therefore **`program.code` is the only reliable genome commit
  hash**; `program.id` may be a UUID. The controller keys all git operations off
  `.code`, and `finalize_squash` uses `best.code`.

### 5.4 Facade — `EvolutionDatabase`

A thin typed wrapper exposing exactly what the controller needs:

| Method | Purpose |
|--------|---------|
| `add(candidate) -> str` | Insert; bins into the candidate's island; returns commit |
| `get(commit) -> Program \| None` | Lookup by id (originals only; migrants are UUID-keyed) |
| `sample(num_inspirations) -> (parent, [inspirations])` | Parent + inspiration sampling |
| `best(metric=None) -> Program \| None` | Global best by fitness |
| `set_current_island` / `next_island` / `increment_island_generation` | Round-robin + generation bookkeeping |
| `should_migrate()` / `migrate()` | Ring migration trigger/exec |
| `island_populations() -> list[set[str]]` | Commit ids per island |
| `occupied_cells() -> int` | Total occupied MAP-Elites cells across islands |
| `save(path, iteration)` / `load(path)` | Checkpoint to / restore from disk |

`combined_score(metrics, goal)` computes fitness from the goal (see
[ARCHITECTURE.md §6](ARCHITECTURE.md#6-fitness-and-the-combined_score-contract)).
The checkpoint format is OpenEvolve's: per-program JSON files plus metadata under
`checkpoint.dir`.

---

## 6. `prompts.py` — prompt assembly

`assemble_prompt(template, goal, parent_metrics, inspirations, artifacts) -> str`

Fills four literal slots in the template by **plain string replacement** (not
`str.format`), so braces inside template prose or code examples are preserved:

| Slot | Filled with |
|------|-------------|
| `{goal}` | `"<direction> <metric> (target <value>)"` |
| `{parent_metrics}` | JSON of the parent's metrics |
| `{inspirations}` | one `- <commit8>: <metrics>` line per inspiration (`(none)` if empty) |
| `{artifacts}` | execution feedback (stderr/stdout tail) from the parent's eval (`(none)` if empty) |

Inspiration lines use `program.code[:8]` (the genome SHA), respecting the
genome-SHA invariant. The default template ships at `prompts/default.md`.

---

## 7. `sandbox.py` — execution isolation

`Sandbox` is a protocol with one method:

```
exec(command, *, mount_root, rel_workdir=".", timeout=None, env=None) -> ExecResult
```

`ExecResult` — `returncode`, `stdout`, `stderr`, `timed_out`, `error`.

- **`NoSandbox`** — `subprocess.run` in `mount_root / rel_workdir`.
- **`DockerSandbox(image, *, network="none", memory=None, cpus=None,
  docker_bin="docker", extra_args=())`** — builds:
  ```
  docker run --rm --network <network> -v <mount_root>:/work -w <container_wd> \
        [--memory M] [--cpus C] [-e K=V …] <extra_args> <image> <command…>
  ```
  where `container_wd` is `/work` (or `/work/<rel_workdir>`). `build_argv(...)`
  is separated out and unit-tested. The inner timeout is padded (+15s) so
  container teardown is not counted as a timeout.
- **`build_sandbox(cfg) -> Sandbox`** — `NoSandbox` when disabled/`none`,
  `DockerSandbox` for `docker` (requires `image`), `NotImplementedError` for
  `e2b`.
- **`docker_available(docker_bin="docker") -> bool`** — `which` + `docker info`;
  used to gate live tests.

---

## 8. `controller.py` — the orchestrator

### `RunResult`
`start_commit`, `best_commit`, `best_metrics`, `iterations_run`, `accepted`,
`stopped_reason`, `result_branch`, `result_commit`, `rejections: dict[str,int]`.

### `EvolutionController(cfg, *, mutate_fn=None, evaluate_fn=None, on_event=None)`
- `mutate_fn: (worktree, prompt_text, models) -> MutationResult` — defaults to a
  closure over `run_mutation`. **Injectable** (tests pass a fake mutator).
- `evaluate_fn: (workdir) -> EvalResult` — defaults to `run_evaluator` with a
  sandbox built from config. **Injectable**.
- `on_event: (dict) -> None` — receives every event (also logged).

`run()` → `prepare` → `loop` → `finalize`, returning a `RunResult`. The loop
body lives in `_mutate_and_commit`, which returns the accepted `Candidate` or
`None` on rejection and always removes its worktree in a `finally`.

### Event schema (passed to `on_event` and logged)

| `event` | Fields | When |
|---------|--------|------|
| `baseline` | `commit`, `metrics` | Baseline scored & seeded |
| `baseline_failed` | `commit`, `error` | Baseline could not be scored |
| `accepted` | `iteration`, `island`, `commit`, `parent`, `metrics`, `model` | Child inserted into the DB |
| `rejected` | `iteration`, `island`, `reason`, `detail` | Child rejected by a gate |
| `migrated` | `iteration` | Ring migration ran |
| `checkpoint` | `iteration` | DB saved |
| `finalized` | `commit`, `result_commit` | `evolve/result` created |

### Rejection taxonomy (`reason` on `rejected`, tallied in `RunResult.rejections`)

| reason | Meaning |
|--------|---------|
| `mutation_failed` | The operator returned no successful session (all models failed / errored) |
| `no_changes` | The agent reported success but left the worktree unchanged |
| `protected_paths` | The child diffs one or more `protected_paths` vs start |
| `checksum_mismatch` | Protected-path blob hashes differ from start (independent of the diff gate) |
| `oversized` | Diff exceeds `max_diff_lines` or `max_files_changed` |
| `eval_failed` | The evaluator produced no usable metrics |
| `unstable_metric` | A suspicious improvement failed re-validation |

### Internal method map

| Method | Role |
|--------|------|
| `_prepare()` | Resolve start, score baseline, seed island 0, set refs |
| `_loop()` | Round-robin iterations; returns `(accepted, reason)` |
| `_sample(island)` | Parent + inspirations, or baseline if the island is empty |
| `_mutate_and_commit(i, island, parent, inspirations)` | One iteration's mutate→commit→gate→score→insert; returns `Candidate \| None` |
| `_evaluate_commit(sha)` / `_evaluate_child(sha)` | Score in a fresh checkout; restore protected paths from start when `clean_harness` |
| `_revalidate_if_suspicious(child, parent, ev)` | Suspicious-improvement re-validation |
| `_is_suspicious` / `_is_improvement` | Direction-aware comparisons |
| `_with_fitness(metrics)` | Inject `combined_score` if absent |
| `_goal_met()` | Compare best's goal metric to `target_value` |
| `_update_refs_after_add` / `_update_best_ref` | Maintain `refs/evolve/*` |
| `_finalize(accepted, reason)` | Squash the winner → `evolve/result` |

Worktrees are created at unique non-existent temp paths
(`<tmp>/ocevolve-<tag>-<uuid8>`; tags `it<N>` for mutation, `eval` for scoring)
so `git worktree add` can create them.

---

## 9. `cli.py` — command line

`python -m ocevolve …` or the `ocevolve` console script.

| Command | Behavior |
|---------|----------|
| `ocevolve validate --config FILE` | Load + validate the config; print a summary or pydantic errors (exit 1/2 on error) |
| `ocevolve run --config FILE [--quiet]` | Build an `EvolutionController` and run; stream one line per event (unless `--quiet`); print a final summary |

---

## 10. Testing

Tests live in `tests/` (plus the example's own `examples/*/tests/`). Note: there
are intentionally **no `__init__.py`** files in test directories — they break
pytest's collection across the two `tests/` trees.

| File | Covers |
|------|--------|
| `test_config.py` | Schema validation, defaults, cross-field rules |
| `test_git_ops.py` | Worktrees, trailers, refs, protected diff/digest/restore, diff stats, squash, exclude-globs |
| `test_opencode_op.py` | Offline: fake-client fallback logic; `OpenCodeClient` against a throwaway HTTP server |
| `test_opencode_live.py` | **Opt-in** (`OCEVOLVE_OPENCODE_SMOKE=1`): real OpenCode session |
| `test_database.py` | Config mapping, SHA-not-source, binning, islands, sampling, best, migration, save/load |
| `test_evaluator.py` | stdout/file parsing, timeout, nonzero exit, missing command |
| `test_prompts.py` | Slot filling, brace preservation |
| `test_sandbox.py` | `NoSandbox`, `DockerSandbox` argv, dispatch; **live docker** gated by daemon availability |
| `test_controller.py` | Full loop, goal/wall/iteration stops, all rejection gates, checkpoint, baseline abort, suspicious re-validation, real-evaluator speedup |
| `test_example_target.py` | The bundled example evaluator emits valid metrics |

Run the offline suite with `uv run pytest`. The live OpenCode test is gated by an
env var; the Docker tests self-gate on daemon availability.

---

## 11. Deferred / not yet implemented

- **Agent sandboxing** — only the *evaluator* is sandboxed today; running the
  OpenCode session itself inside a container is future work.
- **E2B backend** — reserved in `SandboxConfig.kind`; raises `NotImplementedError`.
- **Weighted model selection** — `ModelChoice.weight` exists but fallback is
  currently in declared order.
- **Cascade evaluation** — cheap-stage gating of expensive evaluation is possible
  via the evaluator contract but not built into the engine.
