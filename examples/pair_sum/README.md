# Example target: `pair_sum`

`count_pairs(nums, target)` counts index pairs `i < j` with
`nums[i] + nums[j] == target`. The bundled implementation is a naive O(n²)
double loop; the obvious win is an O(n) hashmap pass.

## Files

- `solver.py` — the evolvable code.
- `tests/test_solver.py` — correctness oracle. **Protected.**
- `evaluate.py` — the evaluator. **Protected.** Times the solver and checks it
  against an *independent* O(n) reference computed here, so a child can't fake
  correctness by editing the solver alone.

## Metric contract

Last stdout line is a JSON object with at least:

```json
{"runtime_ms": 812.4, "correctness": 1.0, "code_size_bytes": 332, "combined_score": -812.4}
```

`combined_score` (higher = better) is `-runtime_ms` when correct, a large
negative when not — this is the fitness the engine optimizes.
