# Example target: `prime_sieve`

A deliberately slow primality function with an evaluator that scores it on
runtime, correctness, and code size. Used as the smoke-test target for the
ocevolve engine.

## Layout

- `sieve.py` — the evolvable code. `primes_up_to(n)` uses an O(n²) trial
  division loop; the evolution agent's job is to make it faster while keeping
  the oracle passing.
- `tests/test_sieve.py` — correctness oracle. **Protected**: the engine will
  reject any candidate whose diff touches this file (see DESIGN.md §7).
- `evaluate.py` — the evaluator. Imports `sieve.primes_up_to`, runs the
  oracle, times the function, and prints a single JSON object on stdout.

## Evaluator contract

The engine subprocesses `evaluate.py` (per the `evaluator.command` config) and
reads the last line of stdout. That line must be a JSON object, and at minimum
must contain the metric named in `goal.metric`. Other keys may be referenced
as MAP-Elites feature dimensions.

For this example the emitted shape is:

```json
{"runtime_ms": 412.7, "correctness": 1.0, "code_size_bytes": 489}
```

Exit code is `0` on a passing run and nonzero on correctness failure; in both
cases a JSON line is still printed so the controller has data to record.

## Try it

```sh
uv run python examples/prime_sieve/evaluate.py
uv run pytest examples/prime_sieve/tests
```
