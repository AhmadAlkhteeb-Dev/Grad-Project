"""Evaluate a trained model with nested cross-validation by default."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import Any

import joblib
import pandas as pd

from hr_ai.data.split import load_splits
from hr_ai.evaluation.fairness import fairness_report
from hr_ai.evaluation.metrics import evaluate_probabilities
from hr_ai.evaluation.report import build_evaluation_report
from hr_ai.tasks.factory import load_task
from hr_ai.utils.io import atomic_write_json, atomic_write_text, read_json, sha256_file
from hr_ai.utils.logging import configure_logging, get_logger

LOGGER = get_logger(__name__)


def build_parser() -> argparse.ArgumentParser:
    """Create the model evaluation command-line parser."""
    parser = argparse.ArgumentParser(description="Evaluate a saved model using nested cross-validation.")
    parser.add_argument("--task", required=True)
    parser.add_argument("--version", help="Optional model version directory name.")
    parser.add_argument("--reviewed", action="store_true", help="Record human review for a high ROC-AUC result.")
    parser.add_argument(
        "--test-diagnostic",
        action="store_true",
        help="Run the saved test partition for diagnostics only; it cannot approve or promote a model.",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    """Evaluate the saved model, update its card and report, and apply release gates."""
    parser = build_parser()
    args = parser.parse_args(argv)
    configure_logging()
    task = load_task(args.task)
    if not args.test_diagnostic:
        from hr_ai.pipelines.nested_evaluate import evaluate_nested_candidate

        return evaluate_nested_candidate(task, args.version, reviewed=args.reviewed)

    app = task.app_config
    task_root = _task_artifact_root(app.paths["artifacts"], task.name)
    version_dir = _resolve_version(task_root, args.version)
    feature_path = app.paths["processed"] / "features.parquet"
    expected_hash = sha256_file(feature_path)
    features = pd.read_parquet(feature_path)
    if features.index.name != task.entity:
        if task.entity in features.columns:
            features = features.set_index(task.entity)
        else:
            raise ValueError(f"Feature table has no employee identifier {task.entity!r}.")
    ids = [int(value) for value in features.index]
    splits = load_splits(
        app.paths["processed"], employee_ids=ids, feature_hash=expected_hash
    )
    test_frame = features.loc[splits.test]
    predictor_names = [
        name for name in task.features
        if task.feature_definitions[name].get("kind") != "pipeline"
    ]
    X_test = test_frame[predictor_names]
    y_test = test_frame[task.label_column].astype("int8").to_numpy()
    calibrated = joblib.load(version_dir / "pipeline.joblib")
    base_pipeline = joblib.load(version_dir / "base_pipeline.joblib")
    probabilities = calibrated.predict_proba(X_test)[:, 1]
    base_probabilities = base_pipeline.predict_proba(X_test)[:, 1]
    stored_metrics = read_json(version_dir / "metrics.json")
    card = read_json(version_dir / "model_card.json")
    thresholds = {key: float(value) for key, value in stored_metrics["thresholds"].items()}
    test_metrics = evaluate_probabilities(y_test, probabilities, thresholds, seed=app.seed)
    baseline_brier = float(test_metrics["base_rate"]) * (1.0 - float(test_metrics["base_rate"]))
    test_metrics["brier_skill_score"] = (
        1.0 - float(test_metrics["brier"]) / baseline_brier if baseline_brier > 0 else None
    )
    fairness = fairness_report(X_test, y_test, probabilities, thresholds["high"])
    leakage = read_json(app.paths["processed"] / "leakage_audit.json")
    gate_result = _check_gates(task, test_metrics, leakage, reviewed=args.reviewed)

    stored_metrics["test_diagnostic"] = test_metrics
    stored_metrics["fairness_diagnostic"] = fairness
    diagnostic_gates = {
        "passed": False,
        "mode": "diagnostic_only",
        "failed": ["test-partition diagnostics do not approve or promote a model"],
    }
    card["testDiagnostic"] = {
        "prAuc": test_metrics["pr_auc"],
        "prAucCi95": test_metrics["pr_auc_ci95"],
        "rocAuc": test_metrics["roc_auc"],
        "rocAucCi95": test_metrics["roc_auc_ci95"],
        "brier": test_metrics["brier"],
        "brierSkillScore": test_metrics["brier_skill_score"],
        "precisionAtHigh": test_metrics["precision_at_high"],
        "recallAtHigh": test_metrics["recall_at_high"],
        "liftAt10": test_metrics["lift_at_10"],
        "confusionMatrix": test_metrics["confusion_matrix"],
    }
    card["fairnessDiagnostic"] = fairness
    atomic_write_json(version_dir / "metrics.json", stored_metrics)
    atomic_write_json(version_dir / "model_card.json", card)

    report_date = version_dir.name.removeprefix("v").split("-")
    date_part = "-".join(report_date[:3])
    report_path = app.paths["reports"] / f"{task.name}_v{date_part}.html"
    cv_results = stored_metrics.get("cv", {})
    shap_result = card.get("shap", {"global_importance": [], "employee_reasons": {}})
    calibration = stored_metrics.get("calibration", {})
    build_evaluation_report(
        task,
        report_path,
        app.paths["reports"] / "figures",
        test_frame=test_frame,
        labels=y_test,
        calibrated_probabilities=probabilities,
        base_probabilities=base_probabilities,
        thresholds=thresholds,
        metrics=test_metrics,
        gates=diagnostic_gates,
        cv_results=cv_results,
        leakage=leakage,
        fairness=fairness,
        shap_result=shap_result,
        calibration=calibration,
    )
    _print_summary(test_metrics, diagnostic_gates, report_path)
    print("Diagnostic only: latest.txt was not changed.")
    return 0


def _resolve_version(task_root: Path, requested: str | None) -> Path:
    """Resolve the explicit, latest, or newest available model version."""
    if requested:
        candidate = task_root / requested
        if not candidate.is_dir():
            raise FileNotFoundError(f"Model version directory does not exist: {candidate}")
        return candidate
    latest_path = task_root / "latest.txt"
    if latest_path.is_file():
        name = latest_path.read_text(encoding="utf-8").strip()
        candidate = task_root / name
        if candidate.is_dir():
            return candidate
    versions = sorted(
        (path for path in task_root.glob("v*") if path.is_dir()),
        key=lambda path: path.stat().st_mtime,
    )
    if not versions:
        raise FileNotFoundError(f"No trained model versions found under {task_root}.")
    return versions[-1]


def _check_gates(
    task: Any,
    metrics: dict[str, Any],
    leakage: dict[str, Any],
    *,
    reviewed: bool,
) -> dict[str, Any]:
    """Evaluate the model release gates, including Brier skill over prevalence."""
    settings = task.config.gates
    failures: list[str] = []
    base_rate = float(metrics["base_rate"])
    minimum_pr = float(settings.get("min_pr_auc_over_base_rate", 2.0)) * base_rate
    if metrics["pr_auc"] < minimum_pr:
        failures.append(f"test PR-AUC {metrics['pr_auc']:.4f} is below {minimum_pr:.4f} (base-rate gate)")
    if leakage.get("suspicious_features"):
        failures.append(f"leakage audit found {leakage['suspicious_features']}")
    maximum_roc = float(settings.get("max_roc_auc_without_review", 0.95))
    if metrics["roc_auc"] > maximum_roc and not reviewed:
        failures.append(f"test ROC-AUC {metrics['roc_auc']:.4f} exceeds {maximum_roc:.2f} without review")
    base_brier = base_rate * (1.0 - base_rate)
    brier_skill_score = metrics.get("brier_skill_score")
    if brier_skill_score is None and base_brier > 0:
        brier_skill_score = 1.0 - float(metrics["brier"]) / base_brier
    minimum_brier_skill = float(settings.get("min_brier_skill_score", 0.05))
    if brier_skill_score is None or float(brier_skill_score) < minimum_brier_skill:
        observed = "undefined" if brier_skill_score is None else f"{float(brier_skill_score):.4f}"
        failures.append(
            f"Brier skill score {observed} is below the required {minimum_brier_skill:.4f}"
        )
    if metrics["pr_auc_ci95"][0] <= base_rate:
        failures.append("the lower 95% PR-AUC confidence bound does not exceed the test base rate")
    return {
        "passed": not failures,
        "failed": failures,
        "reviewed": reviewed,
    }


def _print_summary(metrics: dict[str, Any], gates: dict[str, Any], report_path: Path) -> None:
    """Print the final test result and release gate status."""
    print(f"Test PR-AUC: {metrics['pr_auc']:.4f} {metrics['pr_auc_ci95']}")
    brier_skill = metrics.get("brier_skill_score")
    skill_text = "undefined" if brier_skill is None else f"{float(brier_skill):.4f}"
    print(
        f"Test ROC-AUC: {metrics['roc_auc']:.4f}; Brier: {metrics['brier']:.4f}; "
        f"Brier skill score: {skill_text}"
    )
    print(f"Gates: {'PASSED' if gates['passed'] else 'FAILED'}")
    if gates["failed"]:
        for failure in gates["failed"]:
            print(f"- {failure}")
    print(f"Report: {report_path}")


def _task_artifact_root(configured: Path, task_name: str) -> Path:
    """Resolve the task folder when MODEL_DIR may already include its name."""
    return configured if configured.name.casefold() == task_name.casefold() else configured / task_name


if __name__ == "__main__":
    sys.exit(main())
