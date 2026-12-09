"""Schema validation and quality reporting for unified HR tables."""

from __future__ import annotations

from typing import Any

import pandas as pd
from pandera.errors import SchemaError, SchemaErrors
from pydantic import BaseModel, ConfigDict, Field

from hr_ai.contracts.data_schemas import TABLE_SCHEMAS, check_referential_integrity
from hr_ai.data.sources.base import Tables
from hr_ai.utils.logging import get_logger

LOGGER = get_logger(__name__)


class QualityReport(BaseModel):
    """Validated summary of dataset shape, missingness, and quality checks."""

    model_config = ConfigDict(extra="forbid")

    rows_per_table: dict[str, int | None]
    nulls_per_column: dict[str, dict[str, int]]
    duplicates_removed: dict[str, int]
    holidays_detected: list[str]
    inferred_shift: dict[str, str] | None
    absence_rate: float | None
    missing_punch_count: int
    positive_label_rate: float | None
    outlier_summary: dict[str, dict[str, Any]]
    dropped_columns: list[str] = Field(default_factory=list)
    profile_duplicate_summary: dict[str, Any] = Field(default_factory=dict)


class DataValidationError(ValueError):
    """Raised after all schema and referential integrity failures are collected."""

    def __init__(self, errors: list[str]) -> None:
        """Create one readable exception from the complete error list.

        Args:
            errors: All detected data validation messages.
        """
        self.errors = errors
        super().__init__("Data validation failed:\n- " + "\n- ".join(errors))


def validate_tables(tables: Tables) -> QualityReport:
    """Validate every available table and return its quality report.

    All schema and employee-reference problems are collected before a single
    ``DataValidationError`` is raised.

    Args:
        tables: Cleaned unified HR tables.

    Raises:
        DataValidationError: If one or more table or reference checks fail.
    """
    frames: dict[str, pd.DataFrame | None] = {
        "employees": tables.employees,
        "attendance": tables.attendance,
        "performance": tables.performance,
        "surveys": tables.surveys,
        "attributes": tables.attributes,
        "leaves": tables.leaves,
        "salary_requests": tables.salary_requests,
        "training": tables.training,
    }
    errors: list[str] = []
    for table_name, schema in TABLE_SCHEMAS.items():
        frame = frames[table_name]
        if frame is None:
            continue
        try:
            schema.validate(frame, lazy=True)
        except SchemaErrors as error:
            errors.extend(_format_schema_errors(table_name, error))
        except SchemaError as error:
            errors.append(f"{table_name}: {error}")

    if "employee_id" not in tables.employees.columns:
        errors.append("employees is missing employee_id required for referential integrity.")
    else:
        errors.extend(check_referential_integrity(tables))

    metadata = tables.employees.attrs.get("hr_ai_quality_metadata", {})
    dropped_columns = list(metadata.get("dropped_columns", []))
    for table_name, frame in frames.items():
        if frame is None:
            continue
        leaked_columns = sorted(set(dropped_columns) & set(frame.columns))
        if leaked_columns:
            errors.append(
                f"{table_name} contains configured dropped column(s): {leaked_columns}."
            )

    if errors:
        raise DataValidationError(errors)

    report = _build_quality_report(tables, frames, metadata, dropped_columns)
    LOGGER.info("Validated HR tables successfully: %s", report.rows_per_table)
    return report


def _format_schema_errors(table_name: str, error: SchemaErrors) -> list[str]:
    """Convert Pandera failure cases into concise table-specific messages.

    Args:
        table_name: Logical name of the invalid table.
        error: Pandera's collected schema errors.
    """
    failure_cases = error.failure_cases
    formatted: list[str] = []
    for case in failure_cases.to_dict(orient="records"):
        details = "; ".join(
            f"{key}={value!r}"
            for key, value in case.items()
            if value is not None and not (isinstance(value, float) and pd.isna(value))
        )
        formatted.append(f"{table_name}: {details or str(error)}")
    return formatted or [f"{table_name}: {error}"]


def _build_quality_report(
    tables: Tables,
    frames: dict[str, pd.DataFrame | None],
    metadata: dict[str, Any],
    dropped_columns: list[str],
) -> QualityReport:
    """Build the pydantic report after validation succeeds.

    Args:
        tables: Cleaned unified tables.
        frames: Named table frames, including optional None values.
        metadata: Metrics attached by the cleaning stage.
        dropped_columns: Original columns excluded by the source adapter.
    """
    rows_per_table = {
        name: len(frame) if frame is not None else None for name, frame in frames.items()
    }
    nulls_per_column = {
        name: {str(column): int(count) for column, count in frame.isna().sum().items()}
        if frame is not None
        else {}
        for name, frame in frames.items()
    }
    duplicates_removed = {
        name: int(count)
        for name, count in metadata.get("duplicates_removed", {}).items()
    }
    outlier_summary = {
        name: dict(summary)
        for name, summary in metadata.get("outlier_summary", {}).items()
    }
    attendance_flags = tables.attendance.attrs.get("work_hours_over_16")
    if attendance_flags is not None:
        outlier_summary.setdefault("attendance", {})["work_hours_over_16"] = attendance_flags

    holidays = tables.attendance.attrs.get("holidays_detected", [])
    holidays_detected = sorted({_to_iso_date(value) for value in holidays})
    inferred_shift = tables.attendance.attrs.get("inferred_shift")
    if inferred_shift is not None:
        inferred_shift = {str(key): str(value) for key, value in inferred_shift.items()}

    absence_rate: float | None = None
    missing_punch_count = 0
    if not tables.attendance.empty:
        absence_rate = float(tables.attendance["is_absent"].mean())
        missing_punch_count = int(tables.attendance["missing_punch"].sum())

    positive_label_rate: float | None = None
    if "left" in tables.employees.columns and not tables.employees.empty:
        positive_label_rate = float(tables.employees["left"].mean())

    return QualityReport(
        rows_per_table=rows_per_table,
        nulls_per_column=nulls_per_column,
        duplicates_removed=duplicates_removed,
        holidays_detected=holidays_detected,
        inferred_shift=inferred_shift,
        absence_rate=absence_rate,
        missing_punch_count=missing_punch_count,
        positive_label_rate=positive_label_rate,
        outlier_summary=outlier_summary,
        dropped_columns=dropped_columns,
        profile_duplicate_summary=dict(tables.employees.attrs.get("profile_duplicate_summary", {})),
    )


def _to_iso_date(value: Any) -> str:
    """Convert a date-like holiday value to an ISO date string.

    Args:
        value: Python date, pandas timestamp, or string representation.
    """
    parsed = pd.Timestamp(value)
    return parsed.date().isoformat()