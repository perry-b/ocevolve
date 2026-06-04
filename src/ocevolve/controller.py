"""Serial round-robin evolution controller (DESIGN.md §4, §5, §6).

Wires together the git layer, the OpenCode mutation operator, and the program
database into one serialized loop. Per iteration:

    sample parent (+inspirations) from the round-robin island
      -> materialize a detached worktree at the parent commit
      -> OpenCode mutates the worktree
      -> commit the child (lineage trailers)
      -> anti-cheat gate: reject if it diffs protected paths (§7)
      -> size gate: reject oversized diffs (§5)
      -> evaluate the child, compute combined_score fitness
      -> insert into the DB (MAP-Elites binning) and update refs/evolve/*
      -> goal check -> migrate every N -> checkpoint -> stop checks

Concurrency is fixed at one session at a time; islands are a DB concept only
(DESIGN.md §4). Genomes are commit hashes: a program's `.code` field always holds
the real SHA (a migrant's `.id` may be a UUID), so the controller keys all git
operations off `.code`.
"""
from __future__ import annotations

import logging
import tempfile
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Sequence

from ocevolve import git_ops
from ocevolve.config import Config, ModelChoice
from ocevolve.database import FITNESS_METRIC, Candidate, EvolutionDatabase, combined_score
from ocevolve.evaluator import EvalResult, run_evaluator
from ocevolve.opencode_op import MutationResult, run_mutation
from ocevolve.prompts import assemble_prompt
from ocevolve.sandbox import build_sandbox

logger = logging.getLogger("ocevolve.controller")

MutateFn = Callable[[Path, str, Sequence[ModelChoice]], MutationResult]
EvaluateFn = Callable[[Path], EvalResult]
EventFn = Callable[[dict], None]


@dataclass
class RunResult:
    start_commit: str
    best_commit: str | None
    best_metrics: dict[str, float]
    iterations_run: int
    accepted: int
    stopped_reason: str  # "iterations" | "goal" | "wall" | "no_baseline"
    result_branch: str | None = None
    result_commit: str | None = None
    rejections: dict[str, int] = field(default_factory=dict)


def make_default_mutate_fn(cfg: Config) -> MutateFn:
    def _mutate(worktree: Path, prompt_text: str, models: Sequence[ModelChoice]) -> MutationResult:
        return run_mutation(
            worktree,
            prompt_text,
            models,
            host=cfg.opencode.host,
            port=None,  # pick a free port per mutation
            prompt_timeout=cfg.opencode.request_timeout_seconds,
        )

    return _mutate


def make_default_evaluate_fn(cfg: Config) -> EvaluateFn:
    sandbox = build_sandbox(cfg)

    def _evaluate(workdir: Path) -> EvalResult:
        return run_evaluator(cfg.evaluator, workdir, sandbox=sandbox)

    return _evaluate


class EvolutionController:
    def __init__(
        self,
        cfg: Config,
        *,
        mutate_fn: MutateFn | None = None,
        evaluate_fn: EvaluateFn | None = None,
        on_event: EventFn | None = None,
    ):
        self.cfg = cfg
        self.repo = Path(cfg.target.path)
        self.mutate_fn = mutate_fn or make_default_mutate_fn(cfg)
        self.evaluate_fn = evaluate_fn or make_default_evaluate_fn(cfg)
        self.on_event = on_event or (lambda _e: None)
        self.db = EvolutionDatabase(cfg)
        self.template = Path(cfg.mutation.prompt_template_path).read_text()
        self.start_sha: str = ""
        self.rejections: dict[str, int] = {}

    # -- public API ---------------------------------------------------------

    def run(self) -> RunResult:
        if not self._prepare():
            return RunResult(
                start_commit=self.start_sha,
                best_commit=None,
                best_metrics={},
                iterations_run=0,
                accepted=0,
                stopped_reason="no_baseline",
            )
        accepted, reason = self._loop()
        return self._finalize(accepted, reason)

    # -- lifecycle ----------------------------------------------------------

    def _prepare(self) -> bool:
        """Resolve the start commit, evaluate the baseline, seed island 0."""
        try:
            self.start_sha = git_ops.rev_parse(self.repo, self.cfg.target.start_ref)
        except git_ops.GitError as e:
            raise RuntimeError(
                f"target.path {self.repo} is not a git repo or start_ref "
                f"{self.cfg.target.start_ref!r} is invalid: {e}"
            )

        ev = self._evaluate_commit(self.start_sha)
        if not ev.ok:
            self._emit("baseline_failed", commit=self.start_sha, error=ev.error)
            return False

        metrics = self._with_fitness(ev.metrics)
        self.db.add(
            Candidate(
                commit=self.start_sha,
                metrics=metrics,
                island=0,
                iteration=0,
                parent_commit=None,
                metadata={"artifacts": _artifacts(ev)},
            )
        )
        git_ops.update_ref(self.repo, git_ops.candidate_ref(0, 0, self.start_sha), self.start_sha)
        self._update_best_ref()
        self._emit("baseline", commit=self.start_sha, metrics=metrics)
        return True

    def _loop(self) -> tuple[int, str]:
        accepted = 0
        start_time = time.monotonic()
        budget = self.cfg.budget
        reason = "iterations"

        for i in range(1, budget.max_iterations + 1):
            island = (i - 1) % self.db.num_islands
            self.db.set_current_island(island)

            parent, inspirations = self._sample(island)
            parent_sha = parent.code  # always the real commit hash

            child = self._mutate_and_commit(i, island, parent, inspirations)
            if child is None:
                # rejection already recorded/emitted
                if self._wall_exceeded(start_time):
                    reason = "wall"
                    break
                continue

            accepted += 1
            self._emit(
                "accepted",
                iteration=i,
                island=island,
                commit=child.commit,
                parent=parent_sha,
                metrics=child.metrics,
                model=child.model,
            )

            if self._goal_met():
                reason = "goal"
                break

            self.db.increment_island_generation(island)
            if self.db.should_migrate():
                self.db.migrate()
                self._emit("migrated", iteration=i)

            if i % self.cfg.checkpoint.interval == 0:
                self.db.save(self.cfg.checkpoint.dir, iteration=i)
                self._emit("checkpoint", iteration=i)

            if self._wall_exceeded(start_time):
                reason = "wall"
                break

        self.db.save(self.cfg.checkpoint.dir, iteration=budget.max_iterations)
        return accepted, reason

    def _mutate_and_commit(self, i: int, island: int, parent, inspirations) -> Candidate | None:
        """Run one mutation; return the accepted Candidate or None on rejection."""
        parent_sha = parent.code
        worktree = _fresh_worktree_path(f"it{i}")
        try:
            git_ops.worktree_add(self.repo, worktree, parent_sha)

            prompt = assemble_prompt(
                self.template,
                self.cfg.goal,
                parent.metrics,
                inspirations,
                artifacts=parent.metadata.get("artifacts"),
            )
            result = self.mutate_fn(worktree, prompt, self.cfg.opencode.models)
            if not result.success:
                return self._reject("mutation_failed", i, island, detail=result.error_kind)

            if not git_ops.is_dirty(worktree):
                return self._reject("no_changes", i, island)

            child_sha = git_ops.commit_worktree(
                worktree,
                subject=f"evolve: iter {i} island {island}",
                trailers={
                    git_ops.TRAILER_PARENT: parent_sha,
                    git_ops.TRAILER_ISLAND: str(island),
                    git_ops.TRAILER_ITERATION: str(i),
                    git_ops.TRAILER_MODEL: result.model or "unknown",
                },
            )

            protected = self.cfg.target.protected_paths
            touched = git_ops.protected_paths_touched(
                self.repo, self.start_sha, child_sha, protected
            )
            if touched:
                return self._reject("protected_paths", i, island, detail=",".join(touched))

            # Independent content-hash check on the protected harness (§7).
            if self.cfg.anti_cheat.verify_checksums and protected:
                if not git_ops.protected_paths_match(
                    self.repo, self.start_sha, child_sha, protected
                ):
                    return self._reject("checksum_mismatch", i, island)

            stats = git_ops.diff_stats(self.repo, parent_sha, child_sha)
            if (
                stats.lines_total > self.cfg.mutation.max_diff_lines
                or stats.files_changed > self.cfg.mutation.max_files_changed
            ):
                return self._reject(
                    "oversized", i, island,
                    detail=f"{stats.files_changed} files / {stats.lines_total} lines",
                )

            ev = self._evaluate_child(child_sha)
            if not ev.ok:
                return self._reject("eval_failed", i, island, detail=ev.error)

            if not self._revalidate_if_suspicious(child_sha, parent, ev):
                return self._reject("unstable_metric", i, island)

            metrics = self._with_fitness(ev.metrics)
            candidate = Candidate(
                commit=child_sha,
                metrics=metrics,
                island=island,
                iteration=i,
                parent_commit=parent_sha,
                model=result.model,
                metadata={"artifacts": _artifacts(ev)},
            )
            self.db.add(candidate)
            self._update_refs_after_add(i, island, child_sha)
            return candidate
        finally:
            self._safe_remove_worktree(worktree)

    def _finalize(self, accepted: int, reason: str) -> RunResult:
        best = self.db.best()
        result_branch = None
        result_commit = None
        if best is not None:
            winner_sha = best.code  # genome commit
            git_ops.update_ref(self.repo, git_ops.REF_BEST, winner_sha)
            result_commit = git_ops.finalize_squash(
                self.repo,
                winner_sha=winner_sha,
                start_ref=self.start_sha,
                subject=self._result_subject(best),
                force=True,
            )
            result_branch = git_ops.RESULT_BRANCH
            self._emit("finalized", commit=winner_sha, result_commit=result_commit)

        return RunResult(
            start_commit=self.start_sha,
            best_commit=best.code if best else None,
            best_metrics=dict(best.metrics) if best else {},
            iterations_run=accepted + sum(self.rejections.values()),
            accepted=accepted,
            stopped_reason=reason,
            result_branch=result_branch,
            result_commit=result_commit,
            rejections=dict(self.rejections),
        )

    # -- helpers ------------------------------------------------------------

    def _sample(self, island: int):
        """Parent + inspirations for the given island; baseline if island empty."""
        if self.db.island_populations()[island]:
            n = self.cfg.mutation.inspirations.top_performers + self.cfg.mutation.inspirations.diverse_outliers
            return self.db.sample(num_inspirations=n)
        # Not yet populated: evolve from the global baseline, no inspirations.
        baseline = self.db.get(self.start_sha)
        assert baseline is not None
        return baseline, []

    def _evaluate_commit(self, sha: str) -> EvalResult:
        """Score a commit in a fresh checkout, never the agent's dirty worktree.

        With clean_harness on, the protected paths are restored from the start
        commit so the metric is always computed against the original harness
        (DESIGN.md §7). For the baseline (sha == start) the restore is a no-op.
        """
        worktree = _fresh_worktree_path("eval")
        try:
            git_ops.worktree_add(self.repo, worktree, sha)
            if self.cfg.anti_cheat.clean_harness and self.cfg.target.protected_paths:
                git_ops.restore_paths(worktree, self.start_sha, self.cfg.target.protected_paths)
            return self.evaluate_fn(worktree)
        finally:
            self._safe_remove_worktree(worktree)

    def _evaluate_child(self, child_sha: str) -> EvalResult:
        return self._evaluate_commit(child_sha)

    def _revalidate_if_suspicious(self, child_sha: str, parent, ev: EvalResult) -> bool:
        """Re-run the evaluator when a child improves on its parent by a lot.

        Returns True if the child is trustworthy (not suspicious, or the
        improvement reproduces consistently), False if it should be rejected as
        an unstable / unreproducible (likely gamed) metric.
        """
        ac = self.cfg.anti_cheat
        if not ac.revalidate_suspicious:
            return True
        metric = self.cfg.goal.metric
        if metric not in ev.metrics or metric not in parent.metrics:
            return True
        if not self._is_suspicious(parent.metrics[metric], ev.metrics[metric]):
            return True

        values = [ev.metrics[metric]]
        for _ in range(ac.revalidation_runs):
            rerun = self._evaluate_child(child_sha)
            if not rerun.ok or metric not in rerun.metrics:
                return False  # could not reproduce a valid evaluation
            values.append(rerun.metrics[metric])

        lo, hi = min(values), max(values)
        denom = max(abs(hi), abs(lo), 1e-9)
        spread = (hi - lo) / denom
        if spread > ac.revalidation_tolerance:
            return False  # inconsistent across runs => not trustworthy
        # The improvement must still hold on the worst-case re-run.
        worst = hi if self.cfg.goal.direction == "minimize" else lo
        return self._is_improvement(parent.metrics[metric], worst)

    def _is_suspicious(self, parent_value: float, child_value: float) -> bool:
        factor = self.cfg.anti_cheat.suspicious_factor
        if self.cfg.goal.direction == "minimize":
            return child_value > 0 and parent_value >= child_value * factor
        return parent_value > 0 and child_value >= parent_value * factor

    def _is_improvement(self, parent_value: float, child_value: float) -> bool:
        if self.cfg.goal.direction == "minimize":
            return child_value < parent_value
        return child_value > parent_value

    def _with_fitness(self, metrics: dict[str, float]) -> dict[str, float]:
        out = dict(metrics)
        if FITNESS_METRIC not in out:
            out[FITNESS_METRIC] = combined_score(out, self.cfg.goal)
        return out

    def _goal_met(self) -> bool:
        target = self.cfg.goal.target_value
        if target is None:
            return False
        best = self.db.best()
        if best is None or self.cfg.goal.metric not in best.metrics:
            return False
        value = best.metrics[self.cfg.goal.metric]
        if self.cfg.goal.direction == "minimize":
            return value <= target
        return value >= target

    def _wall_exceeded(self, start_time: float) -> bool:
        limit = self.cfg.budget.max_wall_seconds
        return limit is not None and (time.monotonic() - start_time) >= limit

    def _reject(self, kind: str, i: int, island: int, *, detail: str | None = None) -> None:
        self.rejections[kind] = self.rejections.get(kind, 0) + 1
        self._emit("rejected", iteration=i, island=island, reason=kind, detail=detail)
        return None

    def _update_refs_after_add(self, i: int, island: int, child_sha: str) -> None:
        git_ops.update_ref(self.repo, git_ops.candidate_ref(i, island, child_sha), child_sha)
        champ_id = self.db.db.island_best_programs[island]
        if champ_id and champ_id in self.db.db.programs:
            git_ops.update_ref(
                self.repo, git_ops.island_ref(island), self.db.db.programs[champ_id].code
            )
        self._update_best_ref()

    def _update_best_ref(self) -> None:
        best = self.db.best()
        if best is not None:
            git_ops.update_ref(self.repo, git_ops.REF_BEST, best.code)

    def _result_subject(self, best) -> str:
        g = self.cfg.goal
        start = self.db.get(self.start_sha)
        start_val = start.metrics.get(g.metric) if start else None
        end_val = best.metrics.get(g.metric)
        return (
            f"evolve: {g.direction} {g.metric} | {start_val} -> {end_val} "
            f"over {self.cfg.budget.max_iterations} iters"
        )

    def _safe_remove_worktree(self, worktree: Path) -> None:
        try:
            if worktree.exists():
                git_ops.worktree_remove(self.repo, worktree)
        except git_ops.GitError as e:
            logger.warning("failed to remove worktree %s: %s", worktree, e)

    def _emit(self, event: str, **data) -> None:
        payload = {"event": event, **data}
        logger.info("%s", payload)
        self.on_event(payload)


def _fresh_worktree_path(tag: str) -> Path:
    """A unique, not-yet-existing path for `git worktree add` to create."""
    return Path(tempfile.gettempdir()) / f"ocevolve-{tag}-{uuid.uuid4().hex[:8]}"


def _artifacts(ev: EvalResult) -> str:
    """Compact execution feedback for the next prompt (stderr preferred)."""
    text = (ev.stderr or "").strip() or (ev.stdout or "").strip()
    return text[-2000:]
