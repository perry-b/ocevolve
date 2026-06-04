from __future__ import annotations

import sys
from pathlib import Path

import pytest

from ocevolve.config import (
    CheckpointConfig,
    Config,
    EvaluatorConfig,
    FeatureDim,
    GoalConfig,
    MapElitesConfig,
    ModelChoice,
    MutationConfig,
    OpenCodeConfig,
    SandboxConfig,
    TargetConfig,
)
from ocevolve.evaluator import run_evaluator
from ocevolve.sandbox import (
    DockerSandbox,
    NoSandbox,
    build_sandbox,
    docker_available,
)

DOCKER = docker_available()


def make_config(tmp_path: Path) -> Config:
    return Config(
        target=TargetConfig(path=tmp_path / "t"),
        goal=GoalConfig(metric="value", direction="minimize"),
        map_elites=MapElitesConfig(features=[FeatureDim(metric="value", bins=5)]),
        mutation=MutationConfig(prompt_template_path=tmp_path / "p.md"),
        opencode=OpenCodeConfig(models=[ModelChoice(provider="fake", name="m")]),
        evaluator=EvaluatorConfig(command=["python", "evaluate.py"]),
        checkpoint=CheckpointConfig(dir=tmp_path / "ckpt"),
    )


def test_nosandbox_runs_command(tmp_path: Path):
    (tmp_path / "hi.py").write_text("print('hello-host')")
    res = NoSandbox().exec([sys.executable, "hi.py"], mount_root=tmp_path, timeout=30)
    assert res.returncode == 0
    assert "hello-host" in res.stdout


def test_nosandbox_timeout(tmp_path: Path):
    (tmp_path / "s.py").write_text("import time; time.sleep(5)")
    res = NoSandbox().exec([sys.executable, "s.py"], mount_root=tmp_path, timeout=1)
    assert res.timed_out


def test_docker_argv_construction():
    sb = DockerSandbox(image="python:3.11-slim", network="none", memory="512m", cpus=1.0)
    argv = sb.build_argv(["python", "evaluate.py"], mount_root=Path("/tmp/wt"), rel_workdir=".")
    assert argv[:3] == ["docker", "run", "--rm"]
    assert "--network" in argv and argv[argv.index("--network") + 1] == "none"
    assert "-v" in argv and ":/work" in argv[argv.index("-v") + 1]
    assert argv[argv.index("-w") + 1] == "/work"
    assert "--memory" in argv and "512m" in argv
    assert "--cpus" in argv and "1.0" in argv
    assert argv[-3:] == ["python:3.11-slim", "python", "evaluate.py"]


def test_docker_argv_nested_workdir():
    sb = DockerSandbox(image="img")
    argv = sb.build_argv(["./run"], mount_root=Path("/tmp/wt"), rel_workdir="sub/dir")
    assert argv[argv.index("-w") + 1] == "/work/sub/dir"


def test_build_sandbox_dispatch(tmp_path: Path):
    repo = tmp_path / "t"
    cfg = make_config(tmp_path)
    # disabled -> NoSandbox
    assert isinstance(build_sandbox(cfg), NoSandbox)
    # docker without image -> error
    cfg.sandbox = SandboxConfig(enabled=True, kind="docker", image=None)
    with pytest.raises(ValueError):
        build_sandbox(cfg)
    # docker with image -> DockerSandbox
    cfg.sandbox = SandboxConfig(enabled=True, kind="docker", image="python:3.11-slim")
    assert isinstance(build_sandbox(cfg), DockerSandbox)
    # e2b -> not implemented yet
    cfg.sandbox = SandboxConfig(enabled=True, kind="e2b")
    with pytest.raises(NotImplementedError):
        build_sandbox(cfg)


# --- live docker (gated) ---------------------------------------------------

requires_docker = pytest.mark.skipif(not DOCKER, reason="docker daemon not available")


@requires_docker
def test_docker_exec_live(tmp_path: Path):
    (tmp_path / "p.py").write_text("print('in-container')")
    sb = DockerSandbox(image="python:3.11-slim", network="none")
    res = sb.exec(["python", "p.py"], mount_root=tmp_path, timeout=60)
    assert res.returncode == 0, res.stderr
    assert "in-container" in res.stdout


@requires_docker
def test_evaluator_through_docker_live(tmp_path: Path):
    """Run the real prime_sieve evaluator inside a network-less container."""
    src = Path(__file__).resolve().parents[1] / "examples" / "prime_sieve"
    (tmp_path / "sieve.py").write_text((src / "sieve.py").read_text())
    (tmp_path / "evaluate.py").write_text((src / "evaluate.py").read_text())
    from ocevolve.config import EvaluatorConfig

    sb = DockerSandbox(image="python:3.11-slim", network="none")
    cfg = EvaluatorConfig(command=["python", "evaluate.py"], timeout_seconds=120)
    res = run_evaluator(cfg, tmp_path, sandbox=sb)
    assert res.ok, res.error
    assert res.metrics["correctness"] == 1.0
    assert res.metrics["runtime_ms"] > 0
    assert "combined_score" in res.metrics
