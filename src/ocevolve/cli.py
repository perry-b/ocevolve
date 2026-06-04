from __future__ import annotations

import argparse
import sys
from pathlib import Path

import yaml
from pydantic import ValidationError

from ocevolve import __version__
from ocevolve.config import Config, load_config


def _summarize(cfg: Config) -> str:
    feats = ", ".join(f"{f.metric}({f.bins})" for f in cfg.map_elites.features)
    models = ", ".join(f"{m.provider}/{m.name}" for m in cfg.opencode.models)
    return (
        f"target:         {cfg.target.path} @ {cfg.target.start_ref}\n"
        f"goal:           {cfg.goal.direction} {cfg.goal.metric}"
        + (f" (target={cfg.goal.target_value})" if cfg.goal.target_value is not None else "")
        + "\n"
        f"budget:         {cfg.budget.max_iterations} iters"
        + (f", {cfg.budget.max_wall_seconds}s wall" if cfg.budget.max_wall_seconds else "")
        + "\n"
        f"islands:        {cfg.islands.count} x pop {cfg.islands.population_size}, "
        f"migrate every {cfg.islands.migration_interval} @ rate {cfg.islands.migration_rate}\n"
        f"map-elites:     {feats}\n"
        f"mutation:       max_diff_lines={cfg.mutation.max_diff_lines}, "
        f"max_files_changed={cfg.mutation.max_files_changed}, "
        f"prompt={cfg.mutation.prompt_template_path}\n"
        f"opencode:       {cfg.opencode.host}:{cfg.opencode.port}; models=[{models}]\n"
        f"evaluator:      {' '.join(cfg.evaluator.command)} (cwd={cfg.evaluator.cwd_relative_to_target})\n"
        f"checkpoint:     {cfg.checkpoint.dir} every {cfg.checkpoint.interval} iters\n"
        f"sandbox:        {'on:' + cfg.sandbox.kind if cfg.sandbox.enabled else 'off'}"
    )


def _cmd_validate(args: argparse.Namespace) -> int:
    path = Path(args.config)
    try:
        cfg = load_config(path)
    except FileNotFoundError:
        print(f"config not found: {path}", file=sys.stderr)
        return 2
    except ValidationError as e:
        print(f"invalid config: {path}", file=sys.stderr)
        print(e, file=sys.stderr)
        return 1
    except (ValueError, yaml.YAMLError) as e:
        print(f"invalid config: {path}\n{e}", file=sys.stderr)
        return 1
    print(f"ok: {path}")
    print(_summarize(cfg))
    return 0


def _cmd_run(args: argparse.Namespace) -> int:
    import logging

    from ocevolve.controller import EvolutionController

    path = Path(args.config)
    try:
        cfg = load_config(path)
    except FileNotFoundError:
        print(f"config not found: {path}", file=sys.stderr)
        return 2
    except (ValidationError, ValueError, yaml.YAMLError) as e:
        print(f"invalid config: {path}\n{e}", file=sys.stderr)
        return 1

    logging.basicConfig(
        level=logging.INFO if not args.quiet else logging.WARNING,
        format="%(message)s",
    )

    def _print_event(e: dict) -> None:
        print(_format_event(e))

    controller = EvolutionController(cfg, on_event=None if args.quiet else _print_event)
    try:
        result = controller.run()
    except RuntimeError as e:
        print(f"run failed: {e}", file=sys.stderr)
        return 1

    print("\n=== run complete ===")
    print(f"stopped:    {result.stopped_reason}")
    print(f"iterations: {result.iterations_run} ({result.accepted} accepted)")
    if result.rejections:
        print(f"rejections: {result.rejections}")
    print(f"start:      {result.start_commit[:12] if result.start_commit else '-'}")
    print(f"best:       {result.best_commit[:12] if result.best_commit else '-'} {result.best_metrics}")
    if result.result_branch:
        print(f"result:     {result.result_branch} ({result.result_commit[:12]})")
    return 0


def _format_event(e: dict) -> str:
    kind = e.get("event", "?")
    rest = {k: v for k, v in e.items() if k not in ("event", "metrics", "artifacts")}
    line = f"[{kind}] " + " ".join(f"{k}={v}" for k, v in rest.items())
    if "metrics" in e:
        line += f" metrics={e['metrics']}"
    return line


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="ocevolve",
        description="Evolutionary code optimizer driven by agentic OpenCode mutations.",
    )
    p.add_argument("--version", action="version", version=f"ocevolve {__version__}")
    sub = p.add_subparsers(dest="command", required=True)

    v = sub.add_parser("validate", help="Validate a config file against the schema.")
    v.add_argument("--config", "-c", required=True, help="Path to a YAML config file.")
    v.set_defaults(func=_cmd_validate)

    r = sub.add_parser("run", help="Run the evolution loop against a config.")
    r.add_argument("--config", "-c", required=True, help="Path to a YAML config file.")
    r.add_argument("--quiet", "-q", action="store_true", help="Suppress per-event output.")
    r.set_defaults(func=_cmd_run)

    return p


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return args.func(args)
