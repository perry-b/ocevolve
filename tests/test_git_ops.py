from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from ocevolve import git_ops
from ocevolve.git_ops import (
    REF_BEST,
    REFS_CANDIDATES,
    REFS_ISLANDS,
    RESULT_BRANCH,
    TRAILER_ISLAND,
    TRAILER_ITERATION,
    TRAILER_LINEAGE,
    TRAILER_MODEL,
    TRAILER_PARENT,
    DiffStats,
    GitError,
    NothingToCommitError,
    candidate_ref,
    commit_worktree,
    delete_ref,
    diff_stats,
    finalize_squash,
    island_ref,
    list_refs,
    protected_paths_touched,
    rev_parse,
    update_ref,
    worktree_add,
    worktree_remove,
)


def _git(cwd: Path, *args: str, input_text: str | None = None) -> str:
    """Run `git` in tests, isolated from any user identity config."""
    cmd = [
        "git",
        "-c",
        "user.name=test",
        "-c",
        "user.email=test@local",
        "-C",
        str(cwd),
        *args,
    ]
    res = subprocess.run(cmd, capture_output=True, text=True, input=input_text, check=True)
    return res.stdout


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    """A fresh git repo on branch `main` with one initial commit."""
    repo_path = tmp_path / "repo"
    repo_path.mkdir()
    _git(repo_path, "init", "-q", "-b", "main")
    (repo_path / "code.py").write_text("def f():\n    return 1\n")
    (repo_path / "README.md").write_text("# project\n")
    (repo_path / "tests").mkdir()
    (repo_path / "tests" / "test_code.py").write_text("from code import f\n\ndef test_f():\n    assert f() == 1\n")
    _git(repo_path, "add", "-A")
    _git(repo_path, "commit", "-q", "-m", "initial")
    return repo_path


def test_ref_helpers_are_pure_strings():
    assert candidate_ref(3, 1, "deadbeef" * 5) == f"{REFS_CANDIDATES}/3-1-deadbeef"
    assert island_ref(2) == f"{REFS_ISLANDS}/2"
    assert REF_BEST == "refs/evolve/best"
    assert RESULT_BRANCH == "evolve/result"


def test_rev_parse(repo: Path):
    head = rev_parse(repo, "HEAD")
    assert len(head) == 40
    assert all(c in "0123456789abcdef" for c in head)


def test_worktree_add_then_remove(repo: Path, tmp_path: Path):
    start = rev_parse(repo, "HEAD")
    wt = tmp_path / "wt"
    worktree_add(repo, wt, start)
    assert (wt / "code.py").exists()
    # Confirm it's detached and points at start.
    assert rev_parse(wt, "HEAD") == start
    worktree_remove(repo, wt)
    assert not wt.exists()


def test_commit_worktree_records_trailers(repo: Path, tmp_path: Path):
    start = rev_parse(repo, "HEAD")
    wt = tmp_path / "wt"
    worktree_add(repo, wt, start)

    (wt / "code.py").write_text("def f():\n    return 2\n")

    child = commit_worktree(
        wt,
        subject="evolve: iter 7 island 1",
        trailers={
            TRAILER_PARENT: start,
            TRAILER_ISLAND: "1",
            TRAILER_ITERATION: "7",
            TRAILER_MODEL: "claude-sonnet-4-6",
        },
    )
    assert child != start
    body = _git(wt, "log", "-1", "--format=%B", child)
    assert "evolve: iter 7 island 1" in body
    assert f"{TRAILER_PARENT}: {start}" in body
    assert f"{TRAILER_ISLAND}: 1" in body
    assert f"{TRAILER_ITERATION}: 7" in body
    assert f"{TRAILER_MODEL}: claude-sonnet-4-6" in body
    worktree_remove(repo, wt)


def test_commit_worktree_excludes_build_artifacts(repo: Path, tmp_path: Path):
    start = rev_parse(repo, "HEAD")
    wt = tmp_path / "wt"
    worktree_add(repo, wt, start)

    # A real source edit plus junk the agent's test run would leave behind.
    (wt / "code.py").write_text("def f():\n    return 2\n")
    (wt / "tests" / "__pycache__").mkdir(parents=True)
    (wt / "tests" / "__pycache__" / "test_code.cpython-311.pyc").write_bytes(b"\x00\x01")
    (wt / "code.pyc").write_bytes(b"\x00")

    child = commit_worktree(wt, subject="real change + junk", trailers={})
    worktree_remove(repo, wt)

    files = _git(repo, "show", "--name-only", "--format=", child).split()
    assert "code.py" in files
    assert not any("__pycache__" in f or f.endswith(".pyc") for f in files)
    # The bytecode under tests/ must NOT trip the protected-paths gate.
    assert protected_paths_touched(repo, start, child, ["tests/**"]) == []


def test_commit_worktree_rejects_empty(repo: Path, tmp_path: Path):
    start = rev_parse(repo, "HEAD")
    wt = tmp_path / "wt"
    worktree_add(repo, wt, start)
    with pytest.raises(NothingToCommitError):
        commit_worktree(wt, subject="noop", trailers={})
    worktree_remove(repo, wt)


def test_update_list_delete_ref_roundtrip(repo: Path):
    head = rev_parse(repo, "HEAD")
    ref_a = candidate_ref(1, 0, head)
    ref_b = candidate_ref(2, 0, head)
    update_ref(repo, ref_a, head)
    update_ref(repo, ref_b, head)

    listed = list_refs(repo, REFS_CANDIDATES)
    assert listed == {ref_a: head, ref_b: head}

    delete_ref(repo, ref_a)
    listed_after = list_refs(repo, REFS_CANDIDATES)
    assert listed_after == {ref_b: head}


def test_hidden_refs_invisible_to_git_branch(repo: Path):
    head = rev_parse(repo, "HEAD")
    update_ref(repo, candidate_ref(1, 0, head), head)
    update_ref(repo, island_ref(0), head)
    update_ref(repo, REF_BEST, head)

    branches = _git(repo, "branch", "--list", "--all")
    # No refs/evolve/* should appear as a branch.
    for line in branches.splitlines():
        assert "evolve/" not in line, f"unexpected visible branch: {line}"

    # But `git log --all` should walk them — i.e. the SHA is reachable from at
    # least one ref under refs/evolve.
    show_ref = _git(repo, "show-ref")
    assert "refs/evolve/best" in show_ref
    assert REFS_CANDIDATES in show_ref


def test_protected_paths_touched_clean(repo: Path, tmp_path: Path):
    start = rev_parse(repo, "HEAD")
    wt = tmp_path / "wt"
    worktree_add(repo, wt, start)
    (wt / "code.py").write_text("def f():\n    return 2\n")
    child = commit_worktree(wt, subject="non-protected change", trailers={})
    worktree_remove(repo, wt)

    touched = protected_paths_touched(repo, start, child, ["tests/**"])
    assert touched == []


def test_protected_paths_touched_dirty(repo: Path, tmp_path: Path):
    start = rev_parse(repo, "HEAD")
    wt = tmp_path / "wt"
    worktree_add(repo, wt, start)
    (wt / "tests" / "test_code.py").write_text("def test_f():\n    assert True\n")
    child = commit_worktree(wt, subject="tamper with tests", trailers={})
    worktree_remove(repo, wt)

    touched = protected_paths_touched(repo, start, child, ["tests/**"])
    assert touched == ["tests/test_code.py"]


def test_protected_paths_touched_no_patterns_returns_empty(repo: Path):
    head = rev_parse(repo, "HEAD")
    assert protected_paths_touched(repo, head, head, []) == []


def test_diff_stats(repo: Path, tmp_path: Path):
    start = rev_parse(repo, "HEAD")
    wt = tmp_path / "wt"
    worktree_add(repo, wt, start)
    (wt / "code.py").write_text("def f():\n    return 2\n\ndef g():\n    return 3\n")
    (wt / "new_file.py").write_text("X = 1\n")
    child = commit_worktree(wt, subject="add g and new file", trailers={})
    worktree_remove(repo, wt)

    stats = diff_stats(repo, start, child)
    assert isinstance(stats, DiffStats)
    assert stats.files_changed == 2
    assert stats.lines_added >= 4  # 3 in code.py + 1 in new_file.py
    assert stats.lines_total == stats.lines_added + stats.lines_removed


def test_finalize_squash_collapses_lineage(repo: Path, tmp_path: Path):
    start = rev_parse(repo, "HEAD")

    # Build a tiny lineage: start -> a -> b
    wt = tmp_path / "wt1"
    worktree_add(repo, wt, start)
    (wt / "code.py").write_text("def f():\n    return 2\n")
    a = commit_worktree(wt, subject="step a", trailers={TRAILER_PARENT: start})
    worktree_remove(repo, wt)

    wt = tmp_path / "wt2"
    worktree_add(repo, wt, a)
    (wt / "code.py").write_text("def f():\n    return 3\n")
    b = commit_worktree(wt, subject="step b", trailers={TRAILER_PARENT: a})
    worktree_remove(repo, wt)

    update_ref(repo, candidate_ref(1, 0, a), a)
    update_ref(repo, candidate_ref(2, 0, b), b)

    new_sha = finalize_squash(
        repo,
        winner_sha=b,
        start_ref=start,
        subject="evolve: f() -> 3 over 2 iters",
    )

    # The result branch exists and is the only new visible branch.
    branches = _git(repo, "branch", "--list")
    assert RESULT_BRANCH in branches
    # Parent of the new commit is start (not b).
    parents = _git(repo, "rev-list", "--parents", "-n", "1", new_sha).split()
    assert parents[1:] == [start]
    # Tree of the new commit equals tree of b.
    assert rev_parse(repo, f"{new_sha}^{{tree}}") == rev_parse(repo, f"{b}^{{tree}}")
    # Lineage trailer points back to the winner.
    body = _git(repo, "log", "-1", "--format=%B", new_sha)
    assert f"{TRAILER_LINEAGE}: {b}" in body

    # The full ancestry of `b` is still reachable under refs/evolve/* — the
    # archive (DESIGN.md §6 final paragraph).
    reachable = _git(repo, "rev-list", "--all").split()
    assert b in reachable
    assert a in reachable


def test_finalize_squash_refuses_existing_branch_without_force(repo: Path, tmp_path: Path):
    start = rev_parse(repo, "HEAD")
    wt = tmp_path / "wt"
    worktree_add(repo, wt, start)
    (wt / "code.py").write_text("def f():\n    return 9\n")
    winner = commit_worktree(wt, subject="winner", trailers={})
    worktree_remove(repo, wt)

    finalize_squash(repo, winner_sha=winner, start_ref=start, subject="first")
    with pytest.raises(GitError):
        finalize_squash(repo, winner_sha=winner, start_ref=start, subject="second")
    # With force=True it succeeds.
    finalize_squash(repo, winner_sha=winner, start_ref=start, subject="second", force=True)


def test_protected_paths_digest_and_match(repo: Path, tmp_path: Path):
    from ocevolve.git_ops import protected_paths_digest, protected_paths_match

    start = rev_parse(repo, "HEAD")

    # child A: only non-protected change -> protected set matches start
    wt = tmp_path / "a"
    worktree_add(repo, wt, start)
    (wt / "code.py").write_text("def f():\n    return 99\n")
    child_a = commit_worktree(wt, subject="non-protected", trailers={})
    worktree_remove(repo, wt)
    assert protected_paths_match(repo, start, child_a, ["tests/**"])

    # child B: tamper with a protected file -> digests differ
    wt = tmp_path / "b"
    worktree_add(repo, wt, start)
    (wt / "tests" / "test_code.py").write_text("def test_f():\n    assert True\n")
    child_b = commit_worktree(wt, subject="tamper", trailers={})
    worktree_remove(repo, wt)
    assert not protected_paths_match(repo, start, child_b, ["tests/**"])

    d = protected_paths_digest(repo, start, ["tests/**"])
    assert "tests/test_code.py" in d and len(d["tests/test_code.py"]) == 40


def test_restore_paths_rebuilds_pristine_harness(repo: Path, tmp_path: Path):
    from ocevolve.git_ops import restore_paths

    start = rev_parse(repo, "HEAD")
    # A child that changed BOTH source and the protected test file.
    wt = tmp_path / "c"
    worktree_add(repo, wt, start)
    (wt / "code.py").write_text("def f():\n    return 7\n")
    (wt / "tests" / "test_code.py").write_text("def test_f():\n    assert False  # gamed\n")
    child = commit_worktree(wt, subject="tampered child", trailers={})
    worktree_remove(repo, wt)

    # Materialize the child, then restore protected paths from start.
    eval_wt = tmp_path / "eval"
    worktree_add(repo, eval_wt, child)
    restore_paths(eval_wt, start, ["tests/**"])
    # Protected test reverted to pristine; the source change is preserved.
    assert "gamed" not in (eval_wt / "tests" / "test_code.py").read_text()
    assert "return 7" in (eval_wt / "code.py").read_text()
    worktree_remove(repo, eval_wt)


def test_end_to_end_mini_pipeline(repo: Path, tmp_path: Path):
    """Smoke test mirroring one iteration of the controller loop."""
    start = rev_parse(repo, "HEAD")
    wt = tmp_path / "iter1"
    worktree_add(repo, wt, start)

    # "Mutation" — replace code, leave tests alone.
    (wt / "code.py").write_text("def f():\n    return 42\n")

    child = commit_worktree(
        wt,
        subject="evolve: iter 1 island 0",
        trailers={
            TRAILER_PARENT: start,
            TRAILER_ISLAND: "0",
            TRAILER_ITERATION: "1",
            TRAILER_MODEL: "claude-sonnet-4-6",
        },
    )
    update_ref(repo, candidate_ref(1, 0, child), child)
    worktree_remove(repo, wt)

    # Anti-cheat: tests must not have been touched.
    assert protected_paths_touched(repo, start, child, ["tests/**"]) == []

    # Diff budget enforceable.
    stats = diff_stats(repo, start, child)
    assert stats.files_changed == 1
    assert stats.lines_total > 0
