"""Program database adapter (DESIGN.md §3, §4, §9 "fork-and-swap").

ocevolve reuses OpenEvolve's `ProgramDatabase` (MAP-Elites grid + island
populations + ring migration + inspiration sampling + checkpointing) verbatim
from the vendored copy, and adapts it via this thin layer rather than by
editing the algorithm:

- The **genome is a git commit hash**, never source. We store the commit SHA in
  both `Program.id` and `Program.code`, and keep lineage facts in
  `Program.metadata`. The DB therefore holds "commit hashes + metrics + feature
  coords", exactly as the design requires.
- MAP-Elites **feature dimensions are evaluator metric names** (e.g.
  `runtime_ms`, `code_size_bytes`), with `diversity_metric="feature_based"` so
  the code-edit-distance/embedding/novelty paths stay dormant.
- **Fitness** is driven by a `combined_score` metric (higher = better) that the
  controller injects from the goal direction; see `combined_score`.

Note: OpenEvolve auto-scales each feature from observed running min/max, so the
per-feature `min`/`max` in our `MapElitesConfig` are advisory only — binning is
adaptive. Only `bins` is forwarded (as `feature_bins`).
"""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from ocevolve._vendor.openevolve.config import DatabaseConfig
from ocevolve._vendor.openevolve.database import Program, ProgramDatabase
from ocevolve.config import Config, GoalConfig

FITNESS_METRIC = "combined_score"


def combined_score(metrics: dict[str, float], goal: GoalConfig) -> float:
    """Higher-is-better fitness scalar from the goal's metric and direction.

    OpenEvolve compares programs by `combined_score` when present. For a
    minimize goal we negate so that "smaller is better" becomes "larger
    combined_score is better".
    """
    value = float(metrics[goal.metric])
    return value if goal.direction == "maximize" else -value


def build_database_config(cfg: Config) -> DatabaseConfig:
    """Map ocevolve `Config` -> vendored `DatabaseConfig`."""
    feature_dimensions = [f.metric for f in cfg.map_elites.features]
    feature_bins: dict[str, int] = {f.metric: f.bins for f in cfg.map_elites.features}
    return DatabaseConfig(
        in_memory=True,
        log_prompts=False,
        # OpenEvolve's population_size is a global cap across islands.
        population_size=cfg.islands.count * cfg.islands.population_size,
        archive_size=cfg.islands.population_size,
        num_islands=cfg.islands.count,
        migration_interval=cfg.islands.migration_interval,
        migration_rate=cfg.islands.migration_rate,
        diversity_metric="feature_based",
        feature_dimensions=feature_dimensions,
        feature_bins=feature_bins,
        # Keep the code-diversity / embedding / novelty paths dormant.
        embedding_model=None,
        novelty_llm=None,
    )


@dataclass
class Candidate:
    """One evaluated genome: a commit, its parent, and its metrics."""

    commit: str
    metrics: dict[str, float]
    island: int
    iteration: int
    parent_commit: str | None = None
    model: str | None = None
    metadata: dict[str, Any] = field(default_factory=dict)


def to_program(candidate: Candidate) -> Program:
    """Build a vendored `Program` from a `Candidate` (SHA in id and code)."""
    meta = {
        "island": candidate.island,
        "model": candidate.model,
        **candidate.metadata,
    }
    return Program(
        id=candidate.commit,
        code=candidate.commit,  # the genome is the commit hash; no source strings
        parent_id=candidate.parent_commit,
        iteration_found=candidate.iteration,
        metrics=dict(candidate.metrics),
        metadata=meta,
    )


class EvolutionDatabase:
    """Thin typed facade over the vendored `ProgramDatabase`.

    Exposes only what the serial controller (M5) needs; the heavy lifting
    (binning, sampling, migration, checkpointing) is the vendored code.
    """

    def __init__(self, cfg: Config):
        self.config = cfg
        self.goal = cfg.goal
        self.db = ProgramDatabase(build_database_config(cfg))

    # --- population --------------------------------------------------------

    def add(self, candidate: Candidate) -> str:
        """Insert an evaluated candidate; returns its program id (commit)."""
        program = to_program(candidate)
        return self.db.add(program, iteration=candidate.iteration, target_island=candidate.island)

    def get(self, commit: str) -> Program | None:
        return self.db.get(commit)

    def __len__(self) -> int:
        return len(self.db.programs)

    # --- sampling ----------------------------------------------------------

    def sample(self, num_inspirations: int | None = None) -> tuple[Program, list[Program]]:
        """Return (parent, inspirations) for the next mutation."""
        return self.db.sample(num_inspirations=num_inspirations)

    def best(self, metric: str | None = None) -> Program | None:
        return self.db.get_best_program(metric=metric)

    # --- islands / migration ----------------------------------------------

    @property
    def num_islands(self) -> int:
        return len(self.db.islands)

    def set_current_island(self, island_idx: int) -> None:
        self.db.set_current_island(island_idx)

    def next_island(self) -> int:
        return self.db.next_island()

    def increment_island_generation(self, island_idx: int | None = None) -> None:
        self.db.increment_island_generation(island_idx)

    def should_migrate(self) -> bool:
        return self.db.should_migrate()

    def migrate(self) -> None:
        self.db.migrate_programs()

    def island_populations(self) -> list[set[str]]:
        """Commit ids currently assigned to each island."""
        return [set(island) for island in self.db.islands]

    def occupied_cells(self) -> int:
        """Total number of occupied MAP-Elites cells across all islands."""
        return sum(len(m) for m in self.db.island_feature_maps)

    # --- checkpointing -----------------------------------------------------

    def save(self, path: Path | str, iteration: int = 0) -> None:
        self.db.save(str(path), iteration=iteration)

    def load(self, path: Path | str) -> None:
        self.db.load(str(path))
