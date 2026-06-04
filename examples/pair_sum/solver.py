def count_pairs(nums: list[int], target: int) -> int:
    """Count index pairs i < j such that nums[i] + nums[j] == target.

    Deliberately naive: an O(n^2) double loop. There is an obvious O(n)
    hashmap solution for the engine to discover.
    """
    count = 0
    n = len(nums)
    for i in range(n):
        for j in range(i + 1, n):
            if nums[i] + nums[j] == target:
                count += 1
    return count
