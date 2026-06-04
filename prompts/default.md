# Default mutation prompt (placeholder)

> This template is intentionally a placeholder for M1. The serial controller
> (M5) will load it and substitute the slots below before sending it to the
> OpenCode session. **You are meant to edit this file** to steer the evolution
> for your project.

## Slots the controller will fill

- `{goal}` — the optimization goal (direction + metric + optional target).
- `{parent_metrics}` — the metric bundle for the parent commit being mutated.
- `{inspirations}` — short summaries of top-performer and diverse-outlier
  candidates the sampler picked as context.
- `{artifacts}` — stack traces, profiling output, or prior failure messages
  attached to the parent.

## Draft template

You are improving the code in the working directory to optimize for **{goal}**.

The current candidate's measured metrics are:
{parent_metrics}

For context, here are a few candidates the optimizer has tried:
{inspirations}

Recent execution artifacts:
{artifacts}

Constraints:
- Make ONE focused change. Do not refactor unrelated code.
- Do not modify files under any path the engine has marked protected
  (typically tests and the evaluator).
- Verify the project still passes its tests before finishing.
