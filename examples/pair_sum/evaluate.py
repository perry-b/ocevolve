"""Evaluator for the pair_sum target.

Emits a JSON metrics object on the last stdout line:
    runtime_ms       min wall-time of count_pairs over the benchmark input
    correctness      1.0 iff the solver matches an INDEPENDENT reference
    code_size_bytes  size of solver.py
    combined_score   correctness-gated fitness (higher = better)

The ground-truth reference lives here, inside the protected evaluator, and is
computed by a different algorithm than the target, so a child cannot game the
metric by editing the solver alone (DESIGN.md §7).
"""
from __future__ import annotations

import json
import random
import sys
import time
from collections import Counter
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

from solver import count_pairs  # noqa: E402


def _reference(nums: list[int], target: int) -> int:
    """Independent O(n) ground truth (hashmap), used only to check correctness."""
    counts = Counter(nums)
    total = 0
    for value, n in counts.items():
        complement = target - value
        if complement == value:
            total += n * (n - 1) // 2
        elif value < complement and complement in counts:
            total += n * counts[complement]
    return total


def _make_input(seed: int, n: int) -> tuple[list[int], int]:
    rng = random.Random(seed)
    return [rng.randint(0, n) for _ in range(n)], n


CORRECTNESS_CASES = [(1, 200), (2, 250), (3, 300)]
BENCH_SEED, BENCH_N, REPEATS = 99, 3000, 3


def check_correctness() -> bool:
    for seed, n in CORRECTNESS_CASES:
        nums, target = _make_input(seed, n)
        if count_pairs(nums, target) != _reference(nums, target):
            return False
    if count_pairs([1, 2, 3, 4], 5) != 2:
        return False
    if count_pairs([2, 2, 2, 2], 4) != 6:
        return False
    return True


def time_solver() -> float:
    nums, target = _make_input(BENCH_SEED, BENCH_N)
    best = float("inf")
    for _ in range(REPEATS):
        t0 = time.perf_counter()
        count_pairs(nums, target)
        best = min(best, (time.perf_counter() - t0) * 1000.0)
    return best


def main() -> int:
    correct = False
    runtime_ms = 0.0
    try:
        correct = check_correctness()
        if correct:
            runtime_ms = time_solver()
    except Exception:
        correct = False

    combined_score = -runtime_ms if correct else -1e12
    print(
        json.dumps(
            {
                "runtime_ms": round(runtime_ms, 3),
                "correctness": 1.0 if correct else 0.0,
                "code_size_bytes": (HERE / "solver.py").stat().st_size,
                "combined_score": round(combined_score, 3),
            }
        )
    )
    return 0 if correct else 1


if __name__ == "__main__":
    raise SystemExit(main())
