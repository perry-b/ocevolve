import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from solver import count_pairs


def test_basic_pairs():
    # (1,4) and (2,3) sum to 5
    assert count_pairs([1, 2, 3, 4], 5) == 2


def test_duplicates_count_all_index_pairs():
    # every pair of the four 2s sums to 4 -> C(4,2) = 6
    assert count_pairs([2, 2, 2, 2], 4) == 6


def test_edge_cases():
    assert count_pairs([], 5) == 0
    assert count_pairs([5], 5) == 0
    assert count_pairs([0, 0], 0) == 1
