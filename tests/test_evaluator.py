from __future__ import annotations

import sys
from pathlib import Path

from ocevolve.config import EvaluatorConfig
from ocevolve.evaluator import run_evaluator


def _write(path: Path, body: str) -> None:
    path.write_text(body)


def test_parses_last_stdout_json_line(tmp_path: Path):
    _write(
        tmp_path / "ev.py",
        "print('noise line')\nimport json\nprint(json.dumps({'runtime_ms': 12.5, 'ok': True}))\n",
    )
    cfg = EvaluatorConfig(command=[sys.executable, "ev.py"])
    res = run_evaluator(cfg, tmp_path)
    assert res.ok
    assert res.metrics["runtime_ms"] == 12.5
    assert "ok" not in res.metrics  # booleans are dropped


def test_reads_file_output(tmp_path: Path):
    _write(
        tmp_path / "ev.py",
        "import json; open('out.json','w').write(json.dumps({'score': 3}))\n",
    )
    cfg = EvaluatorConfig(
        command=[sys.executable, "ev.py"], output="file", output_path=Path("out.json")
    )
    res = run_evaluator(cfg, tmp_path)
    assert res.ok and res.metrics["score"] == 3.0


def test_nonzero_exit_still_parses_metrics(tmp_path: Path):
    _write(
        tmp_path / "ev.py",
        "import json,sys; print(json.dumps({'runtime_ms': 9})); sys.exit(1)\n",
    )
    cfg = EvaluatorConfig(command=[sys.executable, "ev.py"])
    res = run_evaluator(cfg, tmp_path)
    assert res.ok  # metrics obtained even though the process exited nonzero
    assert res.returncode == 1
    assert res.metrics["runtime_ms"] == 9.0


def test_no_metrics_is_not_ok(tmp_path: Path):
    _write(tmp_path / "ev.py", "print('not json at all')\n")
    cfg = EvaluatorConfig(command=[sys.executable, "ev.py"])
    res = run_evaluator(cfg, tmp_path)
    assert not res.ok and res.error


def test_timeout(tmp_path: Path):
    _write(tmp_path / "ev.py", "import time; time.sleep(5)\n")
    cfg = EvaluatorConfig(command=[sys.executable, "ev.py"], timeout_seconds=1)
    res = run_evaluator(cfg, tmp_path)
    assert not res.ok and "timed out" in (res.error or "")


def test_missing_command(tmp_path: Path):
    cfg = EvaluatorConfig(command=["definitely-not-a-real-binary-xyz"])
    res = run_evaluator(cfg, tmp_path)
    assert not res.ok and res.error
