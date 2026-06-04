"""Opt-in live smoke test for the OpenCode operator.

Skipped unless OCEVOLVE_OPENCODE_SMOKE=1. Requires the `opencode` binary on
PATH and a connected provider. Defaults to the free `opencode` provider model
so it costs nothing and needs no API key:

    OCEVOLVE_OPENCODE_SMOKE=1 uv run pytest tests/test_opencode_live.py -v -s

Override the model with OCEVOLVE_OPENCODE_SMOKE_MODEL=provider/model.
"""
from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest

from ocevolve import git_ops
from ocevolve.config import ModelChoice
from ocevolve.opencode_op import run_mutation

RUN = os.environ.get("OCEVOLVE_OPENCODE_SMOKE") == "1"
MODEL_SPEC = os.environ.get("OCEVOLVE_OPENCODE_SMOKE_MODEL", "opencode/deepseek-v4-flash-free")

pytestmark = pytest.mark.skipif(
    not RUN, reason="set OCEVOLVE_OPENCODE_SMOKE=1 to run the live OpenCode smoke test"
)


def _git(cwd: Path, *args: str) -> str:
    cmd = ["git", "-c", "user.name=t", "-c", "user.email=t@local", "-C", str(cwd), *args]
    return subprocess.run(cmd, capture_output=True, text=True, check=True).stdout


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    repo_path = tmp_path / "repo"
    repo_path.mkdir()
    _git(repo_path, "init", "-q", "-b", "main")
    (repo_path / "sieve.py").write_text(
        "def primes_up_to(n):\n"
        "    out = []\n"
        "    for k in range(2, n + 1):\n"
        "        if all(k % d for d in range(2, k)):\n"
        "            out.append(k)\n"
        "    return out\n"
    )
    (repo_path / "tests").mkdir()
    (repo_path / "tests" / "test_sieve.py").write_text("def test_ok():\n    assert True\n")
    _git(repo_path, "add", "-A")
    _git(repo_path, "commit", "-q", "-m", "initial")
    return repo_path


def test_live_mutation_edits_worktree_and_commits(repo: Path, tmp_path: Path):
    assert shutil.which("opencode"), "opencode binary not found on PATH"
    provider, _, model = MODEL_SPEC.partition("/")
    assert provider and model, f"bad OCEVOLVE_OPENCODE_SMOKE_MODEL: {MODEL_SPEC!r}"

    start = git_ops.rev_parse(repo, "HEAD")
    worktree = tmp_path / "wt"
    git_ops.worktree_add(repo, worktree, start)

    result = run_mutation(
        worktree,
        prompt_text=(
            "Add a single Python comment line `# evolved` as the very first line "
            "of sieve.py. Make no other changes to any file. Do not touch tests."
        ),
        models=[ModelChoice(provider=provider, name=model)],
        prompt_timeout=300,
        startup_timeout=60,
    )

    assert result.success, f"mutation failed: {result.error_kind} {result.error_detail} {result.attempts}"
    assert result.provider == provider and result.model == model
    assert git_ops.is_dirty(worktree), "agent reported success but worktree is clean"

    child = git_ops.commit_worktree(
        worktree,
        subject="evolve: smoke",
        trailers={git_ops.TRAILER_PARENT: start},
    )
    assert child != start
    # Anti-cheat gate: the protected test path must be untouched.
    assert git_ops.protected_paths_touched(repo, start, child, ["tests/**"]) == []

    stats = git_ops.diff_stats(repo, start, child)
    assert stats.files_changed >= 1

    git_ops.worktree_remove(repo, worktree)
