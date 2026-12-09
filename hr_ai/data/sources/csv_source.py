"""CSV adapter for the five-file HR Analytics Case Study."""

from __future__ import annotations

import hashlib
from pathlib import Path

import pandas as pd

from hr_ai.config import CsvSourceConfig
from hr_ai.data.sources.base import DataSource, Tables
from hr_ai.utils.io import resolve_path
from hr_ai.utils.logging import get_logger

LOGGER = get_logger(__name__)
_EMPLOYEE_TABLE_COLUMNS = (
    "employee_id",
    "department",
    "job_level",
    "hire_date",
    "last_promotion_date",
    "termination_date",
    "termination_type",
    "left",
)
_PERFORMANCE_TABLE_COLUMNS = (
    "employee_id",
    "review_date",
    "rating",
    "job_involvement",
)
_SURVEY_TABLE_COLUMNS = (
    "employee_id",
    "department",
    "cycle_date",
    "environment_satisfaction",
    "job_satisfaction",
    "work_life_balance",
)
_ATTENDANCE_DTYPES: dict[str, str] = {
    "employee_id": "int64",
    "work_date": "datetime64[ns]",
    "check_in": "datetime64[ns]",
    "check_out": "datetime64[ns]",
    "late_minutes": "float64",
    "early_leave_minutes": "float64",
    "overtime_minutes": "float64",
    "is_absent": "bool",
    "missing_punch": "bool",
}


class CsvDataSource(DataSource):
    """Load and standardize the configured CSV data into unified HR tables."""

    def __init__(
        self,
        config: CsvSourceConfig,
        project_root: Path,
        source_name: str = "kaggle_case_study",
    ) -> None:
        """Create a CSV source bound to its validated configuration.

        Args:
            config: Validated CSV source configuration.
            project_root: Root directory used to resolve the configured file.
            source_name: Name reported by this data source.
        """
        self.config = config
        self.project_root = project_root.resolve()
        self._name = source_name
        self.dropped_columns: list[str] = []

    @property
    def name(self) -> str:
        """Return the selected configuration name for this CSV source."""
        return self._name

    def load(self) -> Tables:
        """Load the configured five-file HR Analytics source into unified tables."""
        return self._load_case_study()
    def _load_case_study(self) -> Tables:
        """Load the five-file HR Analytics Case Study and derive attendance."""
        file_paths = {
            name: resolve_path(path, self.project_root)
            for name, path in self.config.files.items()
        }
        required_files = {"general", "employee_survey", "manager_survey", "in_time", "out_time"}
        missing_names = sorted(required_files - set(file_paths))
        if missing_names:
            raise ValueError(f"Case Study source configuration is missing files: {missing_names}.")
        for path in file_paths.values():
            if not path.is_file():
                raise FileNotFoundError(f"Configured HR source file does not exist: {path}")

        general = pd.read_csv(file_paths["general"])
        required = {
            self.config.employee_id_column,
            self.config.label_column,
            *self.config.drop_columns,
            "YearsAtCompany",
            "YearsSinceLastPromotion",
        }
        missing_columns = sorted(required - set(general.columns))
        if missing_columns:
            raise ValueError(f"{file_paths['general']} is missing columns: {missing_columns}.")
        self.dropped_columns = list(self.config.drop_columns)
        profile_columns = [
            column
            for column in general.columns
            if column not in {self.config.employee_id_column, self.config.label_column}
        ]
        profile_keys = general.loc[:, profile_columns].astype("string").fillna("<NA>").agg("|".join, axis=1)
        profile_groups = pd.DataFrame(
            {"profile": profile_keys, "label": general[self.config.label_column].astype("string")}
        ).groupby("profile", sort=False).agg(size=("label", "size"), labels=("label", "nunique"))
        profile_summary = {
            "profiles": len(profile_groups),
            "employees": len(general),
            "group_size_distribution": {
                str(size): int(count)
                for size, count in profile_groups["size"].value_counts().sort_index().items()
            },
            "mixed_label_profiles": int((profile_groups["labels"] > 1).sum()),
            "group_by": "profile_id",
        }

        frame = general.drop(columns=self.config.drop_columns).rename(columns=self.config.rename)
        labels = frame["left"].astype("string").str.strip()
        invalid_labels = sorted(set(labels.dropna()) - {"Yes", "No"})
        if invalid_labels:
            raise ValueError(f"Invalid attrition labels in {file_paths['general']}: {invalid_labels}.")
        frame["left"] = labels.map({"Yes": True, "No": False}).astype(bool)
        frame["employee_id"] = pd.to_numeric(frame["employee_id"], errors="raise").astype("int64")
        if frame["employee_id"].duplicated().any():
            raise ValueError("general_data.csv must contain one row per EmployeeID.")

        snapshot = pd.Timestamp(self.config.snapshot_date)
        years_at_company = pd.to_numeric(frame["years_at_company"], errors="raise")
        years_since_promotion = pd.to_numeric(frame["years_since_last_promotion"], errors="raise")
        hire_dates = pd.to_datetime(
            [snapshot - pd.DateOffset(years=int(value)) for value in years_at_company], errors="raise"
        )
        promotion_dates = pd.to_datetime(
            [snapshot - pd.DateOffset(years=int(value)) for value in years_since_promotion], errors="raise"
        )
        frame["hire_date"] = hire_dates
        frame["last_promotion_date"] = pd.Series(promotion_dates, index=frame.index).where(
            pd.Series(promotion_dates, index=frame.index) >= pd.Series(hire_dates, index=frame.index),
            pd.Series(hire_dates, index=frame.index),
        )
        employees = frame.loc[:, ["employee_id", "department", "job_level", "hire_date", "last_promotion_date"]].copy()
        employees["termination_date"] = pd.Series(pd.NaT, index=employees.index, dtype="datetime64[ns]")
        employees["termination_type"] = pd.Series(pd.NA, index=employees.index, dtype="string")
        employees["left"] = frame["left"]
        employees = employees.loc[:, list(_EMPLOYEE_TABLE_COLUMNS)]
        employees.attrs["profile_duplicate_summary"] = profile_summary

        manager = pd.read_csv(file_paths["manager_survey"]).rename(columns=self.config.rename)
        survey = pd.read_csv(file_paths["employee_survey"]).rename(columns=self.config.rename)
        employee_ids = frame["employee_id"]
        for label, data in (("manager_survey", manager), ("employee_survey", survey)):
            if "employee_id" not in data:
                raise ValueError(f"{label} is missing EmployeeID.")
            data["employee_id"] = pd.to_numeric(data["employee_id"], errors="raise").astype("int64")
            if data["employee_id"].duplicated().any() or set(data["employee_id"]) != set(employee_ids):
                raise ValueError(f"{label} EmployeeID values do not match general_data.csv one-to-one.")

        performance_columns = {"employee_id", "performance_rating", "job_involvement"}
        if not performance_columns.issubset(manager.columns):
            raise ValueError(f"manager_survey.csv is missing {sorted(performance_columns - set(manager.columns))}.")
        performance = manager.loc[:, ["employee_id", "performance_rating", "job_involvement"]].rename(
            columns={"performance_rating": "rating"}
        )
        performance["review_date"] = snapshot
        performance = performance.loc[:, list(_PERFORMANCE_TABLE_COLUMNS)]

        satisfaction_columns = ["environment_satisfaction", "job_satisfaction", "work_life_balance"]
        missing_survey = sorted(set(satisfaction_columns) - set(survey.columns))
        if missing_survey:
            raise ValueError(f"employee_survey.csv is missing {missing_survey}.")
        surveys = survey.loc[:, ["employee_id", *satisfaction_columns]].merge(
            frame.loc[:, ["employee_id", "department"]], on="employee_id", validate="one_to_one"
        )
        surveys["cycle_date"] = snapshot
        surveys = surveys.loc[:, list(_SURVEY_TABLE_COLUMNS)]

        excluded = {
            "employee_id", "left", "department", "job_level", "years_at_company",
            "years_since_last_promotion", "performance_rating", "job_involvement",
            *satisfaction_columns, "hire_date", "last_promotion_date",
        }
        attribute_columns = [column for column in frame.columns if column not in excluded]
        attributes = frame.loc[:, ["employee_id", *attribute_columns]].copy()
        attributes["profile_id"] = profile_keys.map(
            lambda value: hashlib.sha256(value.encode("utf-8")).hexdigest()[:16]
        )
        attendance = self._build_attendance(file_paths["in_time"], file_paths["out_time"], employee_ids)
        LOGGER.info("Loaded %d employees and %d attendance rows from the HR Analytics Case Study.", len(employees), len(attendance))
        return Tables(
            employees=employees.sort_values("employee_id", kind="stable").reset_index(drop=True),
            attendance=attendance,
            performance=performance.sort_values("employee_id", kind="stable").reset_index(drop=True),
            surveys=surveys.sort_values("employee_id", kind="stable").reset_index(drop=True),
            attributes=attributes.sort_values("employee_id", kind="stable").reset_index(drop=True),
            leaves=None,
            salary_requests=None,
            training=None,
        )

    def _build_attendance(self, in_path: Path, out_path: Path, employee_ids: pd.Series) -> pd.DataFrame:
        """Expand wide punch files, remove holidays, and calculate attendance minutes."""
        in_frame = pd.read_csv(in_path, index_col=0)
        out_frame = pd.read_csv(out_path, index_col=0)
        in_frame.index = pd.to_numeric(in_frame.index, errors="raise").astype("int64")
        out_frame.index = pd.to_numeric(out_frame.index, errors="raise").astype("int64")
        if not in_frame.index.equals(out_frame.index) or not in_frame.columns.equals(out_frame.columns):
            raise ValueError("in_time.csv and out_time.csv must have matching employees and dates.")
        all_dates = pd.DatetimeIndex(pd.to_datetime(in_frame.columns, errors="raise"))
        in_frame.columns = all_dates
        out_frame.columns = all_dates
        in_long = self._attendance_long(in_frame, "check_in")
        out_long = self._attendance_long(out_frame, "check_out")
        observed = set(in_long["work_date"]) | set(out_long["work_date"])
        holidays = sorted(set(all_dates) - observed)
        holiday_set = set(holidays)
        work_dates = [day for day in all_dates if day not in holiday_set]
        if not work_dates:
            raise ValueError("Attendance files contain no days with any punches.")
        start_time = self._resolve_shift_time(
            self.config.shift.start, in_long["check_in"], "start"
        )
        end_time = self._resolve_shift_time(
            self.config.shift.end, out_long["check_out"], "end"
        )
        if end_time <= start_time:
            raise ValueError(f"Shift end {end_time:%H:%M} does not follow start {start_time:%H:%M}.")

        grid = pd.MultiIndex.from_product(
            [employee_ids.astype("int64"), work_dates], names=["employee_id", "work_date"]
        ).to_frame(index=False)
        attendance = grid.merge(in_long, on=["employee_id", "work_date"], how="left", validate="one_to_one")
        attendance = attendance.merge(out_long, on=["employee_id", "work_date"], how="left", validate="one_to_one")
        has_in = attendance["check_in"].notna()
        has_out = attendance["check_out"].notna()
        attendance["is_absent"] = ~(has_in | has_out)
        attendance["missing_punch"] = has_in ^ has_out
        shift_start = attendance["work_date"] + pd.to_timedelta(
            start_time.hour * 60 + start_time.minute, unit="m"
        )
        shift_end = attendance["work_date"] + pd.to_timedelta(
            end_time.hour * 60 + end_time.minute, unit="m"
        )
        late_cutoff = shift_start + pd.to_timedelta(self.config.shift.grace_minutes, unit="m")
        complete_worked_day = (
            ~attendance["is_absent"]
            & ~attendance["missing_punch"]
            & attendance["check_in"].notna()
            & attendance["check_out"].notna()
        )
        attendance["late_minutes"] = (
            (attendance["check_in"] - late_cutoff)
            .dt.total_seconds().div(60).clip(lower=0).where(complete_worked_day).astype("float64")
        )
        attendance["early_leave_minutes"] = (
            (shift_end - attendance["check_out"])
            .dt.total_seconds().div(60).clip(lower=0).where(complete_worked_day).astype("float64")
        )
        attendance["overtime_minutes"] = (
            (attendance["check_out"] - shift_end)
            .dt.total_seconds().div(60).clip(lower=0).where(complete_worked_day).astype("float64")
        )
        attendance = attendance.loc[:, list(_ATTENDANCE_DTYPES)].sort_values(["employee_id", "work_date"], kind="stable").reset_index(drop=True)
        attendance.attrs["holidays_detected"] = [day.date().isoformat() for day in holidays]
        attendance.attrs["inferred_shift"] = {"start": start_time.strftime("%H:%M"), "end": end_time.strftime("%H:%M")}
        return attendance

    @staticmethod
    def _attendance_long(frame: pd.DataFrame, value_name: str) -> pd.DataFrame:
        """Convert a wide attendance dataframe into valid employee-day timestamps."""
        long_frame = frame.rename_axis("employee_id").reset_index().melt(
            id_vars="employee_id", var_name="work_date", value_name=value_name
        )
        long_frame["work_date"] = pd.to_datetime(long_frame["work_date"], errors="raise")
        long_frame[value_name] = pd.to_datetime(long_frame[value_name], errors="coerce")
        return long_frame.dropna(subset=[value_name]).reset_index(drop=True)

    @staticmethod
    def _resolve_shift_time(configured: str, values: pd.Series, boundary: str) -> pd.Timestamp:
        """Parse a configured HH:MM boundary or infer its rounded median."""
        if configured.casefold() != "auto":
            hour, minute = (int(part) for part in configured.split(":"))
            return pd.Timestamp("2000-01-01") + pd.Timedelta(hours=hour, minutes=minute)
        valid = pd.to_datetime(values, errors="coerce").dropna()
        if valid.empty:
            raise ValueError(f"Cannot infer shift {boundary}: no valid punches were found.")
        minute_of_day = valid.dt.hour * 60 + valid.dt.minute
        median_minute = float(minute_of_day.median())
        minute = int((median_minute + 15) // 30) * 30
        minute %= 24 * 60
        LOGGER.info(
            "Inferred shift %s from median punch time %02d:%02d, rounded to 30 minutes: %02d:%02d.",
            boundary,
            int(median_minute // 60),
            int(median_minute % 60),
            minute // 60,
            minute % 60,
        )
        return pd.Timestamp("2000-01-01") + pd.to_timedelta(minute, unit="m")

