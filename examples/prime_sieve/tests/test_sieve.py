import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from sieve import primes_up_to


def test_known_small_primes():
    assert primes_up_to(20) == [2, 3, 5, 7, 11, 13, 17, 19]


def test_count_below_10k():
    assert len(primes_up_to(10_000)) == 1229


def test_handles_edge_cases():
    assert primes_up_to(1) == []
    assert primes_up_to(2) == [2]
