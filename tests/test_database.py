"""Tests for the program-database adapter over vendored OpenEvolve.

Offline; requires numpy (a runtime dep). Genomes are commit-hash strings.
"""
from __future__ import annotations

from pathlib import Path

import pytest

from ocevolve.config import (
    CheckpointConfig,
    Config,
    EvaluatorConfig,
    FeatureDim,
    GoalConfig,
    IslandsConfig,
    MapElitesConfig,
    ModelChoice,
    MutationConfig,
    OpenCodeConfig,
    TargetConfig,
)
from ocevolve.database import (
    FITNESS_METRIC,
    Candidate,
    EvolutionDatabase,
    build_database_config,
    combined_score,
    to_program,
)


def make_config(
    tmp_path: Path,
    *,
    islands: int = 2,
    pop: int = 10,
    migration_interval: int = 50,
    direction: str = "minimize",
) -> Config:
    return Config(
        target=TargetConfig(path=tmp_path / "target"),
        goal=GoalConfig(metric="runtime_ms", direction=direction, target_value=None),
        islands=IslandsConfig(
            count=islands, population_size=pop, migration_interval=migration_interval
        ),
        map_elites=MapElitesConfig(
            features=[
                FeatureDim(metric="runtime_ms", bins=5),
                FeatureDim(metric="code_size_bytes", bins=4),
            ]
        ),
        mutation=MutationConfig(prompt_template_path=tmp_path / "p.md"),
        opencode=OpenCodeConfig(models=[ModelChoice(provider="opencode", name="m")]),
        evaluator=EvaluatorConfig(command=["python", "evaluate.py"]),
        checkpoint=CheckpointConfig(dir=tmp_path / "ckpt"),
    )


def candidate(
    cfg: Config,
    commit: str,
    runtime_ms: float,
    code_size_bytes: float,
    *,
    island: int = 0,
    iteration: int = 0,
    parent: str | None = None,
) -> Candidate:
    metrics = {"runtime_ms": runtime_ms, "code_size_bytes": code_size_bytes}
    metrics[FITNESS_METRIC] = combined_score(metrics, cfg.goal)
    return Candidate(
        commit=commit,
        metrics=metrics,
        island=island,
        iteration=iteration,
        parent_commit=parent,
        model="opencode/m",
    )


# --- config mapping --------------------------------------------------------


def test_build_database_config_maps_fields(tmp_path):
    cfg = make_config(tmp_path, islands=3, pop=20, migration_interval=10)
    dc = build_database_config(cfg)
    assert dc.num_islands == 3
    assert dc.population_size == 60  # count * per-island
    assert dc.migration_interval == 10
    assert dc.diversity_metric == "feature_based"
    assert dc.feature_dimensions == ["runtime_ms", "code_size_bytes"]
    assert dc.feature_bins == {"runtime_ms": 5, "code_size_bytes": 4}
    assert dc.embedding_model is None and dc.novelty_llm is None


def test_combined_score_direction():
    g_min = GoalConfig(metric="runtime_ms", direction="minimize")
    g_max = GoalConfig(metric="runtime_ms", direction="maximize")
    m = {"runtime_ms": 100.0}
    assert combined_score(m, g_min) == -100.0
    assert combined_score(m, g_max) == 100.0


def test_to_program_stores_sha_not_source(tmp_path):
    cfg = make_config(tmp_path)
    c = candidate(cfg, "deadbeef" * 5, 100.0, 500.0, island=1, parent="cafe" * 10)
    prog = to_program(c)
    assert prog.id == c.commit
    assert prog.code == c.commit  # SHA in code; no source strings
    assert prog.parent_id == c.parent_commit
    assert prog.metadata["island"] == 1
    assert prog.metadata["model"] == "opencode/m"


# --- population & retrieval ------------------------------------------------


def test_add_and_get(tmp_path):
    cfg = make_config(tmp_path)
    db = EvolutionDatabase(cfg)
    cid = db.add(candidate(cfg, "a" * 40, 100.0, 500.0, island=0))
    assert cid == "a" * 40
    assert len(db) == 1
    prog = db.get("a" * 40)
    assert prog is not None and prog.code == "a" * 40


def test_island_assignment(tmp_path):
    cfg = make_config(tmp_path, islands=2)
    db = EvolutionDatabase(cfg)
    db.add(candidate(cfg, "a" * 40, 100.0, 500.0, island=0))
    db.add(candidate(cfg, "b" * 40, 90.0, 480.0, island=1))
    pops = db.island_populations()
    assert "a" * 40 in pops[0]
    assert "b" * 40 in pops[1]


def test_map_elites_binning_places_programs_in_cells(tmp_path):
    cfg = make_config(tmp_path)
    db = EvolutionDatabase(cfg)
    for i in range(6):
        db.add(candidate(cfg, f"{i:040x}", runtime_ms=100.0 * i + 1, code_size_bytes=200.0 + 50 * i))
    # Programs with spread-out metrics occupy multiple MAP-Elites cells.
    assert db.occupied_cells() >= 2
    assert len(db) == 6


def test_best_tracks_goal_direction(tmp_path):
    # minimize runtime: the lowest runtime_ms should be "best".
    cfg = make_config(tmp_path, direction="minimize")
    db = EvolutionDatabase(cfg)
    db.add(candidate(cfg, "a" * 40, 500.0, 300.0))
    db.add(candidate(cfg, "b" * 40, 50.0, 300.0))   # fastest
    db.add(candidate(cfg, "c" * 40, 200.0, 300.0))
    best = db.best()
    assert best is not None and best.id == "b" * 40


# --- sampling --------------------------------------------------------------


def test_sample_returns_parent_and_inspirations(tmp_path):
    cfg = make_config(tmp_path)
    db = EvolutionDatabase(cfg)
    commits = [f"{i:040x}" for i in range(5)]
    for i, c in enumerate(commits):
        db.add(candidate(cfg, c, 100.0 + i, 300.0 + i, island=0))
    db.set_current_island(0)
    parent, inspirations = db.sample(num_inspirations=2)
    assert parent.id in commits
    assert isinstance(inspirations, list)
    for ins in inspirations:
        assert ins.id in commits


# --- islands & migration ---------------------------------------------------


def test_island_rotation_and_migration(tmp_path):
    cfg = make_config(tmp_path, islands=3, migration_interval=1)
    db = EvolutionDatabase(cfg)
    assert db.num_islands == 3
    # round-robin rotation
    db.set_current_island(0)
    assert db.next_island() == 1
    assert db.next_island() == 2
    assert db.next_island() == 0

    for i in range(3):
        db.add(candidate(cfg, f"{i:040x}", 100.0 + i, 300.0 + i, island=i))

    assert not db.should_migrate()
    for i in range(3):
        db.increment_island_generation(i)
    assert db.should_migrate()
    db.migrate()  # ring migration of elites; must not lose programs
    assert len(db) >= 3


# --- checkpointing ---------------------------------------------------------


def test_save_load_roundtrip(tmp_path):
    cfg = make_config(tmp_path, islands=2)
    db = EvolutionDatabase(cfg)
    db.add(candidate(cfg, "a" * 40, 100.0, 500.0, island=0, iteration=1))
    db.add(candidate(cfg, "b" * 40, 80.0, 450.0, island=1, iteration=2))

    ckpt = tmp_path / "ckpt"
    db.save(ckpt, iteration=2)

    db2 = EvolutionDatabase(cfg)
    db2.load(ckpt)
    assert len(db2) == 2
    a = db2.get("a" * 40)
    b = db2.get("b" * 40)
    assert a is not None and a.metrics["runtime_ms"] == 100.0
    assert b is not None and b.code == "b" * 40
    assert db2.best().id == "b" * 40  # fastest survives the roundtrip
