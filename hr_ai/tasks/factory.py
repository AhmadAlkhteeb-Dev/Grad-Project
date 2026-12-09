"""Load task metadata, feature definitions, model spaces, and thresholds."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml

from hr_ai.config import load_config
from hr_ai.tasks.base import Task


def load_task(name: str, project_root: Path | None = None) -> Task:
    """Load a complete task definition and validate referenced feature entries.

    Args:
        name: Task name such as ``attrition``.
        project_root: Optional project root override.

    Raises:
        FileNotFoundError: If a required task configuration is absent.
        ValueError: If metadata files are malformed or inconsistent.
    """
    app = load_config(name, project_root=project_root)
    root = app.project_root
    feature_definitions = _read_mapping(root / "configs" / "features.yaml")
    model_definitions = _read_mapping(root / "configs" / "models.yaml")
    threshold_config = _read_mapping(root / "configs" / "thresholds.yaml")
    missing_features = sorted(set(app.task.features) - set(feature_definitions))
    if missing_features:
        raise ValueError(f"Task {name!r} references undefined features: {missing_features}.")
    missing_models = sorted(set(app.task.models) - set(model_definitions))
    if missing_models:
        raise ValueError(f"Task {name!r} references undefined models: {missing_models}.")
    return Task(
        app_config=app,
        feature_definitions=feature_definitions,
        model_definitions=model_definitions,
        threshold_config=threshold_config,
    )


def _read_mapping(path: Path) -> dict[str, Any]:
    """Read a YAML mapping and reject invalid or missing configuration files.

    Args:
        path: YAML file path.
    """
    if not path.is_file():
        raise FileNotFoundError(f"Configuration file does not exist: {path}")
    try:
        value = yaml.safe_load(path.read_text(encoding="utf-8"))
    except yaml.YAMLError as error:
        raise ValueError(f"Invalid YAML in {path}: {error}") from error
    if not isinstance(value, dict):
        raise TypeError(f"Configuration file must contain a mapping: {path}")
    return value
