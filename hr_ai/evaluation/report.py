"""Generate seven evaluation figures and a self-contained HTML report."""

from __future__ import annotations

import os
import tempfile
from pathlib import Path
from typing import Any

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np
import pandas as pd
from jinja2 import Template
from sklearn.calibration import calibration_curve
from sklearn.metrics import PrecisionRecallDisplay, RocCurveDisplay, confusion_matrix

from hr_ai.tasks.base import Task
from hr_ai.utils.io import atomic_write_text


def build_evaluation_report(
    task: Task,
    report_path: Path,
    figure_dir: Path,
    *,
    test_frame: pd.DataFrame,
    labels: np.ndarray,
    calibrated_probabilities: np.ndarray,
    base_probabilities: np.ndarray,
    thresholds: dict[str, float],
    metrics: dict[str, Any],
    gates: dict[str, Any],
    cv_results: dict[str, dict[str, Any]],
    leakage: dict[str, Any],
    fairness: dict[str, Any],
    shap_result: dict[str, Any],
    calibration: dict[str, float],
) -> list[Path]:
    """Write all required plots and an Arabic-readable HTML evaluation report."""
    figure_dir.mkdir(parents=True, exist_ok=True)
    report_path.parent.mkdir(parents=True, exist_ok=True)
    target = np.asarray(labels, dtype="int8")
    calibrated = np.asarray(calibrated_probabilities, dtype="float64")
    base = np.asarray(base_probabilities, dtype="float64")
    paths: list[Path] = []

    figure, axis = plt.subplots(figsize=(8, 6))
    for model_name, record in cv_results.items():
        cv_y = np.asarray(record.get("labels", []), dtype="int8")
        cv_p = np.asarray(record.get("oof", []), dtype="float64")
        if cv_y.size and cv_y.size == cv_p.size:
            PrecisionRecallDisplay.from_predictions(cv_y, cv_p, name=model_name, ax=axis)
    PrecisionRecallDisplay.from_predictions(target, calibrated, name="winner test", ax=axis)
    axis.set_title("Precision–Recall")
    paths.append(_save_figure(figure, figure_dir / "01_precision_recall.png"))

    figure, axis = plt.subplots(figsize=(8, 6))
    RocCurveDisplay.from_predictions(target, calibrated, name="winner test", ax=axis)
    axis.set_title("ROC curve")
    paths.append(_save_figure(figure, figure_dir / "02_roc.png"))

    figure, axis = plt.subplots(figsize=(8, 6))
    for values, name in ((base, "Before calibration"), (calibrated, "After calibration")):
        observed, predicted = calibration_curve(target, values, n_bins=10, strategy="quantile")
        axis.plot(predicted, observed, marker="o", label=name)
    axis.plot([0, 1], [0, 1], linestyle="--", color="gray", label="Perfect calibration")
    axis.set(xlabel="Predicted probability", ylabel="Observed fraction", title="Probability calibration")
    axis.legend()
    paths.append(_save_figure(figure, figure_dir / "03_calibration.png"))

    figure, axis = plt.subplots(figsize=(8, 6))
    axis.hist(calibrated[target == 0], bins=20, alpha=0.65, label="Stayed")
    axis.hist(calibrated[target == 1], bins=20, alpha=0.65, label="Left")
    axis.set(xlabel="Predicted attrition probability", ylabel="Employees", title="Probability distribution")
    axis.legend()
    paths.append(_save_figure(figure, figure_dir / "04_probability_distribution.png"))

    importance = shap_result.get("global_importance", [])[:15]
    figure, axis = plt.subplots(figsize=(9, 7))
    if importance:
        names = [str(item["feature_name"]) for item in reversed(importance)]
        values = [float(item["mean_abs_shap"]) for item in reversed(importance)]
        axis.barh(names, values)
    axis.set(title="Top 15 SHAP features", xlabel="Mean absolute SHAP value")
    paths.append(_save_figure(figure, figure_dir / "05_shap_importance.png"))

    figure, axis = plt.subplots(figsize=(6, 6))
    matrix = confusion_matrix(target, calibrated >= thresholds["high"], labels=[0, 1])
    image = axis.imshow(matrix, cmap="Blues")
    for (row, column), value in np.ndenumerate(matrix):
        axis.text(column, row, str(value), ha="center", va="center")
    axis.set(
        xticks=[0, 1],
        yticks=[0, 1],
        xticklabels=["Stayed", "Left"],
        yticklabels=["Stayed", "Left"],
        xlabel="Predicted label",
        ylabel="True label",
        title="Confusion matrix",
    )
    figure.colorbar(image, ax=axis)
    paths.append(_save_figure(figure, figure_dir / "06_confusion_matrix.png"))

    figure, axis = plt.subplots(figsize=(7, 5))
    risk_rates = metrics.get("risk_levels", {})
    categories = ["low", "medium", "high"]
    rates = [float(risk_rates.get(name, {}).get("positive_rate", 0.0)) for name in categories]
    axis.bar(["Low", "Medium", "High"], rates, color=["#65a765", "#e1b742", "#c95656"])
    axis.set(
        ylabel="Observed attrition rate",
        title="Attrition by risk level",
        ylim=(0, max(0.2, max(rates, default=0) * 1.2)),
    )
    paths.append(_save_figure(figure, figure_dir / "07_risk_levels.png"))

    cv_rows = [
        {"model": name, "mean_pr_auc": record.get("mean_pr_auc"), "std_pr_auc": record.get("std_pr_auc")}
        for name, record in cv_results.items()
    ]
    html = Template(_REPORT_TEMPLATE).render(
        task=task.name,
        metrics_rows=_flatten_table_rows(metrics),
        gate_rows=_flatten_table_rows(gates),
        cv_rows=cv_rows,
        leakage=leakage,
        fairness=fairness,
        fairness_rows=_flatten_table_rows(fairness),
        shap=shap_result,
        calibration=calibration,
        thresholds=thresholds,
        figures=[path.name for path in paths],
        feature_count=sum(task.feature_definitions[name].get("kind") != "pipeline" for name in task.features),
    )
    atomic_write_text(report_path, html)
    return paths


def _flatten_table_rows(value: Any, prefix: str = "") -> list[dict[str, str]]:
    """Flatten nested report values into readable two-column HTML table rows."""
    rows: list[dict[str, str]] = []
    if isinstance(value, dict):
        for key, item in value.items():
            child = f"{prefix}.{key}" if prefix else str(key)
            rows.extend(_flatten_table_rows(item, child))
    elif isinstance(value, (list, tuple)):
        if value and any(isinstance(item, (dict, list, tuple)) for item in value):
            for index, item in enumerate(value):
                rows.extend(_flatten_table_rows(item, f"{prefix}[{index}]"))
        else:
            rows.append({"field": prefix, "value": ", ".join(_format_value(item) for item in value)})
    else:
        rows.append({"field": prefix, "value": _format_value(value)})
    return rows


def _format_value(value: Any) -> str:
    """Format scalar metrics without emitting JSON blocks."""
    if value is None:
        return "—"
    if isinstance(value, float):
        return f"{value:.6g}"
    return str(value)


def _save_figure(figure: plt.Figure, destination: Path) -> Path:
    """Save a plot using a temporary file and atomic replacement."""
    temporary_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            dir=destination.parent, prefix=f".{destination.stem}.", suffix=".png", delete=False
        ) as temporary_file:
            temporary_path = Path(temporary_file.name)
        figure.savefig(temporary_path, format="png", dpi=140, bbox_inches="tight")
        os.replace(temporary_path, destination)
    except Exception:
        if temporary_path is not None:
            temporary_path.unlink(missing_ok=True)
        raise
    finally:
        plt.close(figure)
    return destination


_REPORT_TEMPLATE = """
<!doctype html>
<html lang="ar" dir="rtl">
<head><meta charset="utf-8"><title>تقرير نموذج {{ task }}</title>
<style>body{font-family:Arial,sans-serif;max-width:1100px;margin:2rem auto;padding:0 1rem;line-height:1.7;color:#202b35}table{border-collapse:collapse;width:100%;margin:1rem 0}th,td{border:1px solid #ccd3da;padding:.5rem;text-align:right}th{background:#eef2f6}img{max-width:100%;margin:1rem 0}pre{white-space:pre-wrap;background:#f6f7f8;padding:1rem}</style></head>
<body><h1>تقرير تقييم نموذج {{ task }}</h1>
<h2>النتائج على مجموعة الاختبار</h2><table><tr><th>المقياس</th><th>القيمة</th></tr>{% for row in metrics_rows %}<tr><td>{{ row.field }}</td><td>{{ row.value }}</td></tr>{% endfor %}</table>
<h2>بوابة الاعتماد</h2><table><tr><th>البند</th><th>القيمة</th></tr>{% for row in gate_rows %}<tr><td>{{ row.field }}</td><td>{{ row.value }}</td></tr>{% endfor %}</table>
<h2>مقارنة النماذج في التحقق المتقاطع</h2><table><tr><th>النموذج</th><th>متوسط PR-AUC</th><th>الانحراف</th></tr>{% for row in cv_rows %}<tr><td>{{ row.model }}</td><td>{{ row.mean_pr_auc }}</td><td>{{ row.std_pr_auc }}</td></tr>{% endfor %}</table>
<h2>التسريب والتكرار</h2><pre>{{ leakage | tojson(indent=2) }}</pre><h2>المعايرة والعتبات</h2><pre>{{ calibration | tojson(indent=2) }}
{{ thresholds | tojson(indent=2) }}</pre>
<h2>الإنصاف</h2><table><tr><th>المجموعة أو المقياس</th><th>القيمة</th></tr>{% for row in fairness_rows %}<tr><td>{{ row.field }}</td><td>{{ row.value }}</td></tr>{% endfor %}</table><h2>أمثلة SHAP</h2><pre>{{ shap.employee_reasons | tojson(indent=2) }}</pre>
<h2>الرسوم</h2>{% for figure in figures %}<figure><img src="figures/{{ figure }}" alt="{{ figure }}"><figcaption>{{ figure }}</figcaption></figure>{% endfor %}
<p>عدد ميزات الجدول الخام: {{ feature_count }}. البيانات عامة وخيالية، واستبيانات النظام الواقعي ينبغي أن تكون مجهولة الهوية.</p>
</body></html>
"""
