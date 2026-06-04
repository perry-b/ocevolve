<h1 align="center">ocevolve</h1>

<p align="center">
  <em>Agent Based Evolution</em>
</p>

<p align="center">
  <a href="LICENSE"><img alt="License: Apache 2.0" src="https://img.shields.io/badge/License-Apache_2.0-blue.svg"></a>
  <img alt="Python 3.11+" src="https://img.shields.io/badge/python-3.11+-blue.svg">
  <img alt="Status: core complete" src="https://img.shields.io/badge/status-core%20complete-brightgreen.svg">
  <img alt="Execution: serial" src="https://img.shields.io/badge/execution-serial-orange.svg">
</p>

---

ocevolve is a **continual code-evolution engine**. Point it at a project that can
score itself, give it a goal metric, and it repeatedly mutates the *entire
project* to climb that metric — keeping a diverse population of candidate
versions alive — until the goal is reached or the budget runs out.

The twist: it borrows OpenEvolve's quality-diversity search (MAP-Elites grid +
island populations + migration), but **replaces the LLM diff operator with an
[OpenCode](https://opencode.ai) agent**. Each "mutation" is a tool-using session
that reads files, runs tests, installs deps, and self-verifies before committing
**one focused improvement**. The genome isn't a source string — it's a **git
commit**, so the commit DAG *is* the evolution tree.

## How it differs from standard OpenEvolve

OpenEvolve asks one model to emit a SEARCH/REPLACE block against a marked region
of a single file, then runs hundreds of those in parallel. ocevolve hands a whole
project checkout to an autonomous agent and runs them one at a time. Same search
structure, very different operator — which forces different choices everywhere
downstream:

| | **Standard OpenEvolve** | **ocevolve** |
|---|---|---|
| **Mutation operator** | One-shot LLM completion | Autonomous agentic OpenCode session (reads, edits, runs, self-verifies) |
| **Scope of a mutation** | A marked block in **one file** | The **whole project** — any file, config, build, multi-module change |
| **Genome** | Source string(s) in a DB | A **git commit hash** (DB stores hashes + metrics + coords, never source) |
| **Evolution tree** | Bookkeeping in the database | The **git commit DAG itself** (parent pointer = the genome it mutated from) |
| **Concurrency** | Massively parallel (`process_parallel`) | **Strictly serial** — one session at a time (`max_concurrent = 1`) |
| **Scale** | Many islands, thousands of iterations | **Few islands, few iterations**, goal-based early stop |
| **Cost model** | Cheap calls, brute-force search | Expensive calls, every mutation must earn its keep |
| **Output** | Best snippet | A real `evolve/result` git branch off your start commit |
| **Safety** | N/A (no shell) | Sandboxed agent + immutable evaluator; **anti-cheat** rejects diffs to protected test/oracle paths and oversized changes |

The headline trade: ocevolve gives up raw search throughput to gain operator
*power*. A single agentic step can refactor across modules, add a dependency, or
fix a build — things no SEARCH/REPLACE block can express. Diversity still comes
from the quality-diversity structure, none of which needs parallelism, so going
serial costs wall-clock time, **not** search quality.

> **On serial-by-default.** Running one session at a time is a deliberate choice,
> not a limitation: a single agentic mutation is already a heavyweight, resource-
> hungry process, and serializing keeps a local run from saturating your machine.
> The architecture keeps *structure* (islands) and *scheduling* (concurrency)
> decoupled, so parallel execution is a scheduler swap — coming soon for
> distributed and cloud deployments.

## Documentation

- **[docs/ARCHITECTURE.md](docs/ARCHITECTURE.md)** — how it works (concepts, data
  flow, lifecycle, anti-cheat, sandboxing).
- **[docs/INTERNALS.md](docs/INTERNALS.md)** — module-by-module technical
  reference, config schema, git layout, event/rejection taxonomy.
- **[docs/USER_GUIDE.md](docs/USER_GUIDE.md)** — install, write a target,
  configure, run, tune, troubleshoot.

`DESIGN.md` is the original design record and rationale.

## Quickstart

Requires Python 3.11+, [uv](https://github.com/astral-sh/uv), and the
[OpenCode](https://opencode.ai) CLI with an authenticated model.

```sh
uv sync
uv run ocevolve validate --config config.example.yaml
uv run pytest                                   # offline test suite

# evolve a bundled example end-to-end (real OpenCode session):
scripts/evolve_example.sh opencode/minimax-m3-free 6 2 50
```

See the [User Guide](docs/USER_GUIDE.md) for running against your own project.

## Layout

- `src/ocevolve/` — the engine: `config`, `git_ops`, `opencode_op`, `database`,
  `evaluator`, `sandbox`, `prompts`, `controller`, `cli`.
- `src/ocevolve/_vendor/openevolve/` — vendored OpenEvolve `ProgramDatabase` (Apache-2.0).
- `examples/prime_sieve`, `examples/pair_sum` — example targets (evolvable code +
  protected oracle + evaluator emitting metrics JSON).
- `prompts/default.md` — user-editable mutation prompt template.
- `config.example.yaml` — annotated example config.
- `scripts/` — `evolve_example.sh` (run a demo), `kill_runs.sh` (emergency stop).
- `tests/` — unit + integration tests.

## License

Apache License 2.0 — see [LICENSE](LICENSE). This project also vendors a subset
of [OpenEvolve](https://github.com/algorithmicsuperintelligence/openevolve),
itself Apache-2.0 (`src/ocevolve/_vendor/openevolve/`, with its original LICENSE
and NOTICE retained); see [NOTICE](NOTICE) for third-party attribution.
