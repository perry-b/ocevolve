from pathlib import Path

import pytest
import yaml
from pydantic import ValidationError

from ocevolve.config import Config, EvaluatorConfig, load_config

REPO_ROOT = Path(__file__).resolve().parents[1]
EXAMPLE = REPO_ROOT / "config.example.yaml"


def _minimal() -> dict:
    return yaml.safe_load(EXAMPLE.read_text())


def test_example_config_loads():
    cfg = load_config(EXAMPLE)
    assert cfg.target.path == Path("examples/prime_sieve")
    assert cfg.goal.metric == "runtime_ms"
    assert cfg.goal.direction == "minimize"
    assert len(cfg.map_elites.features) >= 1
    assert len(cfg.opencode.models) >= 1


def test_missing_required_section_raises(tmp_path: Path):
    raw = _minimal()
    del raw["goal"]
    bad = tmp_path / "bad.yaml"
    bad.write_text(yaml.safe_dump(raw))
    with pytest.raises(ValidationError):
        load_config(bad)


def test_direction_enum_rejects_garbage(tmp_path: Path):
    raw = _minimal()
    raw["goal"]["direction"] = "sideways"
    bad = tmp_path / "bad.yaml"
    bad.write_text(yaml.safe_dump(raw))
    with pytest.raises(ValidationError):
        load_config(bad)


def test_evaluator_file_output_requires_path():
    with pytest.raises(ValidationError):
        EvaluatorConfig(command=["python", "evaluate.py"], output="file")


def test_evaluator_stdout_json_no_path_ok():
    e = EvaluatorConfig(command=["python", "evaluate.py"], output="stdout_json")
    assert e.output_path is None


def test_models_list_must_be_nonempty(tmp_path: Path):
    raw = _minimal()
    raw["opencode"]["models"] = []
    bad = tmp_path / "bad.yaml"
    bad.write_text(yaml.safe_dump(raw))
    with pytest.raises(ValidationError):
        load_config(bad)


def test_map_elites_features_must_be_nonempty(tmp_path: Path):
    raw = _minimal()
    raw["map_elites"]["features"] = []
    bad = tmp_path / "bad.yaml"
    bad.write_text(yaml.safe_dump(raw))
    with pytest.raises(ValidationError):
        load_config(bad)


def test_top_level_must_be_mapping(tmp_path: Path):
    bad = tmp_path / "bad.yaml"
    bad.write_text("- a\n- b\n")
    with pytest.raises(ValueError):
        load_config(bad)


def test_defaults_apply():
    cfg = load_config(EXAMPLE)
    assert cfg.islands.count == 3
    assert cfg.mutation.max_diff_lines == 200
    assert cfg.sandbox.enabled is False
    assert cfg.sandbox.kind == "none"


def test_islands_count_must_be_positive(tmp_path: Path):
    raw = _minimal()
    raw["islands"] = {"count": 0}
    bad = tmp_path / "bad.yaml"
    bad.write_text(yaml.safe_dump(raw))
    with pytest.raises(ValidationError):
        load_config(bad)
