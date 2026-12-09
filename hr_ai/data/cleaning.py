"""Deterministic cleaning helpers for unified HR data tables."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from numbers import Integral
from typing import Any

import pandas as pd

from hr_ai.data.sources.base import Tables
from hr_ai.utils.logging import get_logger

LOGGER = get_logger(__name__)
_IQR_MULTIPLIER = 1.5
_WORK_HOURS_LIMIT = 16.0
_DEPARTMENT_VALUES = {
    "human resources": "Human Resources",
    "hr": "Human Resources",
    "research & development": "Research & Development",
    "research and development": "Research & Development",
    "research development": "Research & Development",
    "r&d": "Research & Development",
    "sales": "Sales",
}
_BUSINESS_TRAVEL_VALUES = {
    "non-travel": "Non-Travel",
    "non travel": "Non-Travel",
    "travel frequently": "Travel_Frequently",
    "travel rarely": "Travel_Rarely",
}


def clean_tables(
    tables: Tables,
    dropped_columns: Sequence[str] | None = None,
) -> Tables:
    """Clean each available table and attach cleaning metrics for validation.

    Args:
        tables: Unified tables loaded from a configured source.
        dropped_columns: Source columns excluded before table construction.

    Returns:
        New tables with standardized values, types, ordering, and metadata.
    """
    cleaned = Tables(
        employees=clean_employees(tables.employees),
        attendance=clean_attendance(tables.attendance),
        performance=clean_performance(tables.performance),
        surveys=clean_surveys(tables.surveys),
        attributes=clean_attributes(tables.attributes),
        leaves=clean_leaves(tables.leaves) if tables.leaves is not None else None,
        salary_requests=(
            clean_salary_requests(tables.salary_requests)
            if tables.salary_requests is not None
            else None
        ),
        training=clean_training(tables.training) if tables.training is not None else None,
    )
    table_frames: Mapping[str, pd.DataFrame | None] = {
        "employees": cleaned.employees,
        "attendance": cleaned.attendance,
        "performance": cleaned.performance,
        "surveys": cleaned.surveys,
        "attributes": cleaned.attributes,
        "leaves": cleaned.leaves,
        "salary_requests": cleaned.salary_requests,
        "training": cleaned.training,
    }
    cleaned.employees.attrs["hr_ai_quality_metadata"] = {
        "duplicates_removed": {
            table_name: int(frame.attrs.get("duplicates_removed", 0))
            for table_name, frame in table_frames.items()
            if frame is not None
        },
        "outlier_summary": {
            table_name: frame.attrs.get("outlier_summary", {})
            for table_name, frame in table_frames.items()
            if frame is not None
        },
        "dropped_columns": list(dropped_columns or ()),
    }
    return cleaned


def clean_employees(frame: pd.DataFrame) -> pd.DataFrame:
    """Clean employee rows and reject conflicting records for one employee.

    Args:
        frame: Raw unified employee table.

    Raises:
        ValueError: If one employee ID has more than one distinct row.
    """
    cleaned = _clean_frame(
        frame,
        table_name="employees",
        sort_by=("employee_id",),
        integer_columns=("employee_id", "job_level"),
        datetime_columns=("hire_date", "last_promotion_date", "termination_date"),
        boolean_columns=("left",),
        category_columns={"department": _DEPARTMENT_VALUES},
        required_columns=(
            "employee_id",
            "department",
            "job_level",
            "hire_date",
            "last_promotion_date",
            "termination_date",
            "termination_type",
            "left",
        ),
    )
    conflicts = cleaned.loc[
        cleaned["employee_id"].duplicated(keep=False), "employee_id"
    ].drop_duplicates()
    if not conflicts.empty:
        sample = conflicts.sort_values().head(10).tolist()
        raise ValueError(
            "employees contains duplicate employee_id values with conflicting rows; "
            f"sample={sample}."
        )
    return cleaned


def clean_attendance(frame: pd.DataFrame) -> pd.DataFrame:
    """Clean attendance timestamps, minute counts, and status flags.

    Args:
        frame: Raw unified attendance table.
    """
    cleaned = _clean_frame(
        frame,
        table_name="attendance",
        sort_by=("employee_id", "work_date"),
        integer_columns=("employee_id",),
        float_columns=("late_minutes", "early_leave_minutes", "overtime_minutes"),
        datetime_columns=("work_date", "check_in", "check_out"),
        boolean_columns=("is_absent", "missing_punch"),
        required_columns=(
            "employee_id",
            "work_date",
            "check_in",
            "check_out",
            "late_minutes",
            "early_leave_minutes",
            "overtime_minutes",
            "is_absent",
            "missing_punch",
        ),
    )
    cleaned.attrs["work_hours_over_16"] = _work_hours_over_limit(cleaned)
    return cleaned


def clean_performance(frame: pd.DataFrame) -> pd.DataFrame:
    """Clean review ratings and job involvement values.

    Args:
        frame: Raw unified performance table.
    """
    return _clean_frame(
        frame,
        table_name="performance",
        sort_by=("employee_id", "review_date"),
        integer_columns=("employee_id", "rating", "job_involvement"),
        datetime_columns=("review_date",),
        required_columns=("employee_id", "review_date", "rating", "job_involvement"),
    )


def clean_surveys(frame: pd.DataFrame) -> pd.DataFrame:
    """Clean satisfaction surveys while preserving nullable integer values.

    Args:
        frame: Raw unified survey table.
    """
    return _clean_frame(
        frame,
        table_name="surveys",
        sort_by=("employee_id", "cycle_date"),
        nullable_integer_columns=(
            "employee_id",
            "environment_satisfaction",
            "job_satisfaction",
            "work_life_balance",
        ),
        datetime_columns=("cycle_date",),
        category_columns={"department": _DEPARTMENT_VALUES},
        required_columns=(
            "employee_id",
            "department",
            "cycle_date",
            "environment_satisfaction",
            "job_satisfaction",
            "work_life_balance",
        ),
    )


def clean_attributes(frame: pd.DataFrame) -> pd.DataFrame:
    """Clean employee attribute strings and retain configured feature columns.

    Args:
        frame: Raw unified employee attributes table.
    """
    return _clean_frame(
        frame,
        table_name="attributes",
        sort_by=("employee_id",),
        integer_columns=("employee_id",),
        category_columns={
            "business_travel": _BUSINESS_TRAVEL_VALUES,
            "over_time": {"yes": "Yes", "no": "No"},
        },
        required_columns=("employee_id",),
    )


def clean_leaves(frame: pd.DataFrame) -> pd.DataFrame:
    """Clean leave dates, duration, status, and employee IDs.

    Args:
        frame: Raw unified leave table.
    """
    return _clean_frame(
        frame,
        table_name="leaves",
        sort_by=("employee_id", "start_date", "end_date"),
        integer_columns=("employee_id",),
        float_columns=("days",),
        datetime_columns=("start_date", "end_date"),
        required_columns=("employee_id", "leave_type", "start_date", "end_date", "days", "status"),
    )


def clean_salary_requests(frame: pd.DataFrame) -> pd.DataFrame:
    """Clean salary request dates, statuses, and employee IDs.

    Args:
        frame: Raw unified salary request table.
    """
    return _clean_frame(
        frame,
        table_name="salary_requests",
        sort_by=("employee_id", "request_date"),
        integer_columns=("employee_id",),
        datetime_columns=("request_date",),
        required_columns=("employee_id", "request_date", "status"),
    )


def clean_training(frame: pd.DataFrame) -> pd.DataFrame:
    """Clean training completion dates, hours, and employee IDs.

    Args:
        frame: Raw unified training table.
    """
    return _clean_frame(
        frame,
        table_name="training",
        sort_by=("employee_id", "completed_date"),
        integer_columns=("employee_id",),
        float_columns=("hours",),
        datetime_columns=("completed_date",),
        required_columns=("employee_id", "completed_date", "hours"),
    )


def _clean_frame(
    frame: pd.DataFrame,
    *,
    table_name: str,
    sort_by: Sequence[str],
    required_columns: Sequence[str],
    integer_columns: Sequence[str] = (),
    nullable_integer_columns: Sequence[str] = (),
    float_columns: Sequence[str] = (),
    datetime_columns: Sequence[str] = (),
    boolean_columns: Sequence[str] = (),
    category_columns: Mapping[str, Mapping[str, str]] | None = None,
) -> pd.DataFrame:
    """Apply common normalization, typing, deduplication, and outlier reporting.

    Args:
        frame: Input dataframe to clean.
        table_name: Logical table name used in logs and error messages.
        sort_by: Columns that define deterministic row order.
        required_columns: Columns that must exist in the input.
        integer_columns: Required integer columns.
        nullable_integer_columns: Integer columns that may contain nulls.
        float_columns: Numeric columns standardized to float64.
        datetime_columns: Date and timestamp columns.
        boolean_columns: Boolean columns accepting common textual encodings.
        category_columns: Per-column normalized spelling maps.
    """
    missing_columns = sorted(set(required_columns) - set(frame.columns))
    if missing_columns:
        raise ValueError(f"{table_name} is missing required columns: {missing_columns}.")

    original_attrs = dict(frame.attrs)
    cleaned = frame.copy()
    for column in cleaned.select_dtypes(include=["object", "string"]).columns:
        original_dtype = cleaned[column].dtype
        cleaned[column] = cleaned[column].map(
            lambda value: value.strip() if isinstance(value, str) else value
        )
        if isinstance(original_dtype, pd.StringDtype) and cleaned[column].dtype != original_dtype:
            cleaned[column] = cleaned[column].astype(original_dtype)
    for column, spellings in (category_columns or {}).items():
        if column in cleaned:
            cleaned[column] = cleaned[column].map(
                lambda value, category_spellings=spellings: _normalize_category(
                    value,
                    category_spellings,
                )
            )

    for column in integer_columns:
        if column in cleaned:
            cleaned[column] = _cast_integer(cleaned[column], nullable=False, column=column)
    for column in nullable_integer_columns:
        if column in cleaned:
            cleaned[column] = _cast_integer(cleaned[column], nullable=True, column=column)
    for column in float_columns:
        if column in cleaned:
            cleaned[column] = pd.to_numeric(cleaned[column], errors="raise").astype("float64")
    for column in datetime_columns:
        if column in cleaned:
            cleaned[column] = pd.to_datetime(cleaned[column], errors="raise")
    for column in boolean_columns:
        if column in cleaned:
            cleaned[column] = _cast_boolean(cleaned[column], column)

    before_count = len(cleaned)
    cleaned = cleaned.drop_duplicates().copy()
    duplicate_count = before_count - len(cleaned)
    if duplicate_count:
        LOGGER.info("Removed %d exact duplicate row(s) from %s.", duplicate_count, table_name)

    available_sort_columns = [column for column in sort_by if column in cleaned.columns]
    if available_sort_columns:
        cleaned = cleaned.sort_values(
            available_sort_columns,
            kind="stable",
            na_position="last",
        )
    cleaned = cleaned.reset_index(drop=True)
    cleaned.attrs.update(original_attrs)
    cleaned.attrs["duplicates_removed"] = duplicate_count
    cleaned.attrs["outlier_summary"] = _iqr_outlier_summary(
        cleaned,
        excluded_columns={"employee_id"},
    )
    return cleaned


def _cast_integer(series: pd.Series, *, nullable: bool, column: str) -> pd.Series:
    """Convert a numeric series to int64 or pandas nullable Int64.

    Args:
        series: Values to convert.
        nullable: Whether missing values are allowed.
        column: Column name included in conversion errors.
    """
    try:
        numeric = pd.to_numeric(series, errors="raise")
        if nullable:
            return numeric.astype("Int64")
        return numeric.astype("int64")
    except (TypeError, ValueError, OverflowError) as error:
        raise ValueError(f"Column {column!r} must contain integer values.") from error


def _cast_boolean(series: pd.Series, column: str) -> pd.Series:
    """Convert common boolean strings and 0/1 values to pandas booleans.

    Args:
        series: Values to convert.
        column: Column name included in conversion errors.
    """
    values: list[Any] = []
    for value in series:
        if pd.isna(value):
            values.append(pd.NA)
        elif isinstance(value, bool):
            values.append(value)
        elif isinstance(value, Integral) and value in (0, 1):
            values.append(bool(value))
        elif isinstance(value, str) and value.strip().casefold() in {
            "true",
            "yes",
            "1",
        }:
            values.append(True)
        elif isinstance(value, str) and value.strip().casefold() in {
            "false",
            "no",
            "0",
        }:
            values.append(False)
        else:
            raise ValueError(f"Column {column!r} contains an invalid boolean value {value!r}.")
    result = pd.Series(values, index=series.index, name=series.name, dtype="boolean")
    if result.isna().any():
        return result
    return result.astype("bool")


def _normalize_category(value: Any, spellings: Mapping[str, str]) -> Any:
    """Normalize known category spelling variations while retaining unknowns.

    Args:
        value: Original category value.
        spellings: Canonical values keyed by normalized spelling.
    """
    if not isinstance(value, str):
        return value
    normalized = " ".join(value.strip().casefold().replace("_", " ").split())
    lookup = {
        " ".join(key.strip().casefold().replace("_", " ").split()): canonical
        for key, canonical in spellings.items()
    }
    return lookup.get(normalized, value.strip())


def _iqr_outlier_summary(
    frame: pd.DataFrame,
    *,
    excluded_columns: set[str],
) -> dict[str, dict[str, float | int]]:
    """Report IQR fences and outlier counts for numeric columns.

    Args:
        frame: Cleaned dataframe to summarize.
        excluded_columns: Numeric columns not treated as measurements.
    """
    summary: dict[str, dict[str, float | int]] = {}
    for column in frame.select_dtypes(include="number").columns:
        if column in excluded_columns:
            continue
        values = frame[column].dropna()
        if values.empty:
            continue
        first_quartile = float(values.quantile(0.25))
        third_quartile = float(values.quantile(0.75))
        interquartile_range = third_quartile - first_quartile
        lower_fence = first_quartile - _IQR_MULTIPLIER * interquartile_range
        upper_fence = third_quartile + _IQR_MULTIPLIER * interquartile_range
        outlier_count = int(((values < lower_fence) | (values > upper_fence)).sum())
        summary[column] = {
            "count": outlier_count,
            "lower_fence": lower_fence,
            "upper_fence": upper_fence,
        }
    return summary


def _work_hours_over_limit(frame: pd.DataFrame) -> dict[str, Any]:
    """Report attendance rows exceeding the configured task workday threshold.

    Args:
        frame: Cleaned attendance dataframe.
    """
    if frame.empty or not {"check_in", "check_out"}.issubset(frame.columns):
        return {"available": False, "threshold_hours": _WORK_HOURS_LIMIT, "count": 0}
    valid = frame["check_in"].notna() & frame["check_out"].notna()
    work_hours = (frame.loc[valid, "check_out"] - frame.loc[valid, "check_in"]).dt.total_seconds() / 3600
    flagged = work_hours > _WORK_HOURS_LIMIT
    employee_ids = frame.loc[valid, "employee_id"].loc[flagged].head(20).tolist()
    return {
        "available": True,
        "threshold_hours": _WORK_HOURS_LIMIT,
        "count": int(flagged.sum()),
        "employee_ids_sample": employee_ids,
    }