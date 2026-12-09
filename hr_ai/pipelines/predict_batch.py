"""Score a batch of employees from a CSV file or the SQL Server feature view.

This command expects the task's configured predictor columns (excluding features
created inside the fitted pipeline). It can export results as CSV and, when
requested, call ``dbo.sp_SaveAttritionPrediction`` for each employee.
"""

from __future__ import annotations

import argparse
import os
import re
import sys
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path
from typing import Any

import joblib
import numpy as np
import pandas as pd
from sqlalchemy import create_engine
from sqlalchemy.engine import URL
from dotenv import load_dotenv

from hr_ai.models.threshold import assign_risk_levels
from hr_ai.tasks.factory import load_task
from hr_ai.utils.io import read_json
from hr_ai.utils.logging import configure_logging, get_logger

LOGGER = get_logger(__name__)
SQL_VIEW = "dbo.vw_AI_EmployeeFeatures"
SQL_PROCEDURE = "dbo.sp_SaveAttritionPrediction"
SQL_SAVE_STATEMENT = (
    f"EXEC {SQL_PROCEDURE} @EmployeeId=?, @ModelVersion=?, @RiskProbability=?, "
    "@RiskLevel=?, @PrimaryReason=?, @SuggestedAction=?"
)

# These aliases describe only columns whose meaning is compatible with the
# project's feature definition. In particular, overtime-day counts are not
# treated as overtime hours.
VIEW_ALIASES = {
    "employeeid": "employee_id",
    "avgdailyworkhours365d": "avg_work_hours_365",
    "absentdays90d": "absence_days_90",
    "latedays90d": "late_count_90",
    "earlyleavedays90d": "early_leave_count_90",
    "absentdays365d": "absence_days_365",
}


def build_parser() -> argparse.ArgumentParser:
    """Create the batch-scoring command-line parser."""
    parser = argparse.ArgumentParser(
        description="Score employees from a compatible CSV or dbo.vw_AI_EmployeeFeatures."
    )
    parser.add_argument("--task", default="attrition", help="Task name (default: attrition).")
    parser.add_argument("--input", type=Path, help="CSV exported from a compatible employee feature view.")
    parser.add_argument("--output", type=Path, help="Destination CSV for prediction results.")
    parser.add_argument("--version", help="Model version; defaults to artifacts/models/<task>/latest.txt.")
    parser.add_argument(
        "--connection-env",
        default="SQL_CONN",
        help="Environment variable holding a SQLAlchemy URL or ODBC connection string.",
    )
    parser.add_argument(
        "--save-to-db",
        action="store_true",
        help=f"Call {SQL_PROCEDURE} for each scored employee (requires SQL_CONN).",
    )
    parser.add_argument(
        "--batch-size",
        type=int,
        default=128,
        help="Rows per SHAP explanation batch (default: 128).",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    """Load a model, score a batch, export results, and optionally save to SQL."""
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.batch_size < 1:
        parser.error("--batch-size must be a positive integer.")

    configure_logging()
    task = load_task(args.task)
    app = task.app_config
    # Make the documented project-local .env usable for SQL batch runs.
    # Environment variables already supplied by the shell keep precedence.
    load_dotenv(app.project_root / ".env", override=False)
    task_root = app.paths["artifacts"] / task.name
    version_dir = _resolve_version(task_root, args.version)
    model_card = read_json(version_dir / "model_card.json")
    if not model_card.get("gates", {}).get("passed", False):
        raise RuntimeError(
            f"Model {version_dir.name} has not passed the release gates; batch scoring was stopped."
        )

    metrics = read_json(version_dir / "metrics.json")
    thresholds = {key: float(value) for key, value in metrics["thresholds"].items()}
    pipeline = joblib.load(version_dir / "pipeline.joblib")
    base_pipeline = joblib.load(version_dir / "base_pipeline.joblib")
    predictor_names = [
        name for name in task.features
        if task.feature_definitions[name].get("kind") != "pipeline"
    ]

    if args.input:
        if not args.input.is_file():
            raise FileNotFoundError(f"Input CSV does not exist: {args.input}")
        source = pd.read_csv(args.input)
    else:
        source = _read_sql_view(args.connection_env)

    normalized = _normalize_input(source)
    missing = [name for name in predictor_names if name not in normalized.columns]
    if missing:
        raise ValueError(
            "Input is missing model columns: " + ", ".join(missing) + ". "
            "The current SQL view does not yet provide the complete model feature set; "
            "see the project's configs/tasks/attrition.yaml and align the view before scoring."
        )
    if task.entity not in normalized.columns:
        raise ValueError(
            f"Input must include employee identifier {task.entity!r} "
            "(SQL view alias: EmployeeId)."
        )

    employee_ids = pd.to_numeric(normalized[task.entity], errors="raise")
    if employee_ids.isna().any():
        raise ValueError("Input contains a missing employee identifier.")
    if employee_ids.duplicated().any():
        duplicates = employee_ids.loc[employee_ids.duplicated()].astype(str).head(5).tolist()
        raise ValueError(f"Input contains duplicate employee identifiers, for example: {duplicates}.")
    normalized[task.entity] = employee_ids.astype("int64")

    X = _prepare_predictors(normalized, predictor_names, task.feature_definitions)
    probabilities = pipeline.predict_proba(X)[:, 1]
    levels = assign_risk_levels(probabilities, thresholds)
    shap_reasons = _explain_batch(base_pipeline, X, task, args.batch_size)
    output = _build_results(
        normalized[task.entity].to_numpy(),
        probabilities,
        levels,
        shap_reasons,
        version_dir.name,
    )

    output_path = args.output or (
        app.paths["reports"] / f"{task.name}_predictions_{version_dir.name}.csv"
    )
    if not output_path.is_absolute():
        output_path = app.project_root / output_path
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output.to_csv(output_path, index=False, encoding="utf-8-sig")
    print(f"Scored {len(output)} employees with {version_dir.name}.")
    print(f"CSV: {output_path}")

    if args.save_to_db:
        _save_to_sql(output, args.connection_env)
        print(f"Saved {len(output)} predictions through {SQL_PROCEDURE}.")
    return 0


def _resolve_version(task_root: Path, requested: str | None) -> Path:
    """Resolve an explicit model version or the project's latest pointer."""
    if requested:
        version_dir = task_root / requested
        if not version_dir.is_dir():
            raise FileNotFoundError(f"Model version directory does not exist: {version_dir}")
        return version_dir

    latest_path = task_root / "latest.txt"
    if not latest_path.is_file():
        raise FileNotFoundError(f"No latest model pointer exists: {latest_path}")
    version_name = latest_path.read_text(encoding="utf-8").strip()
    version_dir = task_root / version_name
    if not version_name or not version_dir.is_dir():
        raise FileNotFoundError(f"latest.txt points to a missing model version: {version_name!r}")
    return version_dir


def _normalize_input(frame: pd.DataFrame) -> pd.DataFrame:
    """Normalize SQL/PascalCase or CSV headers to the project's snake_case names."""
    if frame.empty:
        raise ValueError("Input contains no employee rows.")
    result = frame.copy()
    renamed: dict[Any, str] = {}
    for column in result.columns:
        snake = _snake_case(str(column))
        compact = re.sub(r"[^a-z0-9]", "", str(column).casefold())
        renamed[column] = VIEW_ALIASES.get(compact, snake)

    names = list(renamed.values())
    duplicates = sorted({name for name in names if names.count(name) > 1})
    if duplicates:
        raise ValueError(f"Input columns collide after name normalization: {duplicates}.")
    return result.rename(columns=renamed)


def _snake_case(value: str) -> str:
    """Convert common PascalCase and SQL aliases to snake_case."""
    value = re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", value.strip())
    value = re.sub(r"([A-Z])([A-Z][a-z])", r"\1_\2", value)
    return re.sub(r"[^A-Za-z0-9]+", "_", value).strip("_").lower()


def _prepare_predictors(
    frame: pd.DataFrame,
    predictor_names: list[str],
    definitions: dict[str, dict[str, Any]],
) -> pd.DataFrame:
    """Select and type predictors in the exact order used by the trained pipeline."""
    predictors = frame.loc[:, predictor_names].copy()
    for name in predictor_names:
        if definitions[name].get("dtype") == "numeric":
            predictors[name] = pd.to_numeric(predictors[name], errors="coerce")
        else:
            predictors[name] = predictors[name].astype("string")
    return predictors


def _read_sql_view(connection_env: str) -> pd.DataFrame:
    """Read all rows from the configured SQL Server feature view."""
    connection_string = os.environ.get(connection_env)
    if not connection_string:
        raise ValueError(
            f"SQL connection is not configured. Set the {connection_env} environment variable "
            "or provide --input with a CSV file."
        )
    engine = _create_engine(connection_string)
    try:
        with engine.connect() as connection:
            return pd.read_sql_query(f"SELECT * FROM {SQL_VIEW}", connection)
    finally:
        engine.dispose()


def _create_engine(connection_string: str) -> Any:
    """Create a SQLAlchemy engine from a URL or an ODBC connection string."""
    if "://" in connection_string:
        return create_engine(connection_string)
    return create_engine(URL.create("mssql+pyodbc", query={"odbc_connect": connection_string}))


def _explain_batch(
    base_pipeline: Any,
    predictors: pd.DataFrame,
    task: Any,
    batch_size: int,
) -> list[tuple[str, str]]:
    """Return the leading positive SHAP factor and its configured action per row."""
    try:
        import shap
    except ImportError as error:
        raise RuntimeError("The project SHAP dependency is required to create batch explanations.") from error

    transform = base_pipeline[:-1]
    model = base_pipeline.named_steps["model"]
    explainer = shap.TreeExplainer(model)
    name_mapping = base_pipeline.named_steps["sanitize"].name_mapping_
    original_features = [*predictors.columns, *task.features]
    grouped_positions: dict[str, list[int]] = {}
    # The transformed column order is stable after fitting; inspect one row to
    # map one-hot and missing-value indicators back to their source feature.
    transformed_sample = transform.transform(predictors.iloc[:1])
    transformed_names = [str(name) for name in transformed_sample.columns]
    for position, sanitized_name in enumerate(transformed_names):
        original_name = name_mapping.get(sanitized_name, sanitized_name)
        source_name = _source_feature(original_name, original_features)
        grouped_positions.setdefault(source_name, []).append(position)

    definitions = task.feature_definitions
    reasons: list[tuple[str, str]] = []
    for start in range(0, len(predictors), batch_size):
        batch = predictors.iloc[start : start + batch_size]
        transformed = transform.transform(batch)
        explanation = explainer(transformed)
        values = _positive_class_values(explanation.values)
        for row_values in values:
            contributions = {
                feature: float(row_values[positions].sum())
                for feature, positions in grouped_positions.items()
            }
            positive = [(name, value) for name, value in contributions.items() if value > 0]
            if positive:
                feature_name, contribution = max(positive, key=lambda item: item[1])
                factor_name = definitions.get(feature_name, {}).get("display_ar", feature_name)
                factor = f"{factor_name} (SHAP +{contribution:.3f})"
                action = definitions.get(feature_name, {}).get("recommendation_ar") or "مراجعة بشرية للبيانات والسياق."
            else:
                factor = "لا توجد مساهمة موجبة واضحة من الميزات"
                action = "مراجعة بشرية للبيانات والسياق قبل اتخاذ أي إجراء."
            reasons.append((factor[:250], action[:250]))
    return reasons


def _positive_class_values(values: Any) -> np.ndarray:
    """Normalize SHAP binary-class results to a rows-by-features matrix."""
    if isinstance(values, list):
        values = values[1] if len(values) > 1 else values[0]
    array = np.asarray(values)
    if array.ndim == 3:
        array = array[:, :, 1]
    if array.ndim != 2:
        raise ValueError(f"Unexpected SHAP result shape: {array.shape}.")
    return array


def _source_feature(processed_name: str, feature_names: list[str]) -> str:
    """Map one-hot and missing-indicator columns to configured source names."""
    for feature in sorted(set(feature_names), key=len, reverse=True):
        if processed_name == feature or processed_name.startswith(f"{feature}_"):
            return feature
        if processed_name.startswith(f"missingindicator_{feature}"):
            return feature
    return processed_name


def _build_results(
    employee_ids: np.ndarray,
    probabilities: np.ndarray,
    levels: np.ndarray,
    shap_reasons: list[tuple[str, str]],
    version: str,
) -> pd.DataFrame:
    """Create the result contract consumed by the SQL stored procedure."""
    if not (len(employee_ids) == len(probabilities) == len(levels) == len(shap_reasons)):
        raise ValueError("Prediction output components have inconsistent row counts.")
    return pd.DataFrame(
        {
            "EmployeeId": employee_ids.astype("int64"),
            "ModelVersion": version,
            # SQL RiskProbability is stored on a 0..100 percent scale.
            "RiskProbability": np.round(np.asarray(probabilities) * 100.0, 2),
            "RiskLevel": [str(level).capitalize() for level in levels],
            "TopShapFactor": [factor for factor, _ in shap_reasons],
            "SuggestedAction": [action for _, action in shap_reasons],
        }
    )


def _save_to_sql(results: pd.DataFrame, connection_env: str) -> None:
    """Persist scored rows through the project's SQL Server stored procedure."""
    connection_string = os.environ.get(connection_env)
    if not connection_string:
        raise ValueError(f"Set {connection_env} before using --save-to-db.")
    engine = _create_engine(connection_string)
    try:
        with engine.begin() as connection:
            for row in results.itertuples(index=False):
                # The stored procedure accepts a 0..1 fraction and converts
                # it to percent. Keep four decimal places in the fraction so
                # its DECIMAL(7,4) parameter preserves the percent to 2 dp.
                probability = (Decimal(str(row.RiskProbability)) / Decimal("100")).quantize(
                    Decimal("0.0001"), rounding=ROUND_HALF_UP
                )
                connection.exec_driver_sql(
                    SQL_SAVE_STATEMENT,
                    (
                        int(row.EmployeeId),
                        str(row.ModelVersion),
                        probability,
                        str(row.RiskLevel),
                        str(row.TopShapFactor),
                        str(row.SuggestedAction),
                    ),
                )
    finally:
        engine.dispose()


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (FileNotFoundError, RuntimeError, ValueError, KeyError) as error:
        print(f"Error: {error}", file=sys.stderr)
        raise SystemExit(2) from error
