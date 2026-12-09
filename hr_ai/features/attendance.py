"""Attendance-derived features computed at a fixed as-of date."""

from __future__ import annotations

import numpy as np
import pandas as pd

from hr_ai.data.sources.base import Tables
from hr_ai.features.registry import FeatureFunction, register_feature

_SHORT_WINDOW_DAYS = 90
_YEAR_WINDOW_DAYS = 365


def _all_attendance_features(tables: Tables, as_of: pd.Timestamp) -> dict[str, pd.Series]:
    """Calculate all attendance feature series once per source frame and date."""
    snapshot = pd.Timestamp(as_of).normalize()
    frame = tables.attendance.copy()
    if frame.empty:
        ids = pd.Index(tables.employees["employee_id"].astype("int64"), name="employee_id")
        result = {name: pd.Series(np.nan, index=ids, dtype="float64") for name in _ATTENDANCE_NAMES}
        for name in ("late_count_90", "early_leave_count_90", "overtime_hours_90", "absence_days_365", "absence_days_90", "absence_spells_365", "bradford_factor_365", "max_absence_streak_365"):
            result[name] = pd.Series(0.0, index=ids, dtype="float64")
        return result

    frame["work_date"] = pd.to_datetime(frame["work_date"], errors="raise").dt.normalize()
    frame = frame.loc[frame["work_date"] <= snapshot].sort_values(["employee_id", "work_date"], kind="stable")
    lower_year = snapshot - pd.Timedelta(days=_YEAR_WINDOW_DAYS)
    lower_short = snapshot - pd.Timedelta(days=_SHORT_WINDOW_DAYS)
    year = frame.loc[frame["work_date"] > lower_year].copy()
    recent = year.loc[year["work_date"] > lower_short].copy()
    previous = year.loc[year["work_date"] <= lower_short].copy()
    worked_column = (
        ~frame["is_absent"].astype(bool)
        & ~frame["missing_punch"].astype(bool)
        & frame["check_in"].notna()
        & frame["check_out"].notna()
    )
    frame["worked"] = worked_column
    frame["work_hours"] = (
        (pd.to_datetime(frame["check_out"], errors="coerce") - pd.to_datetime(frame["check_in"], errors="coerce"))
        .dt.total_seconds()
        .div(3600)
        .where(worked_column)
    )
    for subset in (year, recent, previous):
        subset["worked"] = (
            ~subset["is_absent"].astype(bool)
            & ~subset["missing_punch"].astype(bool)
            & subset["check_in"].notna()
            & subset["check_out"].notna()
        )
        subset["work_hours"] = (
            (pd.to_datetime(subset["check_out"], errors="coerce") - pd.to_datetime(subset["check_in"], errors="coerce"))
            .dt.total_seconds().div(3600).where(subset["worked"])
        )

    ids = pd.Index(tables.employees["employee_id"].astype("int64"), name="employee_id")
    def grouped_mean(data: pd.DataFrame, column: str) -> pd.Series:
        return data.groupby("employee_id", sort=False)[column].mean().reindex(ids)

    def grouped_rate(data: pd.DataFrame, numerator: pd.Series, denominator: pd.Series) -> pd.Series:
        return numerator.groupby(data["employee_id"], sort=False).sum().div(
            denominator.groupby(data["employee_id"], sort=False).sum().replace(0, np.nan)
        ).reindex(ids)

    absent_year = year["is_absent"].astype(bool).groupby(year["employee_id"], sort=False).sum().reindex(ids).astype("float64")
    absent_recent = recent["is_absent"].astype(bool).groupby(recent["employee_id"], sort=False).sum().reindex(ids).astype("float64")
    absent_previous = previous["is_absent"].astype(bool).groupby(previous["employee_id"], sort=False).sum().reindex(ids).astype("float64")
    late_year = year["late_minutes"].fillna(0).gt(0) & year["worked"]
    late_recent = recent["late_minutes"].fillna(0).gt(0) & recent["worked"]
    late_previous = previous["late_minutes"].fillna(0).gt(0) & previous["worked"]
    early_year = year["early_leave_minutes"].fillna(0).gt(0) & year["worked"]
    early_recent = recent["early_leave_minutes"].fillna(0).gt(0) & recent["worked"]
    overtime_year = year["overtime_minutes"].fillna(0).gt(0) & year["worked"]

    late_rate_recent = grouped_rate(recent, late_recent, recent["worked"])
    late_rate_previous = grouped_rate(previous, late_previous, previous["worked"])
    absence_rate_recent = absent_recent.div(recent.groupby("employee_id", sort=False).size().reindex(ids).replace(0, np.nan))
    absence_rate_previous = absent_previous.div(previous.groupby("employee_id", sort=False).size().reindex(ids).replace(0, np.nan))
    result: dict[str, pd.Series] = {
        "avg_work_hours_365": grouped_mean(year.loc[year["worked"]], "work_hours"),
        "avg_work_hours_90": grouped_mean(recent.loc[recent["worked"]], "work_hours"),
        "work_hours_trend": grouped_mean(recent.loc[recent["worked"]], "work_hours") - grouped_mean(previous.loc[previous["worked"]], "work_hours"),
        "std_work_hours_365": year.loc[year["worked"]].groupby("employee_id", sort=False)["work_hours"].std().reindex(ids),
        "late_rate_365": grouped_rate(year, late_year, year["worked"]),
        "late_count_90": late_recent.groupby(recent["employee_id"], sort=False).sum().reindex(ids).astype("float64"),
        # Match dbo.vw_AI_EmployeeFeatures: average the late-minute value over
        # all completed worked days, where an on-time day contributes zero.
        "avg_late_minutes_90": recent.loc[recent["worked"]].groupby("employee_id", sort=False)["late_minutes"].mean().reindex(ids).fillna(0.0),
        "late_trend": late_rate_recent - late_rate_previous,
        "early_leave_rate_365": grouped_rate(year, early_year, year["worked"]),
        "early_leave_count_90": early_recent.groupby(recent["employee_id"], sort=False).sum().reindex(ids).astype("float64"),
        "overtime_hours_90": recent.loc[recent["worked"]].groupby("employee_id", sort=False)["overtime_minutes"].sum().reindex(ids).div(60).fillna(0.0),
        "overtime_rate_365": grouped_rate(year, overtime_year, year["worked"]),
        "absence_days_365": absent_year,
        "absence_days_90": absent_recent,
        "absence_trend": absence_rate_recent - absence_rate_previous,
    }

    spells = pd.Series(0.0, index=ids)
    max_streak = pd.Series(0.0, index=ids)
    for employee_id, group in year.groupby("employee_id", sort=False):
        values = group["is_absent"].astype(bool).to_numpy()
        run = 0
        count = 0
        longest = 0
        for absent in values:
            if absent:
                run += 1
                longest = max(longest, run)
                if run == 1:
                    count += 1
            else:
                run = 0
        spells.loc[employee_id] = float(count)
        max_streak.loc[employee_id] = float(longest)
    result["absence_spells_365"] = spells
    result["bradford_factor_365"] = spells.pow(2) * absent_year
    result["max_absence_streak_365"] = max_streak
    return result


_ATTENDANCE_NAMES = (
    "avg_work_hours_365", "avg_work_hours_90", "work_hours_trend", "std_work_hours_365",
    "late_rate_365", "late_count_90", "avg_late_minutes_90", "late_trend",
    "early_leave_rate_365", "early_leave_count_90", "overtime_hours_90", "overtime_rate_365",
    "absence_days_365", "absence_days_90", "absence_trend", "absence_spells_365",
    "bradford_factor_365", "max_absence_streak_365",
)


def _registered(name: str) -> FeatureFunction:
    """Create a registered wrapper for an attendance metric."""
    @register_feature(name)
    def feature(tables: Tables, as_of: pd.Timestamp) -> pd.Series:
        """Return one attendance feature indexed by employee ID."""
        return _all_attendance_features(tables, as_of)[name]
    return feature


for _name in _ATTENDANCE_NAMES:
    _registered(_name)
