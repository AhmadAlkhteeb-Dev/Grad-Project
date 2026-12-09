"""Train and calibrate the configured attrition model without touching test rows."""

from __future__ import annotations

import argparse
import io
import sys
from datetime import datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import joblib
import pandas as pd
from sklearn.metrics import brier_score_loss

from hr_ai.data.sources.base import Tables
from hr_ai.data.split import cv_folds, make_splits, save_splits
from hr_ai.evaluation.leakage import run_leakage_audit
from hr_ai.explain.shap_explainer import explain_model
from hr_ai.features.build import build_features, save_feature_artifacts
from hr_ai.features.preprocess import build_pipeline
from hr_ai.models.calibration import calibrate_pipeline
from hr_ai.models.registry import build_model
from hr_ai.models.threshold import choose_thresholds
from hr_ai.models.tuning import TuningResult, tune_model
from hr_ai.tasks.factory import load_task
from hr_ai.utils.io import atomic_write_bytes, atomic_write_json, atomic_write_text, read_json, sha256_file
from hr_ai.utils.logging import configure_logging, get_logger

LOGGER = get_logger(__name__)


def build_parser() -> argparse.ArgumentParser:
    """Create the model training command-line parser."""
    parser = argparse.ArgumentParser(description="Build, tune, and calibrate an HR attrition model.")
    parser.add_argument("--task", required=True)
    parser.add_argument("--quick", action="store_true", help="Use two tuning trials per model.")
    parser.add_argument("--with-optional", action="store_true", help="Include optional model families.")
    parser.add_argument("--allow-leakage-review", action="store_true", help="Continue with documented suspicious features.")
    return parser


def main(argv: list[str] | None = None) -> int:
    """Run training and return a process exit status."""
    args = build_parser().parse_args(argv)
    configure_logging()
    task = load_task(args.task)
    app = task.app_config
    tables = _load_tables(app.paths["interim"])
    as_of = pd.Timestamp(task.as_of_date)
    features = build_features(task, tables, as_of, strict=True)
    save_feature_artifacts(features, task, app.paths["processed"])
    feature_path = app.paths["processed"] / "features.parquet"
    feature_hash = sha256_file(feature_path)
    splits = make_splits(
        features,
        task.label_column,
        app.task.split.test_size,
        app.task.split.calibration_size,
        app.seed,
        group_col=task.group_by,
        entity_col=task.entity,
    )
    save_splits(
        splits,
        app.paths["processed"],
        feature_hash=feature_hash,
        group_by=task.group_by,
    )
    train = features.loc[splits.train]
    leakage = run_leakage_audit(
        train,
        task,
        tables,
        app.paths["processed"] / "leakage_audit.json",
    )
    if leakage["suspicious_features"] and not args.allow_leakage_review:
        raise RuntimeError(
            "Leakage audit found suspicious training features: "
            f"{leakage['suspicious_features']}. Review the audit or pass --allow-leakage-review."
        )

    predictor_names = [
        name for name in task.features
        if task.feature_definitions[name].get("kind") != "pipeline"
    ]
    X_train = train[predictor_names]
    y_train = train[task.label_column].astype("int8")
    groups_train = train[task.group_by] if task.group_by else None
    folds = cv_folds(y_train, app.task.cv_folds, app.seed, groups=groups_train)
    model_names = list(task.models)
    if args.with_optional:
        model_names.extend(name for name in task.optional_models if name not in model_names)
    results: dict[str, TuningResult] = {}
    for model_name in model_names:
        configured_trials = app.task.n_trials
        if isinstance(configured_trials, dict):
            trial_count = int(configured_trials.get(model_name, 1))
        else:
            trial_count = int(configured_trials)
        if args.quick:
            trial_count = 2
        LOGGER.info("Tuning %s with %d trial(s) on %d common CV folds.", model_name, trial_count, len(folds))
        results[model_name] = tune_model(
            model_name,
            task,
            X_train,
            y_train,
            folds,
            seed=app.seed,
            n_trials=trial_count,
        )

    winner_name, selection_reason = _select_winner(results, app.task.simplicity_margin)
    winner = results[winner_name]
    model_definition = task.model_definitions[winner_name]
    base_pipeline = build_pipeline(
        task,
        build_model(winner_name, dict(model_definition.get("fixed", {})), winner.parameters, app.seed),
    )
    base_pipeline.fit(X_train, y_train)
    calibration_frame = features.loc[splits.calibration]
    X_cal = calibration_frame[predictor_names]
    y_cal = calibration_frame[task.label_column].astype("int8")
    before = base_pipeline.predict_proba(X_cal)[:, 1]
    calibrated = calibrate_pipeline(base_pipeline, X_cal, y_cal, app.task.calibration.method)
    after = calibrated.predict_proba(X_cal)[:, 1]
    thresholds = choose_thresholds(after, y_cal.to_numpy(), task.threshold_config)

    version_dir = _create_version_dir(_task_artifact_root(app.paths["artifacts"], task.name))
    atomic_write_json(version_dir / "feature_list.json", read_json(app.paths["processed"] / "feature_list.json"))
    atomic_write_bytes(version_dir / "base_pipeline.joblib", _joblib_bytes(base_pipeline))
    atomic_write_bytes(version_dir / "pipeline.joblib", _joblib_bytes(calibrated))
    shap_result = explain_model(base_pipeline, X_train, task, version_dir, seed=app.seed)
    cv_json = {
        name: {
            "mean_pr_auc": result.mean_pr_auc,
            "std_pr_auc": result.std_pr_auc,
            "fold_scores": result.fold_scores,
            "parameters": result.parameters,
            "labels": y_train.tolist(),
            "oof": result.out_of_fold.tolist(),
        }
        for name, result in results.items()
    }
    for name, result in results.items():
        atomic_write_text(version_dir / f"optuna_{name}.csv", result.trials_csv)
    calibration = {
        "method": app.task.calibration.method,
        "brier_before": float(brier_score_loss(y_cal, before)),
        "brier_after": float(brier_score_loss(y_cal, after)),
    }
    training_metrics = {
        "winner": winner_name,
        "selection_reason": selection_reason,
        "cv": cv_json,
        "calibration": calibration,
        "thresholds": thresholds,
        "leakage_audit": leakage,
    }
    atomic_write_json(version_dir / "metrics.json", training_metrics)
    card = {
        "modelVersion": version_dir.name,
        "task": task.name,
        "algorithm": winner_name,
        "selectionReason": selection_reason,
        "bestParams": winner.parameters,
        "trainedAt": datetime.now(ZoneInfo("Asia/Amman")).isoformat(),
        "dataSource": app.source_name,
        "asOfDate": task.as_of_date.isoformat(),
        "groupBy": task.group_by,
        "rows": {"train": len(splits.train), "calibration": len(splits.calibration), "test": len(splits.test)},
        "positiveRate": float(y_train.mean()),
        "cv": {name: {"prAuc": value.mean_pr_auc, "std": value.std_pr_auc} for name, value in results.items()},
        "calibration": calibration,
        "thresholds": {"strategy": task.threshold_config.get("strategy", "capacity"), **thresholds},
        "leakageAudit": {
            "suspiciousFeatures": leakage["suspicious_features"],
            "duplicateProfiles": leakage["duplicate_profiles"].get("profiles"),
            "reviewed": bool(args.allow_leakage_review),
        },
        "fairnessFlags": [],
        "gates": {"passed": None, "failed": ["nested cross-validation evaluation pending"]},
        "excludedColumns": ["Age", "Gender", "MaritalStatus", "TotalWorkingYears"],
        "limitations": "Fictional public dataset; individual surveys would be anonymous in a real system.",
        "shap": shap_result,
    }
    atomic_write_json(version_dir / "model_card.json", card)
    _print_summary(results, winner_name, version_dir)
    return 0


def _load_tables(interim_dir: Path) -> Tables:
    """Load the required unified HR tables from parquet."""
    names = ("employees", "attendance", "performance", "surveys", "attributes")
    frames = {name: pd.read_parquet(interim_dir / f"{name}.parquet") for name in names}
    return Tables(**frames)


def _select_winner(results: dict[str, TuningResult], margin: float) -> tuple[str, str]:
    """Apply the configured simplicity margin to mean cross-validation PR-AUC."""
    simplicity = {"dummy": 0, "logreg": 1, "random_forest": 2, "lightgbm": 3, "catboost": 4}
    ranked = sorted(results, key=lambda name: results[name].mean_pr_auc, reverse=True)
    best_score = results[ranked[0]].mean_pr_auc
    eligible = [name for name in ranked if best_score - results[name].mean_pr_auc < margin]
    selected = min(eligible, key=lambda name: simplicity.get(name, 99))
    reason = (
        f"{selected}: CV PR-AUC {results[selected].mean_pr_auc:.4f}; "
        f"best observed was {ranked[0]} at {best_score:.4f}; simplicity margin={margin:.3f}."
    )
    return selected, reason


def _create_version_dir(task_dir: Path) -> Path:
    """Create a unique version directory using the client timezone date."""
    task_dir.mkdir(parents=True, exist_ok=True)
    date_label = datetime.now(ZoneInfo("Asia/Amman")).date().isoformat()
    base = task_dir / f"v{date_label}"
    candidate = base
    suffix = 2
    while candidate.exists():
        candidate = task_dir / f"v{date_label}-{suffix}"
        suffix += 1
    candidate.mkdir(parents=True)
    return candidate


def _joblib_bytes(value: Any) -> bytes:
    """Serialize a model to bytes for an atomic filesystem write."""
    stream = io.BytesIO()
    joblib.dump(value, stream, compress=3)
    return stream.getvalue()


def _print_summary(results: dict[str, TuningResult], winner: str, version_dir: Path) -> None:
    """Print the CV comparison and saved model version location."""
    print("Model comparison (CV PR-AUC)")
    for name, result in sorted(results.items(), key=lambda item: item[1].mean_pr_auc, reverse=True):
        print(f"{name:<16} {result.mean_pr_auc:.4f} ± {result.std_pr_auc:.4f}")
    print(f"Winner: {winner}")
    print(f"Version: {version_dir}")


def _task_artifact_root(configured: Path, task_name: str) -> Path:
    """Avoid repeating the task name when MODEL_DIR already names its folder."""
    return configured if configured.name.casefold() == task_name.casefold() else configured / task_name


if __name__ == "__main__":
    sys.exit(main())
