"""Run nested cross-validation on training rows and apply model release gates."""

from __future__ import annotations

import html
from pathlib import Path
from typing import Any

import pandas as pd

from hr_ai.data.split import load_splits
from hr_ai.evaluation.nested_cv import run_nested_cross_validation
from hr_ai.tasks.base import Task
from hr_ai.utils.io import atomic_write_json, atomic_write_text, read_json, sha256_file
from hr_ai.utils.logging import get_logger

LOGGER = get_logger(__name__)


def evaluate_nested_candidate(task: Task, requested_version: str | None, *, reviewed: bool) -> int:
    """Evaluate one saved candidate using only its saved training partition."""
    app = task.app_config
    task_root = _task_artifact_root(app.paths["artifacts"], task.name)
    version_dir = _resolve_version(task_root, requested_version)
    metrics_path = version_dir / "metrics.json"
    card_path = version_dir / "model_card.json"
    metrics = read_json(metrics_path)
    card = read_json(card_path)

    feature_path = app.paths["processed"] / "features.parquet"
    feature_hash = sha256_file(feature_path)
    features = pd.read_parquet(feature_path)
    if features.index.name != task.entity:
        if task.entity in features.columns:
            features = features.set_index(task.entity)
        else:
            raise ValueError(f"Feature table has no employee identifier {task.entity!r}.")
    splits = load_splits(
        app.paths["processed"],
        employee_ids=[int(value) for value in features.index],
        feature_hash=feature_hash,
    )
    train_frame = features.loc[splits.train].copy()

    # Reuse exactly the model families compared during final training.
    model_names = list(metrics.get("cv", {}))
    if not model_names:
        model_names = list(task.models)
    trial_counts: dict[str, int] = {}
    for name in model_names:
        configured = task.config.n_trials
        trial_counts[name] = int(configured.get(name, 1)) if isinstance(configured, dict) else int(configured)

    nested = run_nested_cross_validation(
        task,
        train_frame,
        model_names,
        trial_counts,
        trial_dir=version_dir / "nested_trials",
    )
    leakage_path = app.paths["processed"] / "leakage_audit.json"
    leakage = read_json(leakage_path) if leakage_path.is_file() else {}
    gates = _check_nested_gates(task, nested, leakage, reviewed=reviewed)

    metrics["nested_cv"] = nested
    metrics["gates"] = gates
    card["nestedCv"] = nested
    card["gates"] = gates
    card["reviewed"] = reviewed
    atomic_write_json(metrics_path, metrics)
    atomic_write_json(card_path, card)

    report_path = app.paths["reports"] / f"{task.name}_nested_{version_dir.name}.html"
    atomic_write_text(report_path, _render_report(task, version_dir.name, nested, gates))

    # Keep the current production pointer unchanged until the complete nested
    # result has been written and every release gate has passed.
    if gates["passed"]:
        atomic_write_text(task_root / "latest.txt", version_dir.name + "\n")

    _print_summary(version_dir.name, nested, gates, report_path)
    return 0 if gates["passed"] else 2


def _check_nested_gates(
    task: Task,
    metrics: dict[str, Any],
    leakage: dict[str, Any],
    *,
    reviewed: bool,
) -> dict[str, Any]:
    """Apply PR-AUC, Brier-skill, ROC-AUC, and leakage gates to outer folds."""
    settings = task.config.gates
    failures: list[str] = []
    base_rate = float(metrics["base_rate"])
    minimum_pr = float(settings.get("min_pr_auc_over_base_rate", 2.0)) * base_rate
    mean_outer_pr = float(metrics["mean_outer_pr_auc"])
    if mean_outer_pr < minimum_pr:
        failures.append(
            f"mean outer-fold PR-AUC {mean_outer_pr:.4f} is below {minimum_pr:.4f} "
            "(training base-rate gate)"
        )

    brier_skill = metrics.get("pooled_outer_brier_skill_score")
    minimum_brier_skill = float(settings.get("min_brier_skill_score", 0.05))
    if brier_skill is None or float(brier_skill) < minimum_brier_skill:
        observed = "undefined" if brier_skill is None else f"{float(brier_skill):.4f}"
        failures.append(
            f"outer-fold Brier skill score {observed} is below {minimum_brier_skill:.4f}"
        )

    maximum_roc = float(settings.get("max_roc_auc_without_review", 0.95))
    mean_roc = float(metrics["mean_outer_roc_auc"])
    if mean_roc > maximum_roc and not reviewed:
        failures.append(
            f"mean outer-fold ROC-AUC {mean_roc:.4f} exceeds {maximum_roc:.2f} without human review"
        )
    suspicious = leakage.get("suspicious_features", [])
    if suspicious:
        failures.append(f"leakage audit found {suspicious}")

    return {
        "passed": not failures,
        "mode": "nested_cv_training_only",
        "reviewed": reviewed,
        "pr_auc_gate": "mean_outer_pr_auc",
        "thresholds": {
            "minimum_mean_outer_pr_auc": minimum_pr,
            "minimum_brier_skill_score": minimum_brier_skill,
            "maximum_mean_outer_roc_auc_without_review": maximum_roc,
        },
        "failed": failures,
    }


def _render_report(task: Task, version: str, metrics: dict[str, Any], gates: dict[str, Any]) -> str:
    """Render a small HTML report containing only nested-CV results."""
    summary_rows = [
        ("Mean outer-fold PR-AUC", f"{metrics['mean_outer_pr_auc']:.4f}"),
        ("Outer-fold PR-AUC standard deviation", f"{metrics['std_outer_pr_auc']:.4f}"),
        ("Pooled outer-fold PR-AUC", f"{metrics['pooled_outer_pr_auc']:.4f}"),
        ("Mean outer-fold ROC-AUC", f"{metrics['mean_outer_roc_auc']:.4f}"),
        ("Pooled outer-fold Brier", f"{metrics['pooled_outer_brier']:.4f}"),
        ("Pooled outer-fold Brier skill score", f"{metrics['pooled_outer_brier_skill_score']:.4f}"),
        ("Base rate", f"{metrics['base_rate']:.4f}"),
        ("Release gate", "PASSED" if gates["passed"] else "FAILED"),
    ]
    summary = "".join(
        f"<tr><th>{html.escape(label)}</th><td>{html.escape(value)}</td></tr>"
        for label, value in summary_rows
    )
    fold_rows = "".join(
        "<tr>"
        f"<td>{row['fold']}</td><td>{html.escape(row['winner'])}</td>"
        f"<td>{row['outer_pr_auc']:.4f}</td><td>{row['outer_roc_auc']:.4f}</td>"
        f"<td>{row['outer_brier']:.4f}</td><td>{row['validation_rows']}</td>"
        "</tr>"
        for row in metrics["folds"]
    )
    failures = "".join(f"<li>{html.escape(item)}</li>" for item in gates["failed"])
    if not failures:
        failures = "<li>All configured release gates passed.</li>"
    return f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><title>Nested CV: {html.escape(task.name)}</title>
<style>body{{font-family:Arial,sans-serif;max-width:1000px;margin:2rem auto;line-height:1.5}}table{{border-collapse:collapse;width:100%;margin:1rem 0}}th,td{{border:1px solid #ccd3da;padding:.5rem;text-align:left}}th{{background:#eef2f6}}</style></head>
<body><h1>Nested cross-validation report</h1><p>Task: {html.escape(task.name)}; model: {html.escape(version)}</p>
<p>Outer folds evaluate models selected by full inner-fold tuning. Only rows in the saved training partition are used.</p>
<h2>Summary</h2><table>{summary}</table>
<h2>Outer folds</h2><table><tr><th>Fold</th><th>Selected model</th><th>PR-AUC</th><th>ROC-AUC</th><th>Brier</th><th>Rows</th></tr>{fold_rows}</table>
<h2>Gate details</h2><ul>{failures}</ul></body></html>"""


def _resolve_version(task_root: Path, requested: str | None) -> Path:
    if requested:
        candidate = task_root / requested
        if not candidate.is_dir():
            raise FileNotFoundError(f"Model version directory does not exist: {candidate}")
        return candidate
    latest_path = task_root / "latest.txt"
    if not latest_path.is_file():
        raise FileNotFoundError(f"No latest model pointer exists: {latest_path}")
    version = latest_path.read_text(encoding="utf-8").strip()
    candidate = task_root / version
    if not version or not candidate.is_dir():
        raise FileNotFoundError(f"latest.txt points to a missing model version: {version!r}")
    return candidate


def _task_artifact_root(configured: Path, task_name: str) -> Path:
    return configured if configured.name.casefold() == task_name.casefold() else configured / task_name


def _print_summary(version: str, metrics: dict[str, Any], gates: dict[str, Any], report: Path) -> None:
    print(f"Model version: {version}")
    print(f"Nested outer PR-AUC: {metrics['mean_outer_pr_auc']:.4f} ± {metrics['std_outer_pr_auc']:.4f}")
    print(f"Pooled outer Brier skill score: {metrics['pooled_outer_brier_skill_score']:.4f}")
    print(f"Gates: {'PASSED' if gates['passed'] else 'FAILED'}")
    for failure in gates["failed"]:
        print(f"- {failure}")
    print(f"Report: {report}")
