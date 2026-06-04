import json
import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
EVAL = REPO_ROOT / "examples" / "prime_sieve" / "evaluate.py"


def test_evaluator_emits_json_metrics():
    result = subprocess.run(
        [sys.executable, str(EVAL)],
        capture_output=True,
        text=True,
        timeout=120,
        cwd=EVAL.parent,
    )
    assert result.returncode == 0, f"evaluator failed: {result.stderr}"
    last = result.stdout.strip().splitlines()[-1]
    metrics = json.loads(last)
    assert set(metrics.keys()) >= {"runtime_ms", "correctness", "code_size_bytes"}
    assert metrics["correctness"] == 1.0
    assert metrics["runtime_ms"] > 0
    assert metrics["code_size_bytes"] > 0
