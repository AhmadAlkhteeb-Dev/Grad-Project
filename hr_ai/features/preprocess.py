"""Leakage-safe preprocessing and estimator-pipeline construction."""

from __future__ import annotations

import re
from typing import Any

import numpy as np
import pandas as pd
from sklearn.base import BaseEstimator, TransformerMixin
from sklearn.compose import ColumnTransformer
from sklearn.impute import SimpleImputer
from sklearn.pipeline import Pipeline
from sklearn.preprocessing import OneHotEncoder, StandardScaler

from hr_ai.tasks.base import Task


class GroupRatioTransformer(BaseEstimator, TransformerMixin):
    """Add a salary-to-group-median ratio fitted on the training partition only."""

    def __init__(self, value: str = "monthly_income", group: str = "job_level", name: str = "income_ratio_in_level") -> None:
        """Store configured input and output column names."""
        self.value = value
        self.group = group
        self.name = name

    def fit(self, X: pd.DataFrame, y: pd.Series | None = None) -> GroupRatioTransformer:
        """Learn group and global medians from the provided training rows."""
        del y
        missing = sorted({self.value, self.group} - set(X.columns))
        if missing:
            raise ValueError(f"Ratio transformer is missing input columns: {missing}.")
        values = pd.to_numeric(X[self.value], errors="coerce")
        self.group_medians_ = values.groupby(X[self.group], dropna=False).median()
        self.global_median_ = float(values.median())
        if not np.isfinite(self.global_median_) or self.global_median_ == 0:
            raise ValueError("Cannot fit income ratio because the global median is zero or missing.")
        self.feature_names_in_ = np.asarray(X.columns, dtype=object)
        return self

    def transform(self, X: pd.DataFrame) -> pd.DataFrame:
        """Append a ratio using only medians saved by :meth:`fit`."""
        if not hasattr(self, "group_medians_"):
            raise RuntimeError("GroupRatioTransformer must be fitted before transform.")
        result = X.copy()
        values = pd.to_numeric(result[self.value], errors="coerce")
        medians = result[self.group].map(self.group_medians_).fillna(self.global_median_).replace(0, self.global_median_)
        result[self.name] = values.div(medians).astype("float64")
        return result

    def get_feature_names_out(self, input_features: Any = None) -> np.ndarray:
        """Return original input names followed by the generated ratio name."""
        names = self.feature_names_in_ if input_features is None else np.asarray(input_features, dtype=object)
        return np.concatenate([names, np.asarray([self.name], dtype=object)])


class SanitizeFeatureNames(BaseEstimator, TransformerMixin):
    """Replace estimator-hostile punctuation while retaining an original-name map."""

    def fit(self, X: pd.DataFrame, y: pd.Series | None = None) -> SanitizeFeatureNames:
        """Save clean, unique output names for the preprocessed columns."""
        del y
        self.original_names_ = [str(name) for name in X.columns]
        used: set[str] = set()
        cleaned: list[str] = []
        for name in self.original_names_:
            base = re.sub(r"[^A-Za-z0-9_]", "_", name)
            candidate = base or "feature"
            suffix = 2
            while candidate in used:
                candidate = f"{base}_{suffix}"
                suffix += 1
            used.add(candidate)
            cleaned.append(candidate)
        self.feature_names_out_ = np.asarray(cleaned, dtype=object)
        self.name_mapping_ = dict(zip(cleaned, self.original_names_, strict=True))
        return self

    def transform(self, X: pd.DataFrame) -> pd.DataFrame:
        """Return a dataframe with sanitized columns and original row indexes."""
        if not hasattr(self, "feature_names_out_"):
            raise RuntimeError("SanitizeFeatureNames must be fitted before transform.")
        return pd.DataFrame(X.to_numpy(), index=X.index, columns=self.feature_names_out_)

    def get_feature_names_out(self, input_features: Any = None) -> np.ndarray:
        """Return sanitized feature names."""
        del input_features
        return self.feature_names_out_


def build_pipeline(task: Task, estimator: BaseEstimator) -> Pipeline:
    """Build the complete train-fitted preprocessing and model pipeline.

    Args:
        task: Task with ordered feature definitions.
        estimator: Unfitted classifier.
    """
    numeric = [
        name for name in task.features
        if task.feature_definitions[name].get("dtype") == "numeric"
        and task.feature_definitions[name].get("kind") != "pipeline"
    ]
    categorical = [
        name for name in task.features
        if task.feature_definitions[name].get("dtype") == "categorical"
    ]
    ratio_name = next(
        (name for name in task.features if task.feature_definitions[name].get("kind") == "pipeline"),
        None,
    )
    if ratio_name:
        numeric = [*numeric, ratio_name]
    numeric_pipeline = Pipeline(
        [
            ("imputer", SimpleImputer(strategy="median", add_indicator=True, keep_empty_features=True)),
            ("scaler", StandardScaler()),
        ]
    )
    categorical_pipeline = Pipeline(
        [
            ("imputer", SimpleImputer(strategy="most_frequent", keep_empty_features=True)),
            ("onehot", OneHotEncoder(handle_unknown="ignore", sparse_output=False)),
        ]
    )
    preprocessor = ColumnTransformer(
        [("numeric", numeric_pipeline, numeric), ("categorical", categorical_pipeline, categorical)],
        verbose_feature_names_out=False,
        remainder="drop",
    )
    pipeline = Pipeline(
        [
            ("ratio", GroupRatioTransformer(name=ratio_name or "income_ratio_in_level")),
            ("prep", preprocessor),
            ("sanitize", SanitizeFeatureNames()),
            ("model", estimator),
        ]
    )
    return pipeline.set_output(transform="pandas")
