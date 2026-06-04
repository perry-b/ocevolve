# Evolutionary Code Optimizer — Design Spec

An OpenEvolve-style code-evolution engine where the **mutation operator is an
agentic OpenCode session** that edits the entire target project, rather than a
single-file diff completion.

> This document is the decision record for the build. Read it fully before
> writing code.

---

## 1. Goal

Given a target project that exposes a test/evaluation function, repeatedly mutate
the **whole project** to optimize a goal metric, maintaining diverse populations,
until a compute budget or the goal is reached. Each iteration: run + test the
project, feed the result bundle plus a user-editable prompt into OpenCode, let it
improve the code for goal X, capture the result, score it, repeat.

The novelty vs. OpenEvolve: mutation is an agent that can edit multiple files,
configs, and dependencies, call tools/skills/MCP, and self-verify — not a single
LLM completion emitting SEARCH/REPLACE blocks.

## 2. Core reframe: genome = whole-project snapshot = git commit

- OpenEvolve's genome is one file / marked `EVOLVE-BLOCK`s. Ours is the entire
  project directory.
- Represent each candidate as a **git commit**. Lineage = the commit DAG. A
  commit's parent pointer is the genome it was mutated from.
- The program database stores **commit hashes + metrics + feature coordinates**,
  not source strings.

## 3. Keep vs. replace vs. delete (relative to OpenEvolve)

**Keep** (fork and reuse where practical):
- MAP-Elites quality-diversity grid; feature dimensions derived from evaluator
  metrics (e.g. runtime, memory, code size, complexity, files-touched).
- Island-based populations + periodic migration (ring topology).
- Prompt sampler with the inspiration-vs-performance split (a few top performers
  plus a few diverse outliers as context for the next mutation).
- Artifacts / execution-feedback loop (errors, stack traces, profiling, parent
  diff fed into the next prompt).
- Checkpointing and resume.
- Cascade evaluation (cheap stages gate expensive ones) — optional.

**Replace**:
- `LLMEnsemble.generate` (diff or full rewrite) → the **OpenCode mutation
  operator** (agentic session against an isolated worktree).

**Delete**:
- `ProcessPoolExecutor` / `process_parallel.py` machinery (the `db_snapshot` +
  central-`add()` reconciliation). Not needed under serial execution.

## 4. Execution model — serialized

- Exactly **one OpenCode session (one "tree") runs at a time**; others wait in
  line.
- Implement as a work queue with a worker-pool size of 1 (`max_concurrent = 1`).
  That single number is the only knob to parallelize later.
- Islands are a **database/structure** concept; concurrency is a **scheduler**
  concept — keep them fully decoupled. Serializing costs wall-clock throughput,
  **not** diversity or search quality (diversity comes from islands + MAP-Elites +
  inspiration sampling + migration, none of which need parallelism).
- Scheduling: **round-robin one iteration per island** (`island = i %
  num_islands`). Do NOT batch many iterations on one island before rotating —
  it over-exploits one tree and starves the others between migrations.
- Per-iteration loop: sample parent (+ inspirations) → materialize worktree →
  OpenCode mutate → commit child → evaluate → insert into DB (MAP-Elites binning)
  → migrate every N iterations → checkpoint → check stop condition.

## 5. OpenCode integration

- Headless server: `opencode serve --hostname 0.0.0.0 --port <p>` exposes an
  HTTP server with an OpenAPI 3.1 spec at `/doc`, health at `/global/health`, and
  optional HTTP basic auth via `OPENCODE_SERVER_PASSWORD`.
- Drive it via the official TS/JS SDK (`@opencode-ai/sdk`,
  `createOpencodeClient({ baseUrl })`) or raw HTTP from Python. Core calls:
  create a session, then send a prompt with parts `[{ type: 'text', text }]`.
- **Isolation:** start one short-lived server bound to the candidate's worktree
  (cwd = worktree) per mutation. Serial execution makes this trivial — one
  server, one port, one sandbox alive at a time. Tear it down after each mutation.
- **Model fallback / ensemble:** vary the model per session (OpenCode provider
  config or per-request); on a failed/empty session, retry with a different
  model. This replicates OpenEvolve's weighted ensemble + fallback.
- **Confirm exact endpoint and field names against your installed version's
  `/doc`** — the API surface moves between releases.
- **Constrain the agent:** instruct it to make ONE focused change per mutation,
  no unrelated refactors; reject children whose diff exceeds a size threshold. An
  unconstrained agent rewriting half the project destroys lineage and the
  evolutionary signal — every child becomes a random restart.

## 6. Git model (final)

The commit DAG **is** the evolution tree. **A commit per step, never a branch per
step.**

**Two ref namespaces:**
- **Visible (`refs/heads/`):** only the user's starting branch (READ-ONLY, never
  written) plus ONE result branch (`evolve/result`) created at the end. The
  visible branch list does not change during a run.
- **Hidden (`refs/evolve/...`):** every candidate kept alive at
  `refs/evolve/candidates/<iter>-<island>-<shorthash>`; per-island champions at
  `refs/evolve/islands/<k>`; running global best at `refs/evolve/best`. Invisible
  to `git branch`, walkable via `git log --all` and plumbing, safe from GC.

**Per-iteration git ops:**
```bash
git worktree add --detach "$TMP" "$PARENT"     # detached HEAD — no branch
#   ... OpenCode session mutates $TMP ...
git -C "$TMP" add -A
git -C "$TMP" commit -m "evolve: iter $N island $K" \
    -m "Evolve-Parent: $PARENT" -m "Evolve-Island: $K" \
    -m "Evolve-Iteration: $N" -m "Evolve-Model: $MODEL"
CHILD=$(git -C "$TMP" rev-parse HEAD)
git update-ref "refs/evolve/candidates/$N-$K-${CHILD:0:8}" "$CHILD"
git worktree remove "$TMP"
# if CHILD beats island K's champion: git update-ref refs/evolve/islands/$K $CHILD
```
- Worktrees share ONE object store → hundreds of full snapshots cost almost
  nothing (git dedupes unchanged blobs/trees).

**Metadata:** the DB is the source of truth (metrics, feature coords, cell
occupancy, keyed by commit hash). Optionally mirror metrics into
`refs/notes/evolve`. Static lineage facts go in commit-message trailers.

**Migration is a pure DB op:** the elite commit already exists; "migrating" it to
another island just lists its hash in that island's population. No merge,
cherry-pick, or new commit. No crossover — each child has exactly one git parent;
inspirations influence *content* via the prompt and are recorded as metadata, not
as commit parents.

**Finalization — deliverable = squash + archive:**
```bash
# squashed, PR-ready result branch
NEW=$(git commit-tree "$WINNER^{tree}" -p "$START" \
      -m "evolve: <goal> | <start_metric> -> <final_metric> over N iters" \
      -m "Evolve-Lineage: $WINNER")
git branch evolve/result "$NEW"
```
One commit whose parent is the original start and whose tree is the winner's exact
tree → its diff against the starting branch is the net optimization, with zero
intermediate agent noise. The `Evolve-Lineage` trailer is a breadcrumb back to the
real winning commit, whose full ancestry stays alive under `refs/evolve/*` as the
archive.

**Remote hygiene:** push only `evolve/result` to origin by default; keep
`refs/evolve/*` local unless explicitly publishing, so origin never accumulates
hundreds of refs.

## 7. Anti-cheat / evaluator isolation (critical)

We evolve *against* a metric and the agent can run code, so it will try to game
the metric (edit/delete tests, hardcode expected outputs, no-op the slow path) if
allowed.
- Keep the test harness + metric computation **outside the agent's writable
  tree** — run them from a clean checkout of the harness, or checksum protected
  paths.
- **Gate before scoring:** `git diff <start> <child> -- <protected_test_paths>`
  returning anything nonempty → reject the candidate.
- Treat too-good-to-be-true metric jumps as cheating signals and validate them.
- Sandbox both the agent and the evaluator (container / microVM — e.g. E2B or
  Docker) for unattended runs.

## 8. Config philosophy

Do NOT copy OpenEvolve's defaults (`num_islands: 5`, `population_size: 500`,
`iterations: 1000`) — those assume cheap single-completion mutations. Agentic
OpenCode mutations are orders of magnitude more expensive and slower, so lean
toward **fewer islands, smaller populations, far fewer iterations, more compute
per node**. Make goal-met early stopping a first-class stop condition.

## 9. Language / structure decision

**Recommended: Python fork-and-swap.** Fork OpenEvolve, reuse its
`ProgramDatabase` (MAP-Elites + islands + migration + checkpointing) nearly
verbatim, swap only `LLMEnsemble.generate` for the OpenCode HTTP mutation
operator, and add the git layer + serial controller + anti-cheat wrapper. (A
TypeScript build gets OpenCode's first-class SDK but means reimplementing the
MAP-Elites/island database.)

## 10. Suggested build order (milestones)

1. **Scaffold:** repo + config schema (pydantic/yaml) + an example target project
   with a trivial `evaluate()` returning a metrics dict.
2. **Git layer:** worktree create/commit/ref/remove; ref namespacing; finalize/
   squash; protected-path tamper check. Unit-test in isolation first.
3. **OpenCode operator:** start/stop a server per worktree, create session, send
   prompt, capture the commit; model-fallback wrapper. Smoke-test against the
   example project.
4. **Program DB adapter:** fork/import OpenEvolve's database keyed by commit hash;
   MAP-Elites binning from evaluator metrics; island migration.
5. **Serial controller:** the round-robin loop, prompt assembly (user-editable
   template + results bundle + inspirations), checkpoint/resume, goal/iteration
   stop.
6. **Anti-cheat + sandbox integration.**
7. **End-to-end run** on the example project, then a real target.

## 11. External references

- OpenCode server & SDK: `https://opencode.ai/docs/server`, npm
  `@opencode-ai/sdk`.
- OpenEvolve: `https://github.com/algorithmicsuperintelligence/openevolve`
  (MAP-Elites in `openevolve/database.py`, controller in `controller.py`, the
  parallel machinery to delete in `process_parallel.py`).
