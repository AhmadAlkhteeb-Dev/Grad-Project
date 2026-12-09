"""Calibration-set risk thresholds and employee risk-level assignment."""

from __future__ import annotations

from typing import Any

import numpy as np
from sklearn.metrics import precision_score


def choose_thresholds(probabilities: np.ndarray, labels: np.ndarray, config: dict[str, Any]) -> dict[str, float]:
    """Choose medium and high thresholds using calibration probabilities only."""
    strategy = str(config.get("strategy", "capacity"))
    scores = np.asarray(probabilities, dtype="float64")
    targets = np.asarray(labels, dtype="int8")
    if scores.ndim != 1 or len(scores) != len(targets) or not len(scores):
        raise ValueError("Threshold selection requires aligned, non-empty calibration arrays.")
    if strategy == "capacity":
        high_fraction = float(config.get("high_top_percent", 10)) / 100
        medium_fraction = float(config.get("medium_top_percent", 25)) / 100
        if not 0 < high_fraction < medium_fraction < 1:
            raise ValueError("Capacity thresholds must satisfy 0 < high < medium < 100 percent.")
        high = float(np.quantile(scores, 1 - high_fraction, method="higher"))
        medium = float(np.quantile(scores, 1 - medium_fraction, method="higher"))
        high = max(high, float(config.get("min_high_probability", 0.30)))
        return {"medium": min(medium, high), "high": high}
    if strategy == "fixed":
        return {
            "medium": float(config.get("fixed_medium", 0.20)),
            "high": float(config.get("fixed_high", 0.40)),
        }
    if strategy == "max_f1":
        candidates = np.unique(scores)
        best = max(candidates, key=lambda threshold: _f1(targets, scores >= threshold))
        return {"medium": float(best) * 0.5, "high": float(best)}
    if strategy == "target_precision":
        target = float(config.get("target_precision", 0.50))
        candidates = np.sort(np.unique(scores))
        feasible = [
            threshold for threshold in candidates
            if precision_score(targets, scores >= threshold, zero_division=0) >= target
        ]
        high = float(min(feasible)) if feasible else float(candidates[-1])
        return {"medium": high * 0.5, "high": high}
    raise ValueError(f"Unknown threshold strategy {strategy!r}.")


def assign_risk_levels(probabilities: np.ndarray, thresholds: dict[str, float]) -> np.ndarray:
    """Map probabilities to low, medium, or high risk using stored cutoffs."""
    values = np.asarray(probabilities, dtype="float64")
    medium = float(thresholds["medium"])
    high = float(thresholds["high"])
    if medium > high:
        raise ValueError("Medium-risk threshold must not exceed the high-risk threshold.")
    return np.select([values >= high, values >= medium], ["high", "medium"], default="low")


def _f1(labels: np.ndarray, predictions: np.ndarray) -> float:
    """Return binary F1 with a safe zero for no predicted positives."""
    from sklearn.metrics import f1_score

    return float(f1_score(labels, predictions, zero_division=0))
