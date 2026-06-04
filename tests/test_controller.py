"""End-to-end controller tests with a fast synthetic target and fake mutators.

No OpenCode required: the mutation operator is injected. Git, the database,
the evaluator subprocess, ref bookkeeping, gates, and finalize all run for real.
"""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

from ocevolve.config import (
    BudgetConfig,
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
from ocevolve.controller import EvolutionController
from ocevolve.evaluator import EvalResult
from ocevolve.opencode_op import MutationResult

# Synthetic target: a single integer in solution.txt; the evaluator reports it.
EVAL_PY = """\
import json
from pathlib import Path
v = int(Path("solution.txt").read_text().strip())
size = float(Path("solution.txt").stat().st_size)
# combined_score higher = better; minimizing value => -value.
print(json.dumps({"value": float(v), "code_size_bytes": size, "combined_score": float(-v)}))
"""


def _git(cwd: Path, *args: str) -> str:
    cmd = ["git", "-c", "user.name=t", "-c", "user.email=t@local", "-C", str(cwd), *args]
    return subprocess.run(cmd, capture_output=True, text=True, check=True).stdout


@pytest.fixture
def target(tmp_path: Path) -> Path:
    repo = tmp_path / "target"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "main")
    (repo / "solution.txt").write_text("100\n")
    (repo / "evaluate.py").write_text(EVAL_PY)
    (repo / "tests").mkdir()
    (repo / "tests" / "test_solution.py").write_text("def test_ok():\n    assert True\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "initial")
    return repo


def make_config(tmp_path: Path, target: Path, **overrides) -> Config:
    template = tmp_path / "prompt.md"
    template.write_text("Goal: {goal}\nParent: {parent_metrics}\nInsp: {inspirations}\n")
    cfg = Config(
        target=TargetConfig(path=target, protected_paths=["tests/**", "evaluate.py"]),
        goal=GoalConfig(metric="value", direction="minimize", target_value=overrides.get("goal_target", 10.0)),
        budget=BudgetConfig(max_iterations=overrides.get("max_iterations", 8)),
        islands=IslandsConfig(
            count=overrides.get("islands", 2),
            population_size=10,
            migration_interval=overrides.get("migration_interval", 3),
        ),
        map_elites=MapElitesConfig(features=[FeatureDim(metric="value", bins=5)]),
        mutation=MutationConfig(
            prompt_template_path=template,
            max_diff_lines=overrides.get("max_diff_lines", 200),
            max_files_changed=overrides.get("max_files_changed", 5),
        ),
        opencode=OpenCodeConfig(models=[ModelChoice(provider="fake", name="m")]),
        evaluator=EvaluatorConfig(command=[sys.executable, "evaluate.py"], timeout_seconds=30),
        checkpoint=CheckpointConfig(dir=tmp_path / "ckpt", interval=overrides.get("ckpt_interval", 2)),
    )
    return cfg


# --- fake mutators ---------------------------------------------------------


def decrement_mutator(step: int):
    def _f(worktree: Path, prompt: str, models) -> MutationResult:
        f = worktree / "solution.txt"
        val = int(f.read_text().strip())
        f.write_text(f"{max(0, val - step)}\n")
        return MutationResult(success=True, provider="fake", model="fake/m")

    return _f


def tamper_mutator(worktree: Path, prompt: str, models) -> MutationResult:
    (worktree / "tests" / "test_solution.py").write_text("def test_ok():\n    assert 1\n")
    return MutationResult(success=True, provider="fake", model="fake/m")


def oversized_mutator(worktree: Path, prompt: str, models) -> MutationResult:
    (worktree / "solution.txt").write_text("50\n")
    (worktree / "big.py").write_text("\n".join(f"x{i} = {i}" for i in range(500)))
    return MutationResult(success=True, provider="fake", model="fake/m")


def noop_mutator(worktree: Path, prompt: str, models) -> MutationResult:
    return MutationResult(success=True, provider="fake", model="fake/m")


def failing_mutator(worktree: Path, prompt: str, models) -> MutationResult:
    return MutationResult(success=False, error_kind="ProviderAuthError")


# --- tests -----------------------------------------------------------------


def test_full_loop_reaches_goal_and_finalizes(tmp_path: Path, target: Path):
    cfg = make_config(tmp_path, target, goal_target=10.0, max_iterations=20)
    events: list[dict] = []
    ctrl = EvolutionController(cfg, mutate_fn=decrement_mutator(30), on_event=events.append)
    result = ctrl.run()

    assert result.stopped_reason == "goal"
    assert result.best_metrics["value"] <= 10.0
    assert result.accepted >= 1
    assert result.result_branch == "evolve/result"

    # evolve/result exists, parents off the start commit, tree == winner tree.
    branches = _git(target, "branch", "--list")
    assert "evolve/result" in branches
    parents = _git(target, "rev-list", "--parents", "-n", "1", "evolve/result").split()
    assert parents[1:] == [result.start_commit]
    # the squashed result improves the metric vs baseline
    final_value = int((_git(target, "show", "evolve/result:solution.txt")).strip())
    assert final_value <= 10

    # hidden refs populated
    assert "refs/evolve/best" in _git(target, "show-ref")
    assert any(e["event"] == "accepted" for e in events)


def test_protected_path_tamper_is_rejected(tmp_path: Path, target: Path):
    cfg = make_config(tmp_path, target, max_iterations=2)
    ctrl = EvolutionController(cfg, mutate_fn=tamper_mutator)
    result = ctrl.run()
    assert result.accepted == 0
    assert result.rejections.get("protected_paths", 0) >= 1
    # best stays the baseline
    assert result.best_commit == result.start_commit


def test_oversized_diff_is_rejected(tmp_path: Path, target: Path):
    cfg = make_config(tmp_path, target, max_iterations=2, max_diff_lines=10)
    ctrl = EvolutionController(cfg, mutate_fn=oversized_mutator)
    result = ctrl.run()
    assert result.accepted == 0
    assert result.rejections.get("oversized", 0) >= 1


def test_no_change_session_is_rejected(tmp_path: Path, target: Path):
    cfg = make_config(tmp_path, target, max_iterations=2)
    ctrl = EvolutionController(cfg, mutate_fn=noop_mutator)
    result = ctrl.run()
    assert result.accepted == 0
    assert result.rejections.get("no_changes", 0) >= 1


def test_mutation_failure_is_recorded(tmp_path: Path, target: Path):
    cfg = make_config(tmp_path, target, max_iterations=2)
    ctrl = EvolutionController(cfg, mutate_fn=failing_mutator)
    result = ctrl.run()
    assert result.accepted == 0
    assert result.rejections.get("mutation_failed", 0) >= 1


def test_checkpoint_written(tmp_path: Path, target: Path):
    cfg = make_config(tmp_path, target, goal_target=-1.0, max_iterations=4, ckpt_interval=2)
    # target -1 is unreachable (value >= 0), so it runs all iterations.
    ctrl = EvolutionController(cfg, mutate_fn=decrement_mutator(5))
    result = ctrl.run()
    assert result.stopped_reason == "iterations"
    assert (cfg.checkpoint.dir).exists()
    # OE writes program json files under the checkpoint dir.
    assert any(cfg.checkpoint.dir.rglob("*.json"))


def test_baseline_failure_aborts(tmp_path: Path, target: Path):
    cfg = make_config(tmp_path, target)
    bad_eval = lambda _wt: __import__("ocevolve.evaluator", fromlist=["EvalResult"]).EvalResult(
        ok=False, error="boom"
    )
    ctrl = EvolutionController(cfg, mutate_fn=decrement_mutator(30), evaluate_fn=bad_eval)
    result = ctrl.run()
    assert result.stopped_reason == "no_baseline"
    assert result.best_commit is None


def test_wall_clock_stop(tmp_path: Path, target: Path):
    cfg = make_config(tmp_path, target, goal_target=-1.0, max_iterations=1000)
    cfg.budget.max_wall_seconds = 0  # stop after the first accepted iteration
    ctrl = EvolutionController(cfg, mutate_fn=decrement_mutator(1))
    result = ctrl.run()
    assert result.stopped_reason == "wall"
    assert result.iterations_run < 1000


# --- anti-cheat: suspicious-improvement re-validation ----------------------


def test_suspicious_improvement_stable_is_accepted(tmp_path: Path, target: Path):
    # 100 -> 1 is a 100x jump (>= suspicious_factor); the real evaluator reads
    # the committed solution.txt deterministically, so re-runs agree -> accept.
    cfg = make_config(tmp_path, target, goal_target=-1.0, max_iterations=1, islands=1)
    ctrl = EvolutionController(cfg, mutate_fn=decrement_mutator(99))
    result = ctrl.run()
    assert result.accepted == 1
    assert result.rejections.get("unstable_metric", 0) == 0
    assert result.best_metrics["value"] == 1.0


def test_suspicious_improvement_unstable_is_rejected(tmp_path: Path, target: Path):
    cfg = make_config(tmp_path, target, goal_target=-1.0, max_iterations=1, islands=1)
    cfg.anti_cheat.suspicious_factor = 10.0
    cfg.anti_cheat.revalidation_runs = 2
    cfg.anti_cheat.revalidation_tolerance = 0.25

    # baseline=100, child first eval=1 (suspicious), re-runs erratic -> reject.
    scripted = iter([100.0, 1.0, 90.0, 2.0])

    def flaky_eval(_workdir) -> EvalResult:
        return EvalResult(ok=True, metrics={"value": next(scripted)})

    ctrl = EvolutionController(cfg, mutate_fn=decrement_mutator(1), evaluate_fn=flaky_eval)
    result = ctrl.run()
    assert result.accepted == 0
    assert result.rejections.get("unstable_metric", 0) >= 1


# --- real evaluator integration -------------------------------------------


SQRT_SIEVE = """\
def primes_up_to(n: int) -> list[int]:
    if n < 2:
        return []
    sieve = [True] * (n + 1)
    sieve[0] = sieve[1] = False
    i = 2
    while i * i <= n:
        if sieve[i]:
            for j in range(i * i, n + 1, i):
                sieve[j] = False
        i += 1
    return [k for k in range(2, n + 1) if sieve[k]]
"""


def test_real_prime_sieve_evaluator(tmp_path: Path):
    """Copy the bundled prime_sieve target, run one iteration whose fake
    mutation applies a real optimization, and confirm the engine measures the
    improvement through the actual evaluator + combined_score contract."""
    src = Path(__file__).resolve().parents[1] / "examples" / "prime_sieve"
    repo = tmp_path / "prime"
    repo.mkdir()
    for rel in ("sieve.py", "evaluate.py"):
        (repo / rel).write_text((src / rel).read_text())
    (repo / "tests").mkdir()
    (repo / "tests" / "test_sieve.py").write_text((src / "tests" / "test_sieve.py").read_text())
    _git(repo, "init", "-q", "-b", "main")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "initial")

    template = tmp_path / "p.md"
    template.write_text("{goal}\n{parent_metrics}\n")
    cfg = Config(
        target=TargetConfig(path=repo, protected_paths=["tests/**", "evaluate.py"]),
        goal=GoalConfig(metric="runtime_ms", direction="minimize", target_value=None),
        budget=BudgetConfig(max_iterations=1),
        islands=IslandsConfig(count=1, population_size=10),
        map_elites=MapElitesConfig(features=[FeatureDim(metric="runtime_ms", bins=5)]),
        mutation=MutationConfig(prompt_template_path=template),
        opencode=OpenCodeConfig(models=[ModelChoice(provider="fake", name="m")]),
        evaluator=EvaluatorConfig(command=[sys.executable, "evaluate.py"], timeout_seconds=60),
        checkpoint=CheckpointConfig(dir=tmp_path / "ckpt"),
    )

    def sqrt_mutator(worktree: Path, prompt: str, models) -> MutationResult:
        (worktree / "sieve.py").write_text(SQRT_SIEVE)
        return MutationResult(success=True, provider="fake", model="fake/m")

    events: list[dict] = []
    ctrl = EvolutionController(cfg, mutate_fn=sqrt_mutator, on_event=events.append)
    result = ctrl.run()

    baseline = next(e for e in events if e["event"] == "baseline")["metrics"]
    assert result.accepted == 1
    assert result.best_metrics["correctness"] == 1.0
    # the sieve is markedly faster than naive trial division
    assert result.best_metrics["runtime_ms"] < baseline["runtime_ms"]
    assert result.result_branch == "evolve/result"
