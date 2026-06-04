from __future__ import annotations

from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, Field, model_validator


class TargetConfig(BaseModel):
    path: Path
    start_ref: str = "HEAD"
    protected_paths: list[str] = Field(default_factory=list)


class GoalConfig(BaseModel):
    metric: str
    direction: Literal["minimize", "maximize"]
    target_value: float | None = None


class BudgetConfig(BaseModel):
    max_iterations: int = 50
    max_wall_seconds: int | None = None


class IslandsConfig(BaseModel):
    count: int = Field(default=3, ge=1)
    population_size: int = Field(default=20, ge=1)
    migration_interval: int = Field(default=10, ge=1)
    migration_rate: float = Field(default=0.1, ge=0.0, le=1.0)


class FeatureDim(BaseModel):
    metric: str
    bins: int = Field(ge=2)
    min: float | None = None
    max: float | None = None


class MapElitesConfig(BaseModel):
    features: list[FeatureDim] = Field(min_length=1)


class InspirationConfig(BaseModel):
    top_performers: int = Field(default=2, ge=0)
    diverse_outliers: int = Field(default=2, ge=0)


class MutationConfig(BaseModel):
    max_diff_lines: int = Field(default=200, ge=1)
    max_files_changed: int = Field(default=5, ge=1)
    prompt_template_path: Path
    inspirations: InspirationConfig = Field(default_factory=InspirationConfig)


class ModelChoice(BaseModel):
    provider: str
    name: str
    weight: float = Field(default=1.0, gt=0.0)


class OpenCodeConfig(BaseModel):
    host: str = "127.0.0.1"
    port: int = Field(default=4096, ge=1, le=65535)
    request_timeout_seconds: int = Field(default=600, ge=1)
    models: list[ModelChoice] = Field(min_length=1)


class EvaluatorConfig(BaseModel):
    command: list[str] = Field(min_length=1)
    cwd_relative_to_target: str = "."
    timeout_seconds: int = Field(default=300, ge=1)
    output: Literal["stdout_json", "file"] = "stdout_json"
    output_path: Path | None = None

    @model_validator(mode="after")
    def _check_output_path(self) -> "EvaluatorConfig":
        if self.output == "file" and self.output_path is None:
            raise ValueError("output_path is required when output == 'file'")
        return self


class CheckpointConfig(BaseModel):
    dir: Path
    interval: int = Field(default=5, ge=1)


class SandboxConfig(BaseModel):
    enabled: bool = False
    kind: Literal["none", "docker", "e2b"] = "none"
    image: str | None = None
    # Docker execution knobs (used when kind == "docker"). Network defaults to
    # "none" so a malicious child cannot phone home or fetch during scoring.
    network: str = "none"
    memory: str | None = None  # e.g. "512m"
    cpus: float | None = None  # e.g. 1.0


class AntiCheatConfig(BaseModel):
    """Defenses against an agent gaming the metric (DESIGN.md §7)."""

    # Evaluate the child from a fresh checkout with protected paths restored to
    # their pristine start versions, so scoring always uses the original harness.
    clean_harness: bool = True
    # Verify (by git blob hash) that the child's protected paths match start.
    verify_checksums: bool = True
    # Re-run the evaluator when a child's goal metric improves over its parent
    # by >= suspicious_factor, and reject it if the improvement is unstable or
    # does not reproduce.
    revalidate_suspicious: bool = True
    suspicious_factor: float = Field(default=10.0, gt=1.0)
    revalidation_runs: int = Field(default=2, ge=1)
    revalidation_tolerance: float = Field(default=0.25, ge=0.0)


class Config(BaseModel):
    target: TargetConfig
    goal: GoalConfig
    budget: BudgetConfig = Field(default_factory=BudgetConfig)
    islands: IslandsConfig = Field(default_factory=IslandsConfig)
    map_elites: MapElitesConfig
    mutation: MutationConfig
    opencode: OpenCodeConfig
    evaluator: EvaluatorConfig
    checkpoint: CheckpointConfig
    sandbox: SandboxConfig = Field(default_factory=SandboxConfig)
    anti_cheat: AntiCheatConfig = Field(default_factory=AntiCheatConfig)


def load_config(path: Path | str) -> Config:
    raw = yaml.safe_load(Path(path).read_text())
    if not isinstance(raw, dict):
        raise ValueError(f"config at {path} must be a YAML mapping at the top level")
    return Config.model_validate(raw)
