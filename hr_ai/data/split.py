"""Deterministic stratified group splitting and split persistence."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
from sklearn.model_selection import StratifiedGroupKFold, StratifiedKFold

from hr_ai.utils.io import atomic_write_json, read_json


@dataclass(frozen=True)
class Splits:
    """Employee identifiers assigned to the train, calibration, and test partitions."""

    train: list[int]
    calibration: list[int]
    test: list[int]


def make_splits(
    df: pd.DataFrame,
    label_col: str,
    test_size: float,
    calibration_size: float,
    seed: int,
    group_col: str | None = None,
    entity_col: str = "employee_id",
) -> Splits:
    """Create deterministic train, calibration, and test splits without group overlap.

    Args:
        df: One-row-per-employee modeling table.
        label_col: Binary target column.
        test_size: Fraction of all employees assigned to test.
        calibration_size: Fraction of all employees assigned to calibration.
        seed: Shared random seed.
        group_col: Optional duplicate-profile grouping column.
        entity_col: Employee identifier column, or the index name when absent.

    Raises:
        ValueError: If labels, groups, identifiers, or requested fractions are invalid.
    """
    if label_col not in df.columns:
        raise ValueError(f"Label column {label_col!r} is missing from the dataset.")
    if test_size <= 0 or calibration_size <= 0 or test_size + calibration_size >= 1:
        raise ValueError("Split fractions must be positive and sum to less than one.")
    if seed < 0 or df[label_col].isna().any():
        raise ValueError("Seed must be non-negative and target labels must be complete.")
    identities = df[entity_col].to_numpy() if entity_col in df.columns else df.index.to_numpy()
    if pd.Index(identities).has_duplicates:
        raise ValueError("Employee identifiers must be unique before splitting.")
    labels = df[label_col].astype("int8").to_numpy()
    if len(np.unique(labels)) != 2:
        raise ValueError("Stratified splitting requires both target classes.")
    groups: np.ndarray | None = None
    if group_col:
        if group_col not in df.columns or df[group_col].isna().any():
            raise ValueError(f"Group column {group_col!r} is missing or contains null values.")
        groups = df[group_col].astype(str).to_numpy()

    row_positions = np.arange(len(df), dtype=np.int64)
    development_positions, test_positions = _first_validation_fold(
        labels, groups, n_splits=round(1 / test_size), seed=seed, positions=row_positions
    )
    development_labels = labels[development_positions]
    development_groups = groups[development_positions] if groups is not None else None
    calibration_folds = round((1 - test_size) / calibration_size)
    train_positions, calibration_positions = _first_validation_fold(
        development_labels,
        development_groups,
        n_splits=calibration_folds,
        seed=seed,
        positions=development_positions,
    )
    partitions = [train_positions, calibration_positions, test_positions]
    result = Splits(
        train=sorted(int(value) for value in identities[partitions[0]]),
        calibration=sorted(int(value) for value in identities[partitions[1]]),
        test=sorted(int(value) for value in identities[partitions[2]]),
    )
    _validate_splits(result)
    if groups is not None:
        identity_to_group = dict(zip(identities, groups, strict=True))
        partition_groups = [
            {identity_to_group[value] for value in part}
            for part in (result.train, result.calibration, result.test)
        ]
        if any(partition_groups[i] & partition_groups[j] for i in range(3) for j in range(i + 1, 3)):
            raise ValueError("A duplicate-profile group appears in more than one split.")
    return result


def _first_validation_fold(
    labels: np.ndarray,
    groups: np.ndarray | None,
    *,
    n_splits: int,
    seed: int,
    positions: np.ndarray,
) -> tuple[np.ndarray, np.ndarray]:
    """Return train and validation positions from the first stratified fold."""
    if n_splits < 2:
        raise ValueError("At least two folds are required for a stratified split.")
    if groups is None:
        splitter = StratifiedKFold(n_splits=n_splits, shuffle=True, random_state=seed)
        train_local, validation_local = next(splitter.split(np.zeros(len(labels)), labels))
    else:
        splitter = StratifiedGroupKFold(n_splits=n_splits, shuffle=True, random_state=seed)
        train_local, validation_local = next(
            splitter.split(np.zeros(len(labels)), labels, groups=groups)
        )
    return positions[train_local], positions[validation_local]


def cv_folds(
    y: pd.Series | np.ndarray,
    n_folds: int,
    seed: int,
    groups: pd.Series | np.ndarray | None = None,
) -> list[tuple[np.ndarray, np.ndarray]]:
    """Return reproducible stratified CV folds, grouped when profile IDs are given.

    Args:
        y: Labels in train row order.
        n_folds: Number of folds.
        seed: Shared random seed.
        groups: Optional profile ID for each train row.
    """
    labels = pd.Series(y)
    if labels.empty or labels.isna().any() or n_folds < 2 or seed < 0:
        raise ValueError("CV requires non-empty complete labels, at least two folds, and a valid seed.")
    if labels.nunique() != 2:
        raise ValueError("Stratified CV requires both target classes.")
    if groups is None:
        splitter = StratifiedKFold(n_splits=n_folds, shuffle=True, random_state=seed)
        split_iterator = splitter.split(np.zeros(len(labels), dtype=np.uint8), labels.to_numpy())
    else:
        group_values = pd.Series(groups).astype(str)
        if len(group_values) != len(labels) or group_values.isna().any():
            raise ValueError("CV group IDs must be complete and aligned with labels.")
        splitter = StratifiedGroupKFold(n_splits=n_folds, shuffle=True, random_state=seed)
        split_iterator = splitter.split(np.zeros(len(labels), dtype=np.uint8), labels.to_numpy(), group_values)
    return [(train.copy(), valid.copy()) for train, valid in split_iterator]


def save_splits(
    splits: Splits,
    path: str | Path,
    *,
    feature_hash: str,
    group_by: str | None,
) -> Path:
    """Persist employee ID partitions with their feature artifact fingerprint.

    Args:
        splits: Employee ID partitions.
        path: JSON destination or processed-data directory.
        feature_hash: SHA-256 hash of the features parquet.
        group_by: Group column used in partitioning, if any.
    """
    _validate_splits(splits)
    destination = _splits_file_path(path)
    atomic_write_json(
        destination,
        {
            "train": splits.train,
            "calibration": splits.calibration,
            "test": splits.test,
            "feature_hash": feature_hash,
            "group_by": group_by,
        },
    )
    return destination


def load_splits(
    path: str | Path,
    *,
    employee_ids: list[int] | None = None,
    feature_hash: str | None = None,
) -> Splits:
    """Load saved employee ID partitions and reject changed or incomplete features.

    Args:
        path: JSON file or processed-data directory.
        employee_ids: Optional expected full set of employee IDs.
        feature_hash: Expected features parquet digest.
    """
    source_path = _splits_file_path(path)
    try:
        value = read_json(source_path)
    except (OSError, ValueError) as error:
        raise ValueError(f"Could not load saved splits from {source_path}: {error}") from error
    if not isinstance(value, dict) or not {"train", "calibration", "test"}.issubset(value):
        raise ValueError(f"Saved splits in {source_path} must contain train, calibration, and test lists.")
    if feature_hash is not None and value.get("feature_hash") != feature_hash:
        raise ValueError("Saved splits refer to a different features parquet hash.")
    splits = Splits(
        train=_read_index_list(value["train"], "train"),
        calibration=_read_index_list(value["calibration"], "calibration"),
        test=_read_index_list(value["test"], "test"),
    )
    _validate_splits(splits)
    if employee_ids is not None and set(splits.train + splits.calibration + splits.test) != set(employee_ids):
        raise ValueError("Saved split IDs do not cover the expected employees exactly once.")
    return splits


def _splits_file_path(path: str | Path) -> Path:
    """Resolve a split path, using ``splits.json`` when given a directory."""
    candidate = Path(path)
    return candidate if candidate.suffix.lower() == ".json" else candidate / "splits.json"


def _read_index_list(value: Any, partition: str) -> list[int]:
    """Validate one persisted partition of integer employee IDs."""
    if not isinstance(value, list) or any(isinstance(item, bool) or not isinstance(item, int) for item in value):
        raise TypeError(f"{partition} IDs must be a list of integers.")
    return value


def _validate_splits(splits: Splits) -> None:
    """Check that employee IDs are unique, non-negative, and disjoint."""
    parts = (splits.train, splits.calibration, splits.test)
    if any(any(item < 0 for item in part) for part in parts):
        raise ValueError("Split employee IDs must be non-negative integers.")
    if any(len(part) != len(set(part)) for part in parts):
        raise ValueError("A split contains duplicate employee IDs.")
    if any(set(parts[i]) & set(parts[j]) for i in range(3) for j in range(i + 1, 3)):
        raise ValueError("Train, calibration, and test employee IDs must not overlap.")
