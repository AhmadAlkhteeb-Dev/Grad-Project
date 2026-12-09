"""Build one leakage-aware feature row per employee for the configured task."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pandas as pd

from hr_ai.data.sources.base import Tables
from hr_ai.features import attendance as _attendance_features
from hr_ai.features import hr_records as _hr_record_features
from hr_ai.features import surveys as _survey_features
from hr_ai.features.registry import get_feature
from hr_ai.tasks.base import Task
from hr_ai.utils.io import atomic_write_json, atomic_write_parquet

_FORBIDDEN_COLUMNS = {
    "age", "gender", "marital_status", "total_working_years", "termination_date",
    "termination_type", "left", "employee_id", "missing_punch",
}


def build_features(
    task: Task,
    tables: Tables,
    as_of: pd.Timestamp,
    *,
    strict: bool = True,
) -> pd.DataFrame:
    """Return one row per employee, indexed by employee ID, with ordered features.

    Pipeline-only features are intentionally omitted from this table and are
    fitted later inside the estimator pipeline.

    Args:
        task: Loaded feature and task configuration.
        tables: Unified employee, attendance, survey, attribute, and performance tables.
        as_of: Snapshot cutoff; records after it are excluded from computation.
        strict: When true, reject entirely missing or constant predictor columns.
    """
    _ = (_attendance_features, _hr_record_features, _survey_features)
    employees = tables.employees.sort_values(task.entity, kind="stable").copy()
    employee_ids = pd.Index(employees[task.entity].astype("int64"), name=task.entity)
    result = pd.DataFrame(index=employee_ids)
    attendance_features: dict[str, pd.Series] | None = None
    for feature_name in task.features:
        definition = task.feature_definitions[feature_name]
        kind = definition["kind"]
        if kind == "pipeline":
            continue
        if kind == "computed":
            if definition.get("module") == "attendance":
                if attendance_features is None:
                    attendance_features = _attendance_features._all_attendance_features(
                        tables, pd.Timestamp(as_of)
                    )
                values = attendance_features[feature_name]
            else:
                values = get_feature(feature_name)(tables, pd.Timestamp(as_of))
            series = values.reindex(employee_ids)
        elif kind == "column":
            table_name = str(definition["table"])
            source_column = str(definition["column"])
            source = getattr(tables, table_name)
            if source_column not in source.columns:
                raise ValueError(f"Feature {feature_name!r} requires missing {table_name}.{source_column}.")
            if task.entity not in source.columns:
                raise ValueError(f"Feature source {table_name} is missing entity column {task.entity!r}.")
            if source[task.entity].duplicated().any():
                raise ValueError(f"Feature source {table_name} has duplicate {task.entity} values.")
            series = source.set_index(task.entity)[source_column].reindex(employee_ids)
        else:
            raise ValueError(f"Feature {feature_name!r} has unsupported kind {kind!r}.")

        if definition["dtype"] == "numeric":
            series = pd.to_numeric(series, errors="coerce").astype("float64")
        elif definition["dtype"] == "categorical":
            series = series.astype("string")
        else:
            raise ValueError(f"Feature {feature_name!r} has unsupported dtype {definition['dtype']!r}.")
        fill_rule = definition.get("fill_when_no_rows")
        if fill_rule == "zero":
            series = series.fillna(0.0)
        result[feature_name] = series.to_numpy()

    if task.group_by:
        if task.group_by != "profile_id":
            raise ValueError(f"Unsupported group column {task.group_by!r} for feature assembly.")
        if "profile_id" not in tables.attributes.columns:
            raise ValueError("Task requires profile_id grouping, but attributes has no profile_id column.")
        profiles = tables.attributes.set_index(task.entity)["profile_id"].reindex(employee_ids)
        result[task.group_by] = profiles.astype("string").to_numpy()

    label_column = task.label_column
    if label_column in employees.columns:
        result[label_column] = employees.set_index(task.entity)[label_column].reindex(employee_ids).to_numpy()

    if len(result) != len(employees):
        raise ValueError("Feature builder must return exactly one row per employee.")
    if result.index.has_duplicates or result.index.isna().any():
        raise ValueError("Feature builder returned duplicate or missing employee IDs.")
    forbidden = sorted(name for name in task.features if name.casefold() in _FORBIDDEN_COLUMNS)
    if forbidden:
        raise ValueError(f"Forbidden target, identifier, or sensitive columns reached the feature table: {forbidden}.")
    if strict:
        for feature_name in task.features:
            if task.feature_definitions[feature_name]["kind"] == "pipeline":
                continue
            column = result[feature_name]
            if column.isna().all():
                raise ValueError(f"Feature {feature_name!r} is entirely missing.")
            if column.nunique(dropna=True) <= 1:
                raise ValueError(f"Feature {feature_name!r} is constant and carries no information.")
    return result


def save_feature_artifacts(features: pd.DataFrame, task: Task, processed_dir: Path) -> None:
    """Save the feature parquet and its typed metadata atomically.

    Args:
        features: Result from :func:`build_features`.
        task: Task whose feature metadata applies to the table.
        processed_dir: Destination directory for processed data.
    """
    processed_dir.mkdir(parents=True, exist_ok=True)
    atomic_write_parquet(features, processed_dir / "features.parquet")
    entries: dict[str, dict[str, Any]] = {}
    for name in task.features:
        definition = dict(task.feature_definitions[name])
        if definition["kind"] == "pipeline":
            null_fraction = None
        else:
            null_fraction = float(features[name].isna().mean())
        entries[name] = {
            **definition,
            "name": name,
            "null_fraction": null_fraction,
        }
    atomic_write_json(processed_dir / "feature_list.json", entries)
