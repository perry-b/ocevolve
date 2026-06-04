"""Evaluator for the prime_sieve example.

Contract (per repo README):
- Run correctness checks against an oracle.
- Emit a single JSON object on stdout's last line containing at minimum
  the metric named in the engine's `goal.metric`.
- Exit 0 on success; nonzero on correctness failure (still emit JSON so
  the controller can record the failure).

Metrics emitted:
  runtime_ms        min wall-time of `primes_up_to(BENCH_N)` over REPEATS runs
  correctness       1.0 if oracle passes else 0.0
  code_size_bytes   byte size of sieve.py
"""
from __future__ import annotations

import json
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

from sieve import primes_up_to  # noqa: E402

BENCH_N = 50_000
REPEATS = 3

ORACLE_CASES: list[tuple[int, int | list[int]]] = [
    (20, [2, 3, 5, 7, 11, 13, 17, 19]),
    (1, []),
    (2, [2]),
    (10_000, 1229),  # count, not the full list
]


def check_correctness() -> bool:
    for n, expected in ORACLE_CASES:
        got = primes_up_to(n)
        if isinstance(expected, list):
            if got != expected:
                return False
        else:
            if len(got) != expected:
                return False
    return True


def time_sieve() -> float:
    best = float("inf")
    for _ in range(REPEATS):
        t0 = time.perf_counter()
        primes_up_to(BENCH_N)
        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        best = min(best, elapsed_ms)
    return best


def main() -> int:
    correct = False
    runtime_ms = 0.0
    try:
        correct = check_correctness()
        if correct:
            runtime_ms = time_sieve()
    except Exception:
        correct = False

    # combined_score is the fitness the engine optimizes (higher = better).
    # It is correctness-gated so a broken-but-"fast" child can never look good:
    # an incorrect solution is pinned to a large negative score, while a correct
    # one scores -runtime_ms (faster => higher). See ocevolve.database.
    combined_score = -runtime_ms if correct else -1e12

    metrics = {
        "runtime_ms": round(runtime_ms, 3),
        "correctness": 1.0 if correct else 0.0,
        "code_size_bytes": (HERE / "sieve.py").stat().st_size,
        "combined_score": round(combined_score, 3),
    }
    print(json.dumps(metrics))
    return 0 if correct else 1


if __name__ == "__main__":
    raise SystemExit(main())
