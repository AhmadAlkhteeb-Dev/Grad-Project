"""Nested cross-validation using outer folds as the release evaluation set."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import average_precision_score, brier_score_loss, roc_auc_score

from hr_ai.data.split import cv_folds
from hr_ai.features.preprocess import build_pipeline
from hr_ai.models.registry import build_model
from hr_ai.models.tuning import TuningResult, tune_model
from hr_ai.tasks.base import Task
from hr_ai.utils.logging import get_logger

LOGGER = get_logger(__name__)


def run_nested_cross_validation(
    task: Task,
    train_frame: pd.DataFrame,
    model_names: list[str],
    trial_counts: dict[str, int],
    *,
    trial_dir: Path,
) -> dict[str, Any]:
    """Tune models inside each outer training fold and score only its holdout.

    The supplied dataframe must contain only rows from the saved training
    partition. Calibration and test partitions are never used here.
    """
    predictor_names = [
        name for name in task.features
        if task.feature_definitions[name].get("kind") != "pipeline"
    ]
    X = train_frame[predictor_names].reset_index(drop=True)
    y = train_frame[task.label_column].astype("int8").reset_index(drop=True)
    groups = (
        train_frame[task.group_by].astype(str).reset_index(drop=True)
        if task.group_by else None
    )
    outer_splits = cv_folds(y, task.config.cv_folds, task.seed, groups=groups)
    trial_dir.mkdir(parents=True, exist_ok=True)

    fold_results: list[dict[str, Any]] = []
    all_labels: list[np.ndarray] = []
    all_probabilities: list[np.ndarray] = []
    simplicity = {"dummy": 0, "logreg": 1, "random_forest": 2, "lightgbm": 3, "catboost": 4}

    for outer_number, (outer_train_idx, outer_valid_idx) in enumerate(outer_splits, start=1):
        LOGGER.info(
            "Outer fold %d/%d: tuning %d models on %d rows; holding out %d rows.",
            outer_number, len(outer_splits), len(model_names), len(outer_train_idx), len(outer_valid_idx)
        )
        X_outer_train = X.iloc[outer_train_idx].reset_index(drop=True)
        y_outer_train = y.iloc[outer_train_idx].reset_index(drop=True)
        groups_outer_train = groups.iloc[outer_train_idx].reset_index(drop=True) if groups is not None else None
        X_outer_valid = X.iloc[outer_valid_idx]
        y_outer_valid = y.iloc[outer_valid_idx].to_numpy()
        inner_seed = task.seed + outer_number * 1009
        inner_splits = cv_folds(
            y_outer_train, task.config.cv_folds, inner_seed, groups=groups_outer_train
        )

        results: dict[str, TuningResult] = {}
        for model_name in model_names:
            trial_count = int(trial_counts.get(model_name, 1))
            LOGGER.info(
                "Outer fold %d: full inner search for %s (%d trials, %d inner folds).",
                outer_number, model_name, trial_count, len(inner_splits)
            )
            results[model_name] = tune_model(
                model_name,
                task,
                X_outer_train,
                y_outer_train,
                inner_splits,
                seed=inner_seed,
                n_trials=trial_count,
                log_path=str(trial_dir / f"outer_{outer_number:02d}_{model_name}.csv"),
            )

        ranked = sorted(results, key=lambda name: results[name].mean_pr_auc, reverse=True)
        best_score = results[ranked[0]].mean_pr_auc
        eligible = [
            name for name in ranked
            if best_score - results[name].mean_pr_auc < task.config.simplicity_margin
        ]
        winner_name = min(eligible, key=lambda name: simplicity.get(name, 99))
        winner = results[winner_name]

        definition = task.model_definitions[winner_name]
        estimator = build_model(
            winner_name,
            dict(definition.get("fixed", {})),
            winner.parameters,
            inner_seed,
        )
        pipeline = build_pipeline(task, estimator)
        pipeline.fit(X_outer_train, y_outer_train)
        raw_probabilities = pipeline.predict_proba(X_outer_valid)[:, 1]
        calibrator = _fit_sigmoid_calibrator(winner.out_of_fold, y_outer_train.to_numpy())
        probabilities = _apply_sigmoid_calibrator(calibrator, raw_probabilities)

        fold_pr_auc = float(average_precision_score(y_outer_valid, probabilities))
        fold_roc_auc = float(roc_auc_score(y_outer_valid, probabilities))
        fold_brier = float(brier_score_loss(y_outer_valid, probabilities))
        all_labels.append(y_outer_valid)
        all_probabilities.append(probabilities)
        fold_results.append({
            "fold": outer_number,
            "winner": winner_name,
            "winner_inner_mean_pr_auc": winner.mean_pr_auc,
            "winner_inner_std_pr_auc": winner.std_pr_auc,
            "outer_pr_auc": fold_pr_auc,
            "outer_roc_auc": fold_roc_auc,
            "outer_brier": fold_brier,
            "base_rate": float(y_outer_valid.mean()),
            "training_rows": int(len(outer_train_idx)),
            "validation_rows": int(len(outer_valid_idx)),
            "models": {
                name: {
                    "inner_mean_pr_auc": result.mean_pr_auc,
                    "inner_std_pr_auc": result.std_pr_auc,
                    "best_parameters": result.parameters,
                }
                for name, result in results.items()
            },
        })
        LOGGER.info(
            "Outer fold %d complete: %s; PR-AUC=%.4f, ROC-AUC=%.4f, Brier=%.4f.",
            outer_number, winner_name, fold_pr_auc, fold_roc_auc, fold_brier
        )

    labels = np.concatenate(all_labels)
    probabilities = np.concatenate(all_probabilities)
    base_rate = float(labels.mean())
    brier = float(brier_score_loss(labels, probabilities))
    baseline_brier = base_rate * (1.0 - base_rate)
    outer_pr_values = [float(row["outer_pr_auc"]) for row in fold_results]
    outer_roc_values = [float(row["outer_roc_auc"]) for row in fold_results]
    return {
        "method": "nested_stratified_group_cross_validation",
        "outer_folds": len(fold_results),
        "inner_folds": task.config.cv_folds,
        "training_rows": int(len(labels)),
        "base_rate": base_rate,
        "mean_outer_pr_auc": float(np.mean(outer_pr_values)),
        "std_outer_pr_auc": float(np.std(outer_pr_values, ddof=1)) if len(outer_pr_values) > 1 else 0.0,
        "pooled_outer_pr_auc": float(average_precision_score(labels, probabilities)),
        "mean_outer_roc_auc": float(np.mean(outer_roc_values)),
        "pooled_outer_roc_auc": float(roc_auc_score(labels, probabilities)),
        "pooled_outer_brier": brier,
        "pooled_outer_brier_skill_score": (
            1.0 - brier / baseline_brier if baseline_brier > 0 else None
        ),
        "folds": fold_results,
    }


def _fit_sigmoid_calibrator(oof_probabilities: np.ndarray, labels: np.ndarray) -> LogisticRegression:
    """Fit a Platt sigmoid using inner-fold out-of-fold probabilities only."""
    calibrator = LogisticRegression(C=1_000_000.0, solver="lbfgs", max_iter=2_000)
    calibrator.fit(_logit(oof_probabilities).reshape(-1, 1), labels)
    return calibrator


def _apply_sigmoid_calibrator(
    calibrator: LogisticRegression,
    probabilities: np.ndarray,
) -> np.ndarray:
    """Apply the inner-OOF sigmoid mapping to an outer validation fold."""
    return calibrator.predict_proba(_logit(probabilities).reshape(-1, 1))[:, 1]


def _logit(probabilities: np.ndarray) -> np.ndarray:
    """Convert finite probabilities to logits for Platt scaling."""
    clipped = np.clip(np.asarray(probabilities, dtype="float64"), 1e-6, 1 - 1e-6)
    return np.log(clipped / (1.0 - clipped))
