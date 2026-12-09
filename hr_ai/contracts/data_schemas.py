"""Pandera schemas for the unified HR data tables."""

from __future__ import annotations

from collections.abc import Mapping

import pandas as pd
import pandera.pandas as pa

from hr_ai.data.sources.base import Tables

DEPARTMENTS = ("Human Resources", "Research & Development", "Sales")
BUSINESS_TRAVEL_VALUES = ("Non-Travel", "Travel_Frequently", "Travel_Rarely")


EMPLOYEES_SCHEMA = pa.DataFrameSchema(
    {
        "employee_id": pa.Column("int64", nullable=False, unique=True),
        "department": pa.Column(
            str,
            nullable=False,
            checks=pa.Check.isin(DEPARTMENTS, error="department contains an unsupported value"),
        ),
        "job_level": pa.Column("int64", nullable=False, checks=pa.Check.in_range(1, 5)),
        "hire_date": pa.Column(pa.DateTime, nullable=False),
        "last_promotion_date": pa.Column(pa.DateTime, nullable=True),
        "termination_date": pa.Column(pa.DateTime, nullable=True),
        "termination_type": pa.Column(str, nullable=True),
        "left": pa.Column(bool, nullable=False),
    },
    strict=True,
    name="employees",
)


ATTENDANCE_SCHEMA = pa.DataFrameSchema(
    {
        "employee_id": pa.Column("int64", nullable=False),
        "work_date": pa.Column(pa.DateTime, nullable=False),
        "check_in": pa.Column(pa.DateTime, nullable=True),
        "check_out": pa.Column(pa.DateTime, nullable=True),
        "late_minutes": pa.Column("float64", nullable=True, checks=pa.Check.ge(0)),
        "early_leave_minutes": pa.Column("float64", nullable=True, checks=pa.Check.ge(0)),
        "overtime_minutes": pa.Column("float64", nullable=True, checks=pa.Check.ge(0)),
        "is_absent": pa.Column(bool, nullable=False),
        "missing_punch": pa.Column(bool, nullable=False),
    },
    checks=pa.Check(
        lambda frame: (
            frame.loc[
                frame["check_in"].notna() & frame["check_out"].notna(), "check_out"
            ]
            > frame.loc[
                frame["check_in"].notna() & frame["check_out"].notna(), "check_in"
            ]
        ).all(),
        error="check_out must be later than check_in when both are present",
    ),
    strict=True,
    name="attendance",
)


PERFORMANCE_SCHEMA = pa.DataFrameSchema(
    {
        "employee_id": pa.Column("int64", nullable=False),
        "review_date": pa.Column(pa.DateTime, nullable=False),
        "rating": pa.Column("int64", nullable=False, checks=pa.Check.in_range(1, 5)),
        "job_involvement": pa.Column(
            "int64", nullable=False, checks=pa.Check.in_range(1, 4)
        ),
    },
    strict=True,
    name="performance",
)


SURVEYS_SCHEMA = pa.DataFrameSchema(
    {
        "employee_id": pa.Column(pa.Int64, nullable=True),
        "department": pa.Column(
            str,
            nullable=False,
            checks=pa.Check.isin(DEPARTMENTS, error="department contains an unsupported value"),
        ),
        "cycle_date": pa.Column(pa.DateTime, nullable=False),
        "environment_satisfaction": pa.Column(
            pa.Int64, nullable=True, checks=pa.Check.in_range(1, 4)
        ),
        "job_satisfaction": pa.Column(pa.Int64, nullable=True, checks=pa.Check.in_range(1, 4)),
        "work_life_balance": pa.Column(pa.Int64, nullable=True, checks=pa.Check.in_range(1, 4)),
    },
    strict=True,
    name="surveys",
)


ATTRIBUTES_SCHEMA = pa.DataFrameSchema(
    {
        "employee_id": pa.Column("int64", nullable=False),
        "business_travel": pa.Column(
            str,
            nullable=True,
            required=False,
            checks=pa.Check.isin(
                BUSINESS_TRAVEL_VALUES,
                error="business_travel contains an unsupported value",
            ),
        ),
        r"^(?!employee_id$)(?!business_travel$).+$": pa.Column(
            nullable=True,
            required=False,
            regex=True,
        ),
    },
    strict=True,
    name="attributes",
)


LEAVES_SCHEMA = pa.DataFrameSchema(
    {
        "employee_id": pa.Column("int64", nullable=False),
        "leave_type": pa.Column(str, nullable=False),
        "start_date": pa.Column(pa.DateTime, nullable=False),
        "end_date": pa.Column(pa.DateTime, nullable=False),
        "days": pa.Column("float64", nullable=False, checks=pa.Check.ge(0)),
        "status": pa.Column(str, nullable=False),
    },
    strict=True,
    name="leaves",
)


SALARY_REQUESTS_SCHEMA = pa.DataFrameSchema(
    {
        "employee_id": pa.Column("int64", nullable=False),
        "request_date": pa.Column(pa.DateTime, nullable=False),
        "status": pa.Column(str, nullable=False),
    },
    strict=True,
    name="salary_requests",
)


TRAINING_SCHEMA = pa.DataFrameSchema(
    {
        "employee_id": pa.Column("int64", nullable=False),
        "completed_date": pa.Column(pa.DateTime, nullable=False),
        "hours": pa.Column("float64", nullable=False, checks=pa.Check.ge(0)),
    },
    strict=True,
    name="training",
)


TABLE_SCHEMAS: Mapping[str, pa.DataFrameSchema] = {
    "employees": EMPLOYEES_SCHEMA,
    "attendance": ATTENDANCE_SCHEMA,
    "performance": PERFORMANCE_SCHEMA,
    "surveys": SURVEYS_SCHEMA,
    "attributes": ATTRIBUTES_SCHEMA,
    "leaves": LEAVES_SCHEMA,
    "salary_requests": SALARY_REQUESTS_SCHEMA,
    "training": TRAINING_SCHEMA,
}


def check_referential_integrity(tables: Tables) -> list[str]:
    """Return all employee ID reference errors across the unified tables.

    Args:
        tables: Unified data tables to inspect.

    Returns:
        A list of readable errors. An empty list means all available references
        point to an employee in ``tables.employees``.
    """
    employee_ids = set(tables.employees["employee_id"].dropna().tolist())
    errors: list[str] = []
    table_frames: Mapping[str, pd.DataFrame | None] = {
        "attendance": tables.attendance,
        "performance": tables.performance,
        "surveys": tables.surveys,
        "attributes": tables.attributes,
        "leaves": tables.leaves,
        "salary_requests": tables.salary_requests,
        "training": tables.training,
    }

    for table_name, frame in table_frames.items():
        if frame is None:
            continue
        if "employee_id" not in frame.columns:
            errors.append(f"{table_name} is missing employee_id required for reference checks.")
            continue
        referenced_ids = set(frame["employee_id"].dropna().tolist())
        unknown_ids = referenced_ids - employee_ids
        if unknown_ids:
            sample = sorted(unknown_ids, key=str)[:10]
            errors.append(
                f"{table_name} contains {len(unknown_ids)} employee_id value(s) absent from "
                f"employees; sample={sample}."
            )
    return errors