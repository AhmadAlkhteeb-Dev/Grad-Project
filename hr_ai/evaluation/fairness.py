"""Descriptive fairness checks by department, job level, and job role."""

from __future__ import annotations

from typing import Any

import numpy as np
import pandas as pd


def fairness_report(
    frame: pd.DataFrame,
    labels: np.ndarray,
    probabilities: np.ndarray,
    high_threshold: float,
) -> dict[str, Any]:
    """Summarize positive rates and error rates across employee subgroups.

    Args:
        frame: Test feature frame containing department, job level, and job role.
        labels: Binary held-out labels.
        probabilities: Calibrated held-out probabilities.
        high_threshold: High-risk cutoff fixed on calibration data.
    """
    target = np.asarray(labels, dtype="int8")
    score = np.asarray(probabilities, dtype="float64")
    prediction = score >= high_threshold
    result: dict[str, Any] = {}
    flags: list[dict[str, Any]] = []
    for column in ("department", "job_level", "job_role"):
        if column not in frame:
            continue
        groups: dict[str, dict[str, Any]] = {}
        recalls: list[tuple[str, float]] = []
        false_positive_rates: list[tuple[str, float]] = []
        values = frame[column].astype("string").fillna("Unknown").to_numpy()
        for group_value in sorted(set(values)):
            mask = values == group_value
            count = int(mask.sum())
            group_labels = target[mask]
            group_predictions = prediction[mask]
            true_positive_count = int(((group_labels == 1) & group_predictions).sum())
            actual_positive_count = int((group_labels == 1).sum())
            actual_negative_count = int((group_labels == 0).sum())
            false_positive_count = int(((group_labels == 0) & group_predictions).sum())
            recall = true_positive_count / actual_positive_count if actual_positive_count else 0.0
            false_positive_rate = false_positive_count / actual_negative_count if actual_negative_count else 0.0
            groups[str(group_value)] = {
                "count": count,
                "positive_rate": float(group_labels.mean()) if count else 0.0,
                "recall": recall,
                "false_positive_rate": false_positive_rate,
                "mean_probability": float(score[mask].mean()) if count else 0.0,
                "small_sample": count < 30,
            }
            if count >= 30:
                recalls.append((str(group_value), recall))
                false_positive_rates.append((str(group_value), false_positive_rate))
        for metric_name, rates in (("recall", recalls), ("false_positive_rate", false_positive_rates)):
            if len(rates) >= 2:
                gap = max(value for _, value in rates) - min(value for _, value in rates)
                if gap > 0.10:
                    flags.append({"column": column, "metric": metric_name, "gap": gap, "groups": rates})
        result[column] = groups
    result["flags"] = flags
    return result
