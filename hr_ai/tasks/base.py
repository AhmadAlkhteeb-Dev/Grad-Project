"""Task definitions assembled from the task and feature configuration files."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from typing import Any

from hr_ai.config import AppConfig, TaskConfig


@dataclass(frozen=True)
class Task:
    """Validated runtime view of a modeling task and its metadata."""

    app_config: AppConfig
    feature_definitions: dict[str, dict[str, Any]]
    model_definitions: dict[str, dict[str, Any]]
    threshold_config: dict[str, Any]

    @property
    def config(self) -> TaskConfig:
        """Return the validated task configuration."""
        return self.app_config.task

    @property
    def name(self) -> str:
        """Return the task name."""
        return self.config.name

    @property
    def entity(self) -> str:
        """Return the employee identifier column."""
        return self.config.entity

    @property
    def group_by(self) -> str | None:
        """Return the duplicate-profile grouping column, if configured."""
        return self.config.group_by

    @property
    def label_column(self) -> str:
        """Return the target column name."""
        return self.config.label.column or "left"

    @property
    def label_positive(self) -> str | bool | int | None:
        """Return the target value representing employee attrition."""
        return self.config.label.positive

    @property
    def as_of_date(self) -> date:
        """Return the feature snapshot date."""
        return self.config.as_of_date

    @property
    def features(self) -> list[str]:
        """Return the ordered modeling feature list."""
        return self.config.features

    @property
    def models(self) -> list[str]:
        """Return required model names."""
        return self.config.models

    @property
    def optional_models(self) -> list[str]:
        """Return optional model names."""
        return self.config.optional_models

    @property
    def seed(self) -> int:
        """Return the shared project seed."""
        return self.app_config.seed
