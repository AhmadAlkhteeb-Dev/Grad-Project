"""Training-only feature, attendance-end-date, and duplicate-profile audits."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pandas as pd
from sklearn.metrics import roc_auc_score

from hr_ai.data.sources.base import Tables
from hr_ai.tasks.base import Task
from hr_ai.utils.io import atomic_write_json


def run_leakage_audit(
    train_frame: pd.DataFrame,
    task: Task,
    tables: Tables,
    destination: Path,
) -> dict[str, Any]:
    """Audit only training rows and write a leakage report.

    Args:
        train_frame: Feature table restricted to the training employee IDs.
        task: Loaded task and feature metadata.
        tables: Unified source tables used to check attendance endpoints.
        destination: JSON report path.
    """
    label = train_frame[task.label_column].astype("int8")
    feature_scores: dict[str, float] = {}
    suspicious: list[str] = []
    maximum_auc = float(task.config.gates.get("max_single_feature_auc", 0.90))
    for feature_name in task.features:
        definition = task.feature_definitions[feature_name]
        if definition.get("dtype") != "numeric" or feature_name not in train_frame:
            continue
        values = pd.to_numeric(train_frame[feature_name], errors="coerce")
        valid = values.notna()
        if valid.sum() < 4 or label.loc[valid].nunique() != 2 or values.loc[valid].nunique() < 2:
            continue
        auc = float(roc_auc_score(label.loc[valid], values.loc[valid]))
        score = max(auc, 1.0 - auc)
        feature_scores[feature_name] = score
        if score > maximum_auc:
            suspicious.append(feature_name)

    attended = tables.attendance.loc[
        ~tables.attendance["is_absent"].astype(bool)
        & ~tables.attendance["missing_punch"].astype(bool)
        & tables.attendance["check_in"].notna()
    ]
    last_dates = attended.groupby("employee_id", sort=False)["work_date"].max()
    employee_labels = tables.employees.set_index("employee_id")["left"].astype(bool)
    endpoints: dict[str, dict[str, Any]] = {}
    median_gap_days: float | None = None
    if not last_dates.empty:
        values = pd.DataFrame({"last_date": last_dates, "left": employee_labels}).dropna()
        for label_value, label_name in ((True, "leavers"), (False, "stayers")):
            dates = pd.to_datetime(values.loc[values["left"] == label_value, "last_date"])
            if not dates.empty:
                endpoints[label_name] = {
                    "count": len(dates),
                    "min": dates.min().date().isoformat(),
                    "median": dates.median().date().isoformat(),
                    "max": dates.max().date().isoformat(),
                }
        if {"leavers", "stayers"}.issubset(endpoints):
            leave_median = pd.Timestamp(endpoints["leavers"]["median"])
            stay_median = pd.Timestamp(endpoints["stayers"]["median"])
            median_gap_days = float((stay_median - leave_median).days)
            if median_gap_days > 14:
                suspicious.append("absence_days_90")

    profile_summary = tables.employees.attrs.get("profile_duplicate_summary", {})
    result: dict[str, Any] = {
        "scope": "train_only",
        "single_feature_auc": feature_scores,
        "suspicious_features": sorted(set(suspicious)),
        "attendance_last_date": endpoints,
        "leaver_vs_stayer_median_gap_days": median_gap_days,
        "duplicate_profiles": profile_summary,
    }
    destination.parent.mkdir(parents=True, exist_ok=True)
    atomic_write_json(destination, result)
    return result
