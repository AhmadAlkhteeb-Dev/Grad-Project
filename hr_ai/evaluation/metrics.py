"""Classification metrics, confidence intervals, and risk-tier summaries."""

from __future__ import annotations

from typing import Any

import numpy as np
from sklearn.metrics import (
    average_precision_score,
    brier_score_loss,
    confusion_matrix,
    f1_score,
    precision_score,
    recall_score,
    roc_auc_score,
)

from hr_ai.models.threshold import assign_risk_levels

_BOOTSTRAP_REPLICATES = 1000


def evaluate_probabilities(
    labels: np.ndarray,
    probabilities: np.ndarray,
    thresholds: dict[str, float],
    *,
    seed: int,
    bootstrap_replicates: int = _BOOTSTRAP_REPLICATES,
) -> dict[str, Any]:
    """Compute classification scores and percentile confidence intervals.

    Args:
        labels: Binary test labels.
        probabilities: Calibrated test probabilities.
        thresholds: High and medium cutoffs chosen on calibration data.
        seed: Shared random seed for bootstrap reproducibility.
        bootstrap_replicates: Number of resampled test sets.
    """
    target = np.asarray(labels, dtype="int8")
    score = np.asarray(probabilities, dtype="float64")
    if target.ndim != 1 or score.shape != target.shape or not len(target):
        raise ValueError("Labels and probabilities must be aligned non-empty vectors.")
    if np.unique(target).size != 2:
        raise ValueError("Evaluation requires both classes in the held-out test set.")
    predicted = score >= float(thresholds["high"])
    order = np.argsort(score)[::-1]
    top_count = max(1, int(np.ceil(len(target) * 0.10)))
    base_rate = float(target.mean())
    top_rate = float(target[order[:top_count]].mean())
    levels = assign_risk_levels(score, thresholds)
    level_rates = {
        level: {
            "count": int((levels == level).sum()),
            "positive_rate": float(target[levels == level].mean()) if np.any(levels == level) else 0.0,
        }
        for level in ("low", "medium", "high")
    }
    metrics: dict[str, Any] = {
        "pr_auc": float(average_precision_score(target, score)),
        "roc_auc": float(roc_auc_score(target, score)),
        "brier": float(brier_score_loss(target, score)),
        "precision_at_high": float(precision_score(target, predicted, zero_division=0)),
        "recall_at_high": float(recall_score(target, predicted, zero_division=0)),
        "f1_at_high": float(f1_score(target, predicted, zero_division=0)),
        "confusion_matrix": confusion_matrix(target, predicted, labels=[0, 1]).tolist(),
        "lift_at_10": top_rate / base_rate if base_rate else 0.0,
        "base_rate": base_rate,
        "risk_levels": level_rates,
        "pr_auc_ci95": [],
        "roc_auc_ci95": [],
        "brier_ci95": [],
    }
    intervals = _bootstrap_intervals(target, score, seed, bootstrap_replicates)
    metrics.update(intervals)
    return metrics


def _bootstrap_intervals(
    labels: np.ndarray,
    probabilities: np.ndarray,
    seed: int,
    replicates: int,
) -> dict[str, list[float]]:
    """Return percentile 95% bootstrap intervals for PR-AUC, ROC-AUC, and Brier."""
    if replicates < 1:
        raise ValueError("Bootstrap replicate count must be positive.")
    rng = np.random.default_rng(seed)
    scores: dict[str, list[float]] = {"pr_auc": [], "roc_auc": [], "brier": []}
    for _ in range(replicates):
        sample = rng.integers(0, len(labels), size=len(labels))
        sampled_labels = labels[sample]
        sampled_probabilities = probabilities[sample]
        if np.unique(sampled_labels).size == 2:
            scores["pr_auc"].append(float(average_precision_score(sampled_labels, sampled_probabilities)))
            scores["roc_auc"].append(float(roc_auc_score(sampled_labels, sampled_probabilities)))
        scores["brier"].append(float(brier_score_loss(sampled_labels, sampled_probabilities)))
    return {
        f"{name}_ci95": [float(np.quantile(values, 0.025)), float(np.quantile(values, 0.975))]
        for name, values in scores.items()
        if values
    }
