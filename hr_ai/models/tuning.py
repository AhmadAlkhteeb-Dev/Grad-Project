"""Optuna tuning with identical grouped folds across all candidate models."""

from __future__ import annotations

from dataclasses import dataclass
from io import StringIO
from typing import Any

import numpy as np
import optuna
import pandas as pd
from optuna.trial import Trial
from sklearn.metrics import average_precision_score

from hr_ai.features.preprocess import build_pipeline
from hr_ai.models.registry import build_model
from hr_ai.tasks.base import Task
from hr_ai.utils.io import atomic_write_text
from hr_ai.utils.logging import get_logger

LOGGER = get_logger(__name__)


@dataclass(frozen=True)
class TuningResult:
    """Best tuning result and out-of-fold scores for one algorithm."""

    name: str
    parameters: dict[str, Any]
    mean_pr_auc: float
    std_pr_auc: float
    fold_scores: list[float]
    out_of_fold: np.ndarray
    trials_csv: str


def tune_model(
    name: str,
    task: Task,
    X: pd.DataFrame,
    y: pd.Series,
    folds: list[tuple[np.ndarray, np.ndarray]],
    *,
    seed: int,
    n_trials: int,
    log_path: str | None = None,
) -> TuningResult:
    """Tune one estimator and produce common-fold OOF probabilities.

    Args:
        name: Model registry name.
        task: Loaded task and model search definitions.
        X: Training predictors only.
        y: Training target only.
        folds: Fixed CV fold list shared by every model.
        seed: Project seed for Optuna and models.
        n_trials: Number of Optuna attempts; dummy always receives one evaluation.
        log_path: Optional CSV output path for the study history.
    """
    definition = task.model_definitions[name]
    fixed = dict(definition.get("fixed", {}))
    search = dict(definition.get("search", {}))
    trials = 1 if name == "dummy" or not search else max(1, n_trials)
    sampler = optuna.samplers.TPESampler(seed=seed)
    study = optuna.create_study(direction="maximize", sampler=sampler)

    def objective(trial: Trial) -> float:
        parameters = _suggest_parameters(trial, search)
        scores: list[float] = []
        for fold_number, (train_indices, valid_indices) in enumerate(folds, start=1):
            estimator = build_model(name, fixed, parameters, seed)
            pipeline = build_pipeline(task, estimator)
            try:
                pipeline.fit(X.iloc[train_indices], y.iloc[train_indices])
                probability = pipeline.predict_proba(X.iloc[valid_indices])[:, 1]
                scores.append(float(average_precision_score(y.iloc[valid_indices], probability)))
            except Exception as error:
                trial.set_user_attr("failure", str(error)[:500])
                LOGGER.warning(
                    "Trial %d for model %s failed on fold %d: %s",
                    trial.number,
                    name,
                    fold_number,
                    error,
                )
                raise
        return float(np.mean(scores))

    study.optimize(
        objective,
        n_trials=trials,
        show_progress_bar=False,
        gc_after_trial=True,
        catch=(Exception,),
    )
    successful_trials = [
        trial for trial in study.trials
        if trial.state == optuna.trial.TrialState.COMPLETE
        and trial.value is not None
        and np.isfinite(trial.value)
    ]
    if not successful_trials:
        failures = [trial.user_attrs.get("failure", "unknown failure") for trial in study.trials]
        raise RuntimeError(
            f"All {len(study.trials)} tuning trial(s) failed for model {name!r}: {failures}"
        )
    best_parameters = dict(study.best_trial.params)
    fold_scores: list[float] = []
    out_of_fold = np.full(len(X), np.nan, dtype="float64")
    for train_indices, valid_indices in folds:
        estimator = build_model(name, fixed, best_parameters, seed)
        pipeline = build_pipeline(task, estimator)
        pipeline.fit(X.iloc[train_indices], y.iloc[train_indices])
        probabilities = pipeline.predict_proba(X.iloc[valid_indices])[:, 1]
        out_of_fold[valid_indices] = probabilities
        fold_scores.append(float(average_precision_score(y.iloc[valid_indices], probabilities)))
    stream = StringIO()
    study.trials_dataframe(attrs=("number", "value", "params", "state", "user_attrs")).to_csv(stream, index=False)
    trials_csv = stream.getvalue()
    if log_path is not None:
        atomic_write_text(log_path, trials_csv)
    return TuningResult(
        name=name,
        parameters=best_parameters,
        mean_pr_auc=float(np.mean(fold_scores)),
        std_pr_auc=float(np.std(fold_scores, ddof=1)) if len(fold_scores) > 1 else 0.0,
        fold_scores=fold_scores,
        out_of_fold=out_of_fold,
        trials_csv=trials_csv,
    )


def _suggest_parameters(trial: Trial, search: dict[str, Any]) -> dict[str, Any]:
    """Draw one set of parameters from a YAML search-space mapping."""
    suggested: dict[str, Any] = {}
    for name, raw in search.items():
        spec = dict(raw)
        kind = spec["type"]
        if kind == "int":
            suggested[name] = trial.suggest_int(name, int(spec["low"]), int(spec["high"]))
        elif kind == "float":
            suggested[name] = trial.suggest_float(
                name, float(spec["low"]), float(spec["high"]), log=bool(spec.get("log", False))
            )
        elif kind == "categorical":
            suggested[name] = trial.suggest_categorical(name, list(spec["choices"]))
        else:
            raise ValueError(f"Unsupported Optuna parameter type {kind!r} for {name!r}.")
    return suggested
