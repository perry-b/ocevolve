"""Git primitives for ocevolve.

The commit DAG IS the evolution tree (DESIGN.md §6). This module exposes the
narrow set of git operations the controller needs:

- worktree create/commit/remove against a parent ref
- ref namespacing under refs/evolve/* (hidden from `git branch`)
- protected-path tamper detection (anti-cheat, §7)
- diff size accounting (for oversized-mutation rejection, §5)
- finalize/squash into the visible `evolve/result` branch

The module is intentionally a thin, typed wrapper over `git` subprocess calls.
No GitPython dependency; we use plumbing where it gives us the clearest API.
"""
from __future__ import annotations

import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Sequence

REFS_CANDIDATES = "refs/evolve/candidates"
REFS_ISLANDS = "refs/evolve/islands"
REF_BEST = "refs/evolve/best"
RESULT_BRANCH = "evolve/result"

TRAILER_PARENT = "Evolve-Parent"
TRAILER_ISLAND = "Evolve-Island"
TRAILER_ITERATION = "Evolve-Iteration"
TRAILER_MODEL = "Evolve-Model"
TRAILER_LINEAGE = "Evolve-Lineage"

ENGINE_IDENT_NAME = "ocevolve"
ENGINE_IDENT_EMAIL = "ocevolve@local"

# Build artifacts are not genome and must never enter a candidate commit. An
# agent that runs tests/builds during its session leaves these behind; staging
# them would both pollute the snapshot and cause false-positive protected-path
# hits (e.g. a stray tests/__pycache__/*.pyc matching a "tests/**" guard).
DEFAULT_COMMIT_EXCLUDES = (
    "**/__pycache__/**",
    "**/*.py[cod]",
    "**/.pytest_cache/**",
    "**/.mypy_cache/**",
    "**/.ruff_cache/**",
    "**/.DS_Store",
)


class GitError(RuntimeError):
    def __init__(self, args: list[str], returncode: int, stderr: str):
        super().__init__(f"git {' '.join(args)} exited {returncode}: {stderr}")
        self.args = args
        self.returncode = returncode
        self.stderr = stderr


class NothingToCommitError(GitError):
    pass


@dataclass(frozen=True)
class DiffStats:
    files_changed: int
    lines_added: int
    lines_removed: int

    @property
    def lines_total(self) -> int:
        return self.lines_added + self.lines_removed


def candidate_ref(iteration: int, island: int, sha: str) -> str:
    return f"{REFS_CANDIDATES}/{iteration}-{island}-{sha[:8]}"


def island_ref(k: int) -> str:
    return f"{REFS_ISLANDS}/{k}"


def _run(
    cwd: Path,
    args: list[str],
    *,
    check: bool = True,
    input_text: str | None = None,
    extra_config: list[str] | None = None,
) -> subprocess.CompletedProcess[str]:
    cmd = ["git"]
    if extra_config:
        for kv in extra_config:
            cmd += ["-c", kv]
    cmd += ["-C", str(cwd), *args]
    res = subprocess.run(cmd, capture_output=True, text=True, input=input_text)
    if check and res.returncode != 0:
        raise GitError(args, res.returncode, res.stderr.strip())
    return res


def _run_with_engine_ident(cwd: Path, args: list[str], **kw) -> subprocess.CompletedProcess[str]:
    return _run(
        cwd,
        args,
        extra_config=[
            f"user.name={ENGINE_IDENT_NAME}",
            f"user.email={ENGINE_IDENT_EMAIL}",
        ],
        **kw,
    )


def rev_parse(repo: Path, ref: str) -> str:
    return _run(repo, ["rev-parse", "--verify", ref]).stdout.strip()


def worktree_add(repo: Path, dest: Path, parent_ref: str) -> None:
    """Create a detached-HEAD worktree at `dest` pointing at `parent_ref`."""
    _run(repo, ["worktree", "add", "--detach", str(dest), parent_ref])


def worktree_remove(repo: Path, dest: Path, *, force: bool = True) -> None:
    args = ["worktree", "remove"]
    if force:
        args.append("--force")
    args.append(str(dest))
    _run(repo, args)


def _format_trailers(trailers: dict[str, str]) -> str:
    return "\n".join(f"{k}: {v}" for k, v in trailers.items())


def commit_worktree(
    worktree: Path,
    *,
    subject: str,
    trailers: dict[str, str],
    allow_empty: bool = False,
    exclude_globs: Sequence[str] = DEFAULT_COMMIT_EXCLUDES,
) -> str:
    """Stage all changes in `worktree` and create a commit. Returns child SHA.

    Staging is `git add -A` over the worktree, minus `exclude_globs` (build
    artifacts / caches) via `:(exclude)` pathspecs — so bytecode and similar
    junk never become part of a genome. The user's tracked files and the
    working tree are untouched; this only narrows what gets staged.

    Message format:
        <subject>

        Key: value
        Key: value
        ...

    Raises NothingToCommitError if there are no staged changes and
    allow_empty is False.
    """
    add_args = ["add", "-A", "--", "."]
    add_args += [f":(exclude,glob){g}" for g in exclude_globs]
    _run(worktree, add_args)
    has_changes = _run(worktree, ["diff", "--cached", "--quiet"], check=False).returncode != 0
    if not has_changes and not allow_empty:
        raise NothingToCommitError(["commit"], 1, "no staged changes in worktree")

    message = subject
    if trailers:
        message = f"{subject}\n\n{_format_trailers(trailers)}\n"

    commit_args = ["commit", "-F", "-"]
    if allow_empty:
        commit_args.append("--allow-empty")
    _run_with_engine_ident(worktree, commit_args, input_text=message)
    return rev_parse(worktree, "HEAD")


def update_ref(repo: Path, ref: str, sha: str, *, old_sha: str | None = None) -> None:
    args = ["update-ref", ref, sha]
    if old_sha is not None:
        args.append(old_sha)
    _run(repo, args)


def delete_ref(repo: Path, ref: str) -> None:
    _run(repo, ["update-ref", "-d", ref])


def list_refs(repo: Path, prefix: str) -> dict[str, str]:
    """Return {full_ref_name: sha} for every ref under `prefix`."""
    res = _run(repo, ["for-each-ref", "--format=%(refname) %(objectname)", prefix])
    out: dict[str, str] = {}
    for line in res.stdout.splitlines():
        if not line.strip():
            continue
        name, sha = line.split(" ", 1)
        out[name] = sha
    return out


def protected_paths_touched(
    repo: Path, start_ref: str, child_ref: str, patterns: list[str]
) -> list[str]:
    """Return the protected paths that differ between start_ref and child_ref.

    Empty list ⇒ the candidate did not touch any protected path. Nonempty ⇒
    the candidate must be rejected (DESIGN.md §7).
    """
    if not patterns:
        return []
    args = ["diff", "--name-only", start_ref, child_ref, "--", *patterns]
    res = _run(repo, args)
    return [p for p in res.stdout.splitlines() if p.strip()]


def protected_paths_digest(repo: Path, ref: str, patterns: list[str]) -> dict[str, str]:
    """Map {path: blob_sha} for every tracked file under `patterns` at `ref`.

    The git blob SHA is a content hash, so comparing two refs' digests is an
    independent checksum of the protected harness (DESIGN.md §7), robust to
    tricks that might slip past a name-only diff.
    """
    if not patterns:
        return {}
    # Diff the ref against the empty tree restricted to `patterns`: this reuses
    # the exact same pathspec matching as protected_paths_touched (git diff),
    # and the raw output carries each file's destination blob SHA (a content
    # hash). `ls-tree` is avoided — its pathspec matching for "dir/**" differs.
    empty_tree = _run(repo, ["hash-object", "-t", "tree", "--stdin"], input_text="").stdout.strip()
    res = _run(
        repo,
        ["diff", "--raw", "--abbrev=40", "--no-renames", empty_tree, ref, "--", *patterns],
    )
    out: dict[str, str] = {}
    for line in res.stdout.splitlines():
        if not line.strip():
            continue
        meta, path = line.split("\t", 1)
        # meta: ":<srcmode> <dstmode> <srcsha> <dstsha> <status>"
        dst_sha = meta.split()[3]
        out[path] = dst_sha
    return out


def protected_paths_match(repo: Path, ref_a: str, ref_b: str, patterns: list[str]) -> bool:
    """True if the protected fileset is byte-identical between two refs."""
    return protected_paths_digest(repo, ref_a, patterns) == protected_paths_digest(
        repo, ref_b, patterns
    )


def restore_paths(worktree: Path, from_ref: str, patterns: list[str]) -> None:
    """Overwrite `patterns` in `worktree` with their content at `from_ref`.

    Used to rebuild a pristine evaluation harness: check out the child commit,
    then restore the protected tests/evaluator from the start commit so the
    metric is always computed with the original harness, never the agent's.
    """
    if not patterns:
        return
    pathspecs = [f":(glob){p}" for p in patterns]
    _run(worktree, ["checkout", from_ref, "--", *pathspecs])


def is_dirty(path: Path) -> bool:
    """True if the working tree at `path` has any staged, unstaged, or
    untracked changes. Used to detect an "empty" mutation (the agent ran but
    edited nothing) so the operator can fall back to another model (§5).
    """
    res = _run(path, ["status", "--porcelain"])
    return bool(res.stdout.strip())


def diff_stats(repo: Path, parent_ref: str, child_ref: str) -> DiffStats:
    """Return file/line accounting between two commits.

    Binary files contribute to `files_changed` but not to line counts.
    """
    res = _run(repo, ["diff", "--numstat", parent_ref, child_ref])
    files = 0
    added = 0
    removed = 0
    for line in res.stdout.splitlines():
        parts = line.split("\t")
        if len(parts) != 3:
            continue
        files += 1
        a, r, _path = parts
        if a != "-":
            added += int(a)
        if r != "-":
            removed += int(r)
    return DiffStats(files_changed=files, lines_added=added, lines_removed=removed)


def finalize_squash(
    repo: Path,
    *,
    winner_sha: str,
    start_ref: str,
    subject: str,
    lineage_sha: str | None = None,
    result_branch_name: str = RESULT_BRANCH,
    force: bool = False,
) -> str:
    """Create a single squashed commit whose tree == winner's tree and whose
    parent == start_ref, then point `result_branch_name` at it.

    Returns the new commit SHA. Per DESIGN.md §6 this is the only visible
    branch the engine creates.
    """
    start_sha = rev_parse(repo, start_ref)
    winner_full = rev_parse(repo, winner_sha)
    tree = rev_parse(repo, f"{winner_full}^{{tree}}")

    body_trailers = {TRAILER_LINEAGE: lineage_sha or winner_full}
    message = f"{subject}\n\n{_format_trailers(body_trailers)}\n"

    res = _run_with_engine_ident(
        repo,
        ["commit-tree", tree, "-p", start_sha],
        input_text=message,
    )
    new_sha = res.stdout.strip()

    branch_args = ["branch"]
    if force:
        branch_args.append("-f")
    branch_args += [result_branch_name, new_sha]
    _run(repo, branch_args)
    return new_sha
