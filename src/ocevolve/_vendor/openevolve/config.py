"""Vendored subset of openevolve.config — only `DatabaseConfig`.

The upstream module also defines LLM/prompt/evaluator/top-level Config classes
and pulls in `dacite`/`yaml`; none of those are needed by `ProgramDatabase`,
so they are intentionally omitted. See ../NOTICE for provenance.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Union


@dataclass
class DatabaseConfig:
    """Configuration for the program database."""

    # General settings
    db_path: Optional[str] = None  # Path to store database on disk
    in_memory: bool = True

    # Prompt and response logging to programs/<id>.json
    log_prompts: bool = True

    # Evolutionary parameters
    population_size: int = 1000
    archive_size: int = 100
    num_islands: int = 5

    # Selection parameters
    elite_selection_ratio: float = 0.1
    exploration_ratio: float = 0.2
    exploitation_ratio: float = 0.7
    diversity_metric: str = "edit_distance"  # Options: "edit_distance", "feature_based"

    # Feature map dimensions for MAP-Elites.
    # Built-in: "complexity", "diversity", "score" (always available).
    # Custom: any metric name from the evaluator (raw continuous values; the
    # database handles scaling and binning internally).
    feature_dimensions: List[str] = field(
        default_factory=lambda: ["complexity", "diversity"]
    )
    feature_bins: Union[int, Dict[str, int]] = 10  # int (all dims) or per-dim dict
    diversity_reference_size: int = 20

    # Migration parameters for island-based evolution
    migration_interval: int = 50  # Migrate every N generations
    migration_rate: float = 0.1  # Fraction of population to migrate

    # Random seed for reproducible sampling
    random_seed: Optional[int] = 42

    # Artifact storage
    artifacts_base_path: Optional[str] = None
    artifact_size_threshold: int = 32 * 1024  # 32KB
    cleanup_old_artifacts: bool = True
    artifact_retention_days: int = 30
    max_snapshot_artifacts: Optional[int] = 100

    # Novelty / embedding (unused by ocevolve; left off => code paths dormant)
    novelty_llm: Optional[Any] = None
    embedding_model: Optional[str] = None
    similarity_threshold: float = 0.99
