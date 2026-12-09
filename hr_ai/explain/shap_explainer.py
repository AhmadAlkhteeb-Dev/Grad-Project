"""Global and employee-level SHAP explanations for the uncalibrated pipeline."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
import shap
from sklearn.ensemble import RandomForestClassifier
from sklearn.linear_model import LogisticRegression

from hr_ai.tasks.base import Task
from hr_ai.utils.io import atomic_write_parquet


def explain_model(
    base_pipeline: Any,
    X_train: pd.DataFrame,
    task: Task,
    output_dir: Path,
    *,
    seed: int,
    employee_count: int = 3,
) -> dict[str, Any]:
    """Explain a fitted base model and save its deterministic SHAP background.

    Args:
        base_pipeline: Fitted preprocessing and classifier pipeline before calibration.
        X_train: Training predictors only.
        task: Task metadata for original feature names.
        output_dir: Model version directory for SHAP files.
        seed: Project seed used to sample the background.
        employee_count: Number of example employees to explain.
    """
    if X_train.empty:
        raise ValueError("SHAP requires at least one training row.")
    rng = np.random.default_rng(seed)
    sample_count = min(200, len(X_train))
    positions = np.sort(rng.choice(len(X_train), size=sample_count, replace=False))
    background = X_train.iloc[positions].copy()
    atomic_write_parquet(background, output_dir / "shap_background.parquet")
    transform = base_pipeline[:-1]
    background_transformed = transform.transform(background)
    explanation_rows = X_train.head(max(employee_count, 1)).copy()
    transformed = transform.transform(explanation_rows)
    model = base_pipeline.named_steps["model"]
    if isinstance(model, (RandomForestClassifier,)) or model.__class__.__name__ in {
        "LGBMClassifier", "CatBoostClassifier",
    }:
        explainer = shap.TreeExplainer(model)
    elif isinstance(model, LogisticRegression):
        explainer = shap.LinearExplainer(model, background_transformed)
    else:
        explainer = shap.Explainer(model, background_transformed)
    explanation = explainer(transformed)
    values = _positive_class_values(explanation.values)
    original_names = [str(name) for name in transformed.columns]
    mapping = base_pipeline.named_steps["sanitize"].name_mapping_
    grouped: dict[str, list[int]] = {}
    for position, sanitized in enumerate(transformed.columns):
        original = mapping.get(str(sanitized), str(sanitized))
        feature = _source_feature(original, task.features)
        grouped.setdefault(feature, []).append(position)
    aggregate = pd.DataFrame(index=transformed.index)
    for feature, indices in grouped.items():
        aggregate[feature] = values[:, indices].sum(axis=1)
    global_importance = aggregate.abs().mean().sort_values(ascending=False)
    global_records = [
        {"feature_name": str(name), "mean_abs_shap": float(value)}
        for name, value in global_importance.items()
    ]
    employee_causes: dict[str, list[dict[str, Any]]] = {}
    feature_values = explanation_rows
    for row_index, employee_id in enumerate(explanation_rows.index):
        positive = aggregate.iloc[row_index].loc[aggregate.iloc[row_index] > 0].sort_values(ascending=False).head(3)
        causes: list[dict[str, Any]] = []
        department = feature_values.iloc[row_index].get("department")
        for feature, contribution in positive.items():
            definition = task.feature_definitions.get(str(feature), {})
            value = feature_values.iloc[row_index].get(feature)
            average: Any = None
            if feature in X_train.columns and "department" in X_train.columns:
                peers = X_train.loc[X_train["department"] == department, feature]
                if pd.api.types.is_numeric_dtype(peers):
                    average = float(pd.to_numeric(peers, errors="coerce").mean())
            causes.append(
                {
                    "feature_name": str(feature),
                    "display_name_ar": definition.get("display_ar", str(feature)),
                    "recommendation_ar": definition.get("recommendation_ar", ""),
                    "employee_value": _json_value(value),
                    "department_average": average,
                    "contribution": float(contribution),
                }
            )
        employee_causes[str(employee_id)] = causes
    return {
        "global_importance": global_records,
        "employee_reasons": employee_causes,
        "processed_feature_names": original_names,
    }


def _positive_class_values(values: Any) -> np.ndarray:
    """Select the positive class from common SHAP array layouts."""
    array = np.asarray(values)
    if array.ndim == 3:
        return array[:, :, 1]
    if array.ndim != 2:
        raise ValueError(f"Unexpected SHAP value dimensions: {array.shape}.")
    return array


def _source_feature(processed_name: str, feature_names: list[str]) -> str:
    """Map one-hot or missing-indicator names back to their source feature."""
    candidates = sorted(feature_names, key=len, reverse=True)
    for feature in candidates:
        if processed_name == feature or processed_name.startswith(f"{feature}_"):
            return feature
        if processed_name.startswith(f"missingindicator_{feature}"):
            return feature
    return processed_name


def _json_value(value: Any) -> Any:
    """Convert a pandas or numpy scalar into a JSON-safe Python value."""
    if pd.isna(value):
        return None
    if isinstance(value, np.generic):
        return value.item()
    return value
