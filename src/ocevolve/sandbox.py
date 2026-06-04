"""Execution sandboxes for the evaluator (DESIGN.md §7).

The evaluator runs code the agent produced, so under unattended runs it should
execute isolated from the host. This module abstracts "run a command in a
working directory" behind a `Sandbox`:

- `NoSandbox` runs the command directly on the host (default; current behavior).
- `DockerSandbox` runs it in a container with the working tree bind-mounted and
  the network disabled by default, so a malicious child cannot reach the host
  filesystem or the network during scoring.

Sandboxing the OpenCode *agent* session itself is a larger, separate concern
and is intentionally deferred; this covers the evaluator path.
"""
from __future__ import annotations

import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol, Sequence

from ocevolve.config import Config, SandboxConfig


@dataclass
class ExecResult:
    returncode: int | None
    stdout: str
    stderr: str
    timed_out: bool = False
    error: str | None = None


class Sandbox(Protocol):
    def exec(
        self,
        command: Sequence[str],
        *,
        mount_root: Path,
        rel_workdir: str = ".",
        timeout: int | None = None,
        env: dict[str, str] | None = None,
    ) -> ExecResult: ...


def _run(argv: list[str], timeout: int | None) -> ExecResult:
    try:
        proc = subprocess.run(argv, capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired as e:
        return ExecResult(
            returncode=None,
            stdout=e.stdout if isinstance(e.stdout, str) else "",
            stderr=e.stderr if isinstance(e.stderr, str) else "",
            timed_out=True,
            error=f"timed out after {timeout}s",
        )
    except (FileNotFoundError, OSError) as e:
        return ExecResult(returncode=None, stdout="", stderr="", error=str(e))
    return ExecResult(returncode=proc.returncode, stdout=proc.stdout, stderr=proc.stderr)


class NoSandbox:
    """Run the command directly on the host."""

    def exec(
        self,
        command: Sequence[str],
        *,
        mount_root: Path,
        rel_workdir: str = ".",
        timeout: int | None = None,
        env: dict[str, str] | None = None,
    ) -> ExecResult:
        cwd = mount_root / rel_workdir
        argv = list(command)
        try:
            proc = subprocess.run(
                argv, cwd=str(cwd), capture_output=True, text=True, timeout=timeout, env=_merged_env(env)
            )
        except subprocess.TimeoutExpired as e:
            return ExecResult(
                returncode=None,
                stdout=e.stdout if isinstance(e.stdout, str) else "",
                stderr=e.stderr if isinstance(e.stderr, str) else "",
                timed_out=True,
                error=f"timed out after {timeout}s",
            )
        except (FileNotFoundError, OSError) as e:
            return ExecResult(returncode=None, stdout="", stderr="", error=str(e))
        return ExecResult(returncode=proc.returncode, stdout=proc.stdout, stderr=proc.stderr)


def _merged_env(env: dict[str, str] | None):
    if not env:
        return None
    import os

    merged = os.environ.copy()
    merged.update(env)
    return merged


class DockerSandbox:
    """Run the command inside a `docker run` container.

    The working tree is bind-mounted at /work; the command runs there with the
    network disabled by default. The container is removed after each run.
    """

    def __init__(
        self,
        image: str,
        *,
        network: str = "none",
        memory: str | None = None,
        cpus: float | None = None,
        docker_bin: str = "docker",
        extra_args: Sequence[str] = (),
    ):
        self.image = image
        self.network = network
        self.memory = memory
        self.cpus = cpus
        self.docker_bin = docker_bin
        self.extra_args = list(extra_args)

    def build_argv(
        self,
        command: Sequence[str],
        *,
        mount_root: Path,
        rel_workdir: str = ".",
        env: dict[str, str] | None = None,
    ) -> list[str]:
        container_wd = "/work" if rel_workdir in (".", "", "./") else f"/work/{rel_workdir}"
        argv = [
            self.docker_bin, "run", "--rm",
            "--network", self.network,
            "-v", f"{Path(mount_root).resolve()}:/work",
            "-w", container_wd,
        ]
        if self.memory:
            argv += ["--memory", self.memory]
        if self.cpus is not None:
            argv += ["--cpus", str(self.cpus)]
        for k, v in (env or {}).items():
            argv += ["-e", f"{k}={v}"]
        argv += self.extra_args
        argv.append(self.image)
        argv += list(command)
        return argv

    def exec(
        self,
        command: Sequence[str],
        *,
        mount_root: Path,
        rel_workdir: str = ".",
        timeout: int | None = None,
        env: dict[str, str] | None = None,
    ) -> ExecResult:
        argv = self.build_argv(command, mount_root=mount_root, rel_workdir=rel_workdir, env=env)
        # Give docker a little extra wall-time beyond the inner timeout so the
        # container teardown isn't itself counted as a timeout.
        outer = (timeout + 15) if timeout is not None else None
        return _run(argv, outer)


def docker_available(docker_bin: str = "docker") -> bool:
    if shutil.which(docker_bin) is None:
        return False
    res = _run([docker_bin, "info", "--format", "{{.ServerVersion}}"], timeout=10)
    return res.returncode == 0 and bool(res.stdout.strip())


def build_sandbox(cfg: Config) -> Sandbox:
    s: SandboxConfig = cfg.sandbox
    if not s.enabled or s.kind == "none":
        return NoSandbox()
    if s.kind == "docker":
        if not s.image:
            raise ValueError("sandbox.image is required when sandbox.kind == 'docker'")
        return DockerSandbox(
            image=s.image, network=s.network, memory=s.memory, cpus=s.cpus
        )
    raise NotImplementedError(f"sandbox kind {s.kind!r} is not implemented yet")
