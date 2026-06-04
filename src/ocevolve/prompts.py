"""Assemble the mutation prompt from the user-editable template (DESIGN.md §4, §5).

The template (config `mutation.prompt_template_path`) contains literal slots
`{goal}`, `{parent_metrics}`, `{inspirations}`, `{artifacts}`. We fill them with
explicit string replacement rather than `str.format`, so braces inside template
prose or code examples are preserved.
"""
from __future__ import annotations

import json
from typing import Iterable

from ocevolve._vendor.openevolve.database import Program
from ocevolve.config import GoalConfig

SLOTS = ("goal", "parent_metrics", "inspirations", "artifacts")


def describe_goal(goal: GoalConfig) -> str:
    text = f"{goal.direction} {goal.metric}"
    if goal.target_value is not None:
        text += f" (target {goal.target_value})"
    return text


def _format_metrics(metrics: dict) -> str:
    return json.dumps({k: round(v, 4) if isinstance(v, float) else v for k, v in metrics.items()})


def _format_inspirations(inspirations: Iterable[Program]) -> str:
    lines = []
    for p in inspirations:
        # p.code is the genome commit hash (p.id may be a migrant UUID).
        lines.append(f"- {p.code[:8]}: {_format_metrics(p.metrics)}")
    return "\n".join(lines) if lines else "(none)"


def assemble_prompt(
    template: str,
    goal: GoalConfig,
    parent_metrics: dict,
    inspirations: Iterable[Program],
    artifacts: str | None = None,
) -> str:
    values = {
        "goal": describe_goal(goal),
        "parent_metrics": _format_metrics(parent_metrics),
        "inspirations": _format_inspirations(inspirations),
        "artifacts": artifacts.strip() if artifacts and artifacts.strip() else "(none)",
    }
    out = template
    for slot, value in values.items():
        out = out.replace("{" + slot + "}", value)
    return out
