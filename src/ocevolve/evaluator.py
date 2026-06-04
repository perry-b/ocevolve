"""Run a target project's evaluator and parse its metrics (DESIGN.md §1, §7).

The evaluator is an external command (config `evaluator.command`) run inside a
materialized worktree. By contract it emits a JSON object — on stdout's last
non-empty line (`output: stdout_json`) or to a file (`output: file`) — whose
keys are the metrics. The engine never trusts the evaluator to be fast or
correct about its own integrity; the controller gates protected-path tampering
before calling this, and §6/§7 hardening (clean harness checkout, sandbox) is
layered on in M6.
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path

from ocevolve.config import EvaluatorConfig
from ocevolve.sandbox import NoSandbox, Sandbox


@dataclass
class EvalResult:
    ok: bool
    metrics: dict[str, float] = field(default_factory=dict)
    returncode: int | None = None
    stdout: str = ""
    stderr: str = ""
    error: str | None = None  # set when metrics could not be obtained


def _parse_metrics(stdout: str, eval_cfg: EvaluatorConfig, cwd: Path) -> dict:
    if eval_cfg.output == "file":
        assert eval_cfg.output_path is not None  # enforced by config validator
        path = cwd / eval_cfg.output_path
        return json.loads(path.read_text())
    # stdout_json: the last non-empty line is the metrics object.
    lines = [ln for ln in stdout.splitlines() if ln.strip()]
    if not lines:
        raise ValueError("evaluator produced no stdout")
    return json.loads(lines[-1])


def _coerce_numeric(raw: dict) -> dict[str, float]:
    out: dict[str, float] = {}
    for k, v in raw.items():
        if isinstance(v, bool):
            continue
        if isinstance(v, (int, float)):
            out[k] = float(v)
    return out


def run_evaluator(
    eval_cfg: EvaluatorConfig, workdir: Path, sandbox: Sandbox | None = None
) -> EvalResult:
    """Run the evaluator over `workdir` (via `sandbox`) and parse numeric metrics."""
    sandbox = sandbox or NoSandbox()
    cwd = workdir / eval_cfg.cwd_relative_to_target

    res = sandbox.exec(
        eval_cfg.command,
        mount_root=workdir,
        rel_workdir=eval_cfg.cwd_relative_to_target,
        timeout=eval_cfg.timeout_seconds,
    )
    if res.timed_out:
        return EvalResult(
            ok=False, returncode=None, stdout=res.stdout, stderr=res.stderr,
            error=f"evaluator timed out after {eval_cfg.timeout_seconds}s",
        )
    if res.error and res.returncode is None:
        return EvalResult(ok=False, stdout=res.stdout, stderr=res.stderr,
                          error=f"could not run evaluator: {res.error}")

    try:
        raw = _parse_metrics(res.stdout, eval_cfg, cwd)
    except (ValueError, json.JSONDecodeError, FileNotFoundError) as e:
        return EvalResult(
            ok=False, returncode=res.returncode, stdout=res.stdout, stderr=res.stderr,
            error=f"could not parse evaluator metrics: {e}",
        )

    metrics = _coerce_numeric(raw)
    if not metrics:
        return EvalResult(
            ok=False, returncode=res.returncode, stdout=res.stdout, stderr=res.stderr,
            error="evaluator emitted no numeric metrics",
        )

    return EvalResult(
        ok=True, metrics=metrics, returncode=res.returncode,
        stdout=res.stdout, stderr=res.stderr,
    )
