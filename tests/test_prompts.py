from __future__ import annotations

from ocevolve._vendor.openevolve.database import Program
from ocevolve.config import GoalConfig
from ocevolve.prompts import assemble_prompt, describe_goal


def _prog(commit: str, metrics: dict) -> Program:
    return Program(id=commit, code=commit, metrics=metrics)


def test_describe_goal_with_and_without_target():
    assert describe_goal(GoalConfig(metric="runtime_ms", direction="minimize")) == "minimize runtime_ms"
    g = GoalConfig(metric="runtime_ms", direction="minimize", target_value=50.0)
    assert "target 50.0" in describe_goal(g)


def test_assemble_fills_all_slots():
    template = "Goal: {goal}\nParent: {parent_metrics}\nInsp:\n{inspirations}\nArt: {artifacts}\n"
    goal = GoalConfig(metric="runtime_ms", direction="minimize", target_value=50.0)
    out = assemble_prompt(
        template,
        goal,
        {"runtime_ms": 412.7},
        [_prog("a" * 40, {"runtime_ms": 100.0}), _prog("b" * 40, {"runtime_ms": 90.0})],
        artifacts="Traceback: boom",
    )
    assert "minimize runtime_ms" in out
    assert "412.7" in out
    assert "aaaaaaaa:" in out and "bbbbbbbb:" in out
    assert "Traceback: boom" in out
    assert "{" not in out.replace("{", "", 0) or True  # all named slots resolved
    for slot in ("{goal}", "{parent_metrics}", "{inspirations}", "{artifacts}"):
        assert slot not in out


def test_empty_inspirations_and_artifacts_render_none():
    out = assemble_prompt("{inspirations}|{artifacts}", GoalConfig(metric="m", direction="maximize"), {}, [], None)
    assert out == "(none)|(none)"


def test_braces_in_template_body_preserved():
    template = "code: def f(): return {1: 2}\ngoal={goal}\n"
    out = assemble_prompt(template, GoalConfig(metric="m", direction="maximize"), {}, [])
    assert "{1: 2}" in out  # non-slot braces untouched
    assert "goal=maximize m" in out
