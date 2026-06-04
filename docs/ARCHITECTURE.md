# ocevolve — Architecture

> The main conceptual document. For per-module APIs, the git ref layout, the
> event schema, and the rejection taxonomy see [INTERNALS.md](INTERNALS.md).
> To actually run it, see [USER_GUIDE.md](USER_GUIDE.md).

---

## 1. What ocevolve is

ocevolve is a **continual code-evolution engine**. Given a target software
project that can score itself, it repeatedly mutates the *entire project* to
optimize a goal metric, keeping a diverse population of candidate versions
alive, until a compute budget is spent or the goal is reached.

It is an OpenEvolve-style **quality-diversity** optimizer (MAP-Elites grid +
island populations + migration), with one defining difference:

> **The mutation operator is an agentic OpenCode session**, not a single LLM
> diff completion.

Where classic OpenEvolve asks one model to emit a SEARCH/REPLACE block against a
marked region of one file, ocevolve hands an entire project checkout to an
[OpenCode](https://opencode.ai) agent, which can read and edit any file, run
tools and tests, install dependencies, and self-verify, before committing one
focused improvement. The engine then scores that commit and feeds it back into
the evolutionary loop.

### Why this is different

- **Genome = the whole project, not a snippet.** A candidate can change code,
  configuration, build files, multiple modules at once — anything an agent with
  shell access can do.
- **The operator is autonomous.** It is not a one-shot completion; it is a tool-
  using session that can iterate internally before producing a result.
- **The search structure is unchanged.** Diversity and exploration still come
  from MAP-Elites + islands + inspiration sampling + migration — borrowed almost
  verbatim from OpenEvolve. Agentic mutation is a drop-in replacement for the
  "propose a child from a parent" step.

---

## 2. The five non-negotiable principles

Everything in the system follows from these (they are the project's hard
constraints, recorded in `DESIGN.md`):

1. **Genome = whole-project snapshot = a git commit.** The database stores
   commit hashes + metrics + feature coordinates, *never* source strings. The
   commit DAG *is* the evolution tree; a commit's parent pointer is the genome
   it was mutated from.

2. **Serial execution.** Exactly one OpenCode session runs at a time
   (`max_concurrent = 1`, a work queue with a worker pool of one). Islands are a
   *database/structure* concept; concurrency is a *scheduler* concept; the two
   are deliberately decoupled. Serializing costs wall-clock throughput, **not**
   search quality — diversity comes from the QD structure, none of which needs
   parallelism.

3. **A commit per step, never a branch per step.** The user's starting branch is
   **read-only** and is never written. Every candidate is kept alive under hidden
   `refs/evolve/*` refs (invisible to `git branch`). The only visible branch the
   engine ever creates is `evolve/result`, produced once at the very end.

4. **The evaluator is immutable and lives outside the agent's writable genome.**
   Before a child is scored, the engine rejects it if it touched any protected
   path; scoring then runs from a clean checkout with the protected harness
   restored to its pristine version.

5. **One focused change per mutation.** The agent is instructed to make a single
   improvement; oversized diffs are rejected. An unconstrained agent rewriting
   half the project would destroy lineage and the evolutionary signal — every
   child would become a random restart.

A sixth, pragmatic principle governs configuration: **do not copy OpenEvolve's
defaults.** Agentic mutations are orders of magnitude more expensive than single
completions, so ocevolve leans toward *few islands, small populations, far fewer
iterations, more compute per node*, and makes **goal-met early stopping** a
first-class stop condition.

---

## 3. The big picture

```
                          ┌─────────────────────────────────────────────┐
                          │            EvolutionController                │
                          │         (serial round-robin loop)             │
                          └─────────────────────────────────────────────┘
                                 │            ▲                  │
              sample parent      │            │ insert child     │ finalize
              (+inspirations)    ▼            │ (metrics+coords)  ▼
        ┌──────────────────────────┐   ┌──────────────────┐   ┌────────────────┐
        │   EvolutionDatabase      │   │  git layer        │   │  finalize:     │
        │  (vendored OpenEvolve     │   │  (git_ops.py)     │   │  commit-tree   │
        │   ProgramDatabase)        │   │                   │   │  → evolve/     │
        │  • MAP-Elites grid        │   │ • detached        │   │    result      │
        │  • islands + migration    │   │   worktree        │   └────────────────┘
        │  • inspiration sampling   │   │ • commit + refs   │
        │  keyed by COMMIT HASH     │   │ • protected gate  │
        └──────────────────────────┘   │ • diff stats      │
                                        └──────────────────┘
                                 │                       ▲
               materialize       ▼                       │ commit child
               worktree @ parent ┌──────────────────────────────┐
                                 │   OpenCode mutation operator   │
                                 │        (opencode_op.py)        │
                                 │  • boot `opencode serve`       │
                                 │    bound to the worktree       │
                                 │  • create session, send prompt │
                                 │  • model fallback on failure   │
                                 └──────────────────────────────┘
                                                 │ agent edits worktree
                                                 ▼
                                 ┌──────────────────────────────┐
                                 │     evaluator (evaluator.py)   │
                                 │   run via Sandbox (sandbox.py) │
                                 │   → metrics JSON               │
                                 └──────────────────────────────┘
```

The controller is the only stateful orchestrator. Each surrounding component is
a focused, independently testable unit:

| Component | Module | Responsibility |
|-----------|--------|----------------|
| Controller | `controller.py` | The serial round-robin loop; wiring; gates; stop conditions; finalize |
| Git layer | `git_ops.py` | Worktrees, commits, ref namespacing, protected-path checks, squash |
| Mutation operator | `opencode_op.py` | Start/stop an OpenCode server, run a session, model fallback |
| Program database | `database.py` (+ vendored OpenEvolve) | MAP-Elites + islands + migration + sampling, keyed by commit |
| Evaluator | `evaluator.py` | Run the target's scoring command, parse metrics JSON |
| Sandbox | `sandbox.py` | Isolate evaluator execution (host or Docker) |
| Prompt assembly | `prompts.py` | Fill the user-editable template with goal/metrics/inspirations |
| Config | `config.py` | Typed (pydantic) configuration + YAML loader |
| CLI | `cli.py` | `ocevolve validate` and `ocevolve run` |

---

## 4. The iteration lifecycle

A run has three phases: **prepare**, **loop**, **finalize**.

### 4.1 Prepare (once)

1. Resolve `target.start_ref` to a concrete commit SHA (`start_sha`). This
   requires the target to be a git repository; otherwise the run aborts with a
   clear error.
2. **Evaluate the baseline** — the start commit — in a fresh checkout. If the
   baseline cannot be scored, the run aborts (`stopped_reason = "no_baseline"`):
   you cannot measure improvement without a baseline.
3. Inject `combined_score` into the baseline metrics if the evaluator did not
   emit it (see §6).
4. Seed the baseline genome into **island 0** of the database.
5. Set the hidden refs: a candidate ref for the baseline and `refs/evolve/best`.

### 4.2 Loop (per iteration `i = 1 … max_iterations`)

The island is chosen by **round-robin**: `island = (i - 1) % num_islands`. One
iteration per island, never a batch — batching would over-exploit one island and
starve the others between migrations.

```
1. set current island = (i-1) % num_islands
2. SAMPLE a parent (+ inspirations) from that island
      • if the island has members: db.sample()  → parent + K inspirations
      • if the island is still empty: parent = baseline, no inspirations
3. MATERIALIZE a detached-HEAD worktree at the parent commit
4. ASSEMBLE the prompt (template + goal + parent metrics + inspirations + artifacts)
5. MUTATE: run an OpenCode session against the worktree (with model fallback)
      • on operator failure          → REJECT (mutation_failed)
      • if the worktree is unchanged → REJECT (no_changes)
6. COMMIT the child (lineage recorded in commit-message trailers)
7. GATE — anti-cheat & constraints, before scoring:
      • protected paths changed?     → REJECT (protected_paths)
      • protected checksum mismatch? → REJECT (checksum_mismatch)
      • diff too large?              → REJECT (oversized)
8. EVALUATE the child in a fresh "clean-harness" checkout
      • evaluator error / no metrics → REJECT (eval_failed)
9. RE-VALIDATE if the improvement over the parent is suspiciously large
      • inconsistent / unreproduced  → REJECT (unstable_metric)
10. INSERT the child into the database (MAP-Elites binning into the island)
11. UPDATE refs: candidate ref, island champion, global best
12. CHECK goal  → stop if met (stopped_reason = "goal")
13. MIGRATE every `migration_interval` generations (ring topology)
14. CHECKPOINT every `checkpoint.interval` iterations
15. CHECK wall-clock budget → stop if exceeded (stopped_reason = "wall")
```

Each worktree is created in a unique temp path and always removed in a `finally`
block, even on exceptions. The agent's worktree and the clean-harness evaluation
checkout are *separate* worktrees (see §7).

### 4.3 Finalize (once)

1. Take the global best program; its genome commit is `best.code`.
2. Point `refs/evolve/best` at it.
3. Produce the deliverable: a **squashed** commit whose tree is exactly the
   winner's tree and whose parent is the original start commit
   (`git commit-tree <winner>^{tree} -p <start>`), placed on the branch
   `evolve/result`. Its diff against the starting branch is the net optimization
   with zero intermediate agent noise. An `Evolve-Lineage` trailer links back to
   the real winning commit, whose full ancestry remains under `refs/evolve/*` as
   the archive.

---

## 5. Quality-diversity: MAP-Elites, islands, migration

ocevolve reuses OpenEvolve's `ProgramDatabase` essentially verbatim (vendored;
see [INTERNALS.md §5](INTERNALS.md#5-database-adapter--vendored-openevolve)).

**MAP-Elites grid.** The search space is partitioned into a grid whose axes are
*feature dimensions* — metric names from your evaluator (e.g. `runtime_ms`,
`code_size_bytes`). Each grid cell keeps only the best genome that falls into it.
This preserves *diversity*: a fast-but-large solution and a slow-but-tiny one
occupy different cells and both survive, instead of the population collapsing
onto one champion. Feature values are auto-scaled from observed running min/max,
so you only specify the number of bins per dimension.

**Islands.** The population is split into `count` independent sub-populations.
Genomes evolve within an island; the controller visits islands round-robin.
Islands maintain *separation* so different lineages can explore different
strategies.

**Migration.** Every `migration_interval` generations, top genomes are copied to
adjacent islands (ring topology). This shares good solutions without collapsing
island separation. Migration is a pure database operation — the elite commit
already exists; "migrating" it just registers it in another island's population
(implementation note: the vendored DB makes a *copy* with a fresh UUID id but the
same genome commit in its `code` field — see the invariant in §6).

**Inspiration sampling.** When proposing a child, the database returns a *parent*
plus a handful of *inspirations* — a mix of top performers and diverse outliers.
These are not crossover parents (each child has exactly one git parent); they
influence the *content* of the mutation via the prompt and are recorded as
metadata only.

There is **no crossover**. The genome is a commit with a single parent;
inspirations shape the prompt, not the lineage.

---

## 6. Fitness and the `combined_score` contract

The evaluator emits a JSON object of metrics. Two roles those metrics play:

- **Feature dimensions** — the metrics named in `map_elites.features`, used for
  MAP-Elites binning.
- **Fitness** — a single scalar, higher-is-better, used to rank genomes (best
  program, elite selection, migration). The vendored database uses a metric
  literally named `combined_score` as fitness when present.

ocevolve resolves fitness as follows: if the evaluator emits `combined_score`,
it is used directly; otherwise the controller injects one via
`database.combined_score(metrics, goal)`, defined as:

```
combined_score =  +value   if goal.direction == "maximize"
                  -value   if goal.direction == "minimize"      (value = metrics[goal.metric])
```

**Why evaluators should emit their own `combined_score`.** A naive
`-runtime_ms` fitness can be gamed: a *broken* solution that returns instantly
would have `runtime_ms ≈ 0` and therefore the best possible score. The bundled
examples emit a **correctness-gated** `combined_score` (`-runtime_ms` when the
output is correct, a large negative otherwise), so an incorrect-but-fast child
can never win. Goal-met checks still read the raw goal metric of the *best*
(correct) program, so early stopping remains meaningful.

### The genome-SHA invariant

> A program's **`code` field always holds the real genome commit SHA**. Its
> **`id` may be a UUID** for migration copies (the vendored migrator clones an
> elite with a fresh UUID id but copies the commit SHA into `code`).

The controller therefore keys *every* git operation — worktree materialization,
candidate refs, finalize — off `program.code`, never `program.id`. This is the
single most important internal invariant; see [INTERNALS.md §5.3](INTERNALS.md#53-the-genome-sha-invariant).

---

## 7. Anti-cheat (evaluator integrity)

Because the engine optimizes *against* a metric and the agent can run code, an
unconstrained agent will try to game the metric — editing or deleting tests,
hardcoding expected outputs, or no-op-ing the slow path. ocevolve layers four
defenses (all configurable under `anti_cheat`):

1. **Protected-path diff gate.** Before scoring, `git diff <start> <child>`
   restricted to `target.protected_paths` must be empty. Any change to the tests
   or evaluator rejects the child (`protected_paths`).

2. **Protected-path checksum.** Independently, the git *blob hashes* of the
   protected fileset at the child must equal those at start (`verify_checksums`).
   This is computed via `git diff --raw` against the empty tree, reusing the same
   pathspec engine as the gate, and catches tricks that might slip past a
   name-only diff. Mismatch → `checksum_mismatch`.

3. **Clean-harness evaluation.** Scoring never runs in the agent's working
   directory. The child commit is checked out into a *fresh* worktree, and the
   protected paths are restored to their pristine start versions
   (`clean_harness`). The metric is thus always computed with the original tests
   and evaluator, never the agent's copy, and free of any untracked junk the
   agent left behind.

4. **Suspicious-improvement re-validation.** If a child improves on its parent's
   goal metric by ≥ `suspicious_factor` (default 10×), the evaluator is re-run
   `revalidation_runs` more times. The child is rejected (`unstable_metric`) if
   the results are inconsistent (relative spread > `revalidation_tolerance`) or
   if the improvement does not reproduce on the worst-case re-run. This *confirms*
   legitimate large wins (a deterministic algorithmic speedup re-runs
   consistently) and *catches* flukes or nondeterministic gaming.

Bytecode and caches (`__pycache__`, `*.pyc`, `.pytest_cache`, …) are never
committed into a genome — they are excluded at staging time — so an agent running
tests during its session cannot accidentally trip the protected gate with a
stray `.pyc`, and the genome stays clean.

---

## 8. Sandboxing

The evaluator runs code the agent produced, so under unattended operation it can
be isolated. `sandbox.py` abstracts "run a command in a working directory" behind
a `Sandbox` protocol:

- **`NoSandbox`** (default) runs the evaluator directly on the host.
- **`DockerSandbox`** runs it inside `docker run --rm`, with the working tree
  bind-mounted at `/work` and `--network none` by default, so a malicious child
  cannot reach the host filesystem or the network during scoring. Memory/CPU
  limits are configurable.

Sandboxing the OpenCode **agent session** itself (as opposed to the evaluator) is
a larger, separate concern and is intentionally deferred; the current sandbox
covers the evaluator path. An `e2b` microVM backend is reserved in the config
schema but not yet implemented.

---

## 9. Where state lives

ocevolve keeps three kinds of state, deliberately separated:

| State | Lives in | Source of truth for |
|-------|----------|---------------------|
| Genome *content* (the actual code of every candidate) | The target repo's git object store, under `refs/evolve/*` | Reproducing any candidate's exact tree |
| Genome *metadata* (metrics, feature coordinates, island membership, lineage) | The `EvolutionDatabase` (in-memory; checkpointed to disk) | Selection, binning, sampling, migration, best |
| Static lineage facts (parent, island, iteration, model) | Commit-message trailers on each candidate commit | Human/forensic inspection of the DAG |

Worktrees share the target repo's single object store, so hundreds of full-
project snapshots cost almost nothing — git dedupes unchanged blobs and trees.
Checkpoints (the database state) are written to `checkpoint.dir` every
`checkpoint.interval` iterations and at the end of the run.

---

## 10. Stop conditions

A run ends for exactly one reason, reported as `RunResult.stopped_reason`:

| Reason | Trigger |
|--------|---------|
| `goal` | The best program's goal metric crossed `goal.target_value` (≤ for minimize, ≥ for maximize) |
| `iterations` | `budget.max_iterations` reached |
| `wall` | `budget.max_wall_seconds` elapsed |
| `no_baseline` | The start commit could not be evaluated (prepare phase) |

Goal-based early stopping is first-class precisely because agentic iterations are
expensive: there is no point spending the full budget once the goal is met.

---

## 11. Relationship to OpenEvolve

ocevolve is a **fork-and-swap** of OpenEvolve:

- **Kept (vendored almost verbatim):** the `ProgramDatabase` — MAP-Elites grid,
  island populations, ring migration, inspiration sampling, checkpointing.
- **Replaced:** `LLMEnsemble.generate` (a diff/rewrite completion) → the OpenCode
  agentic mutation operator.
- **Deleted:** the `ProcessPoolExecutor` / parallel reconciliation machinery —
  unnecessary under serial execution.

The vendored subset, the configuration mapping, and the adaptations required to
make a source-string database store commit hashes instead are documented in
[INTERNALS.md §5](INTERNALS.md#5-database-adapter--vendored-openevolve).

---

## 12. Glossary

- **Genome** — one candidate version of the whole project, represented as a git
  commit.
- **Target** — the project being optimized (a git repo with an evaluator).
- **Evaluator** — the target's scoring command; emits a metrics JSON.
- **Operator / mutation** — one agentic OpenCode session that turns a parent
  genome into a child.
- **Feature dimensions** — evaluator metrics used as MAP-Elites grid axes.
- **Fitness / `combined_score`** — the higher-is-better scalar used to rank
  genomes.
- **Island** — an independent sub-population.
- **Inspirations** — context genomes (top performers + diverse outliers) fed to
  the prompt; not lineage parents.
- **Champion / best** — the top genome of an island / of the whole run.
- **Protected paths** — the immutable harness (tests + evaluator) the agent must
  not modify.
- **Result branch** — `evolve/result`, the single squashed deliverable.
