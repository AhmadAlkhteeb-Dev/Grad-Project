"""Validated application configuration loading for HR AI."""

from __future__ import annotations

from datetime import date, datetime
from pathlib import Path
from typing import Annotated, Literal, TypeAlias, TypeVar

import yaml
from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, ValidationError, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from hr_ai.utils.io import resolve_path


class _StrictModel(BaseModel):
    """Base model that rejects unexpected configuration keys."""

    model_config = ConfigDict(extra="forbid")


class Settings(BaseSettings):
    """Settings read from environment variables and the project .env file."""

    model_config = SettingsConfigDict(
        env_file=None,
        env_file_encoding="utf-8",
        extra="ignore",
        populate_by_name=True,
    )

    sql_conn: str | None = Field(default=None, validation_alias="SQL_CONN")
    api_key: str | None = Field(default=None, validation_alias="API_KEY")
    api_port: int = Field(default=8000, gt=0, le=65535, validation_alias="API_PORT")
    model_dir: Path | None = Field(default=None, validation_alias="MODEL_DIR")


class PathsConfig(_StrictModel):
    """Configured relative paths used by the data and model pipelines."""

    raw: Path
    interim: Path
    processed: Path
    artifacts: Path
    reports: Path


class BaseYamlConfig(_StrictModel):
    """Validated contents of ``configs/base.yaml``."""

    seed: int = Field(ge=0)
    paths: PathsConfig


class LabelConfig(_StrictModel):
    """Label definition for a configured task."""

    type: Literal["column", "termination_window"]
    column: str | None = None
    positive: str | bool | int | None = None
    horizon_days: int | None = Field(default=None, gt=0)
    termination_types: list[str] | None = None


class SplitConfig(_StrictModel):
    """Train, calibration, and test split fractions and method."""

    test_size: float = Field(gt=0, lt=1)
    calibration_size: float = Field(gt=0, lt=1)
    method: str = "stratified_group"


class CalibrationConfig(_StrictModel):
    """Probability calibration method."""

    method: Literal["sigmoid", "isotonic"] = "sigmoid"


class TaskConfig(_StrictModel):
    """Validated contents of a task YAML file."""

    name: str
    entity: str
    data_source: str
    as_of_date: date
    label: LabelConfig
    group_by: str | None = None
    features: list[str] = Field(min_length=1)
    models: list[str] = Field(min_length=1)
    optional_models: list[str] = Field(default_factory=list)
    primary_metric: str
    secondary_metrics: list[str] = Field(default_factory=list)
    cv_folds: int = Field(gt=1)
    n_trials: int | dict[str, int]
    split: SplitConfig
    calibration: CalibrationConfig = Field(default_factory=CalibrationConfig)
    simplicity_margin: float = Field(default=0.01, ge=0)
    gates: dict[str, float] = Field(default_factory=dict)

class AttendanceShiftConfig(_StrictModel):
    """Configured attendance shift boundaries or median-based inference."""

    start: str = "auto"
    end: str = "auto"
    grace_minutes: int = Field(default=0, ge=0, le=240)

    @field_validator("start", "end")
    @classmethod
    def validate_shift_time(cls, value: str) -> str:
        """Accept ``auto`` or a strict 24-hour HH:MM value."""
        if value.casefold() == "auto":
            return "auto"
        if len(value) != 5 or value[2] != ":" or not value[:2].isdigit() or not value[3:].isdigit():
            raise ValueError("Shift times must be 'auto' or use HH:MM format.")
        try:
            datetime.strptime(value, "%H:%M")
        except ValueError as error:
            raise ValueError("Shift times must be 'auto' or use HH:MM format.") from error
        return value


class CsvSourceConfig(_StrictModel):
    """Configuration for the five-file HR Analytics Case Study source."""

    type: Literal["csv"]
    snapshot_date: date
    employee_id_column: str
    label_column: str
    drop_columns: list[str]
    rename: dict[str, str]
    files: dict[str, Path] = Field(default_factory=dict)
    shift: AttendanceShiftConfig = Field(default_factory=AttendanceShiftConfig)


class SqlTableConfig(_StrictModel):
    """Table name and physical-to-unified column mapping."""

    name: str
    columns: dict[str, str] = Field(min_length=1)


class SqlServerSourceConfig(_StrictModel):
    """SQL Server source configuration with explicit read-only behavior."""

    type: Literal["sql_server"]
    connection_env: str
    read_only: Literal[True]
    tables: dict[str, SqlTableConfig] = Field(min_length=1)


SourceConfig: TypeAlias = Annotated[
    CsvSourceConfig | SqlServerSourceConfig,
    Field(discriminator="type"),
]
_SOURCE_ADAPTER = TypeAdapter(SourceConfig)
TModel = TypeVar("TModel", bound=BaseModel)


class AppConfig(BaseModel):
    """Fully loaded task configuration with absolute project paths."""

    model_config = ConfigDict(arbitrary_types_allowed=True)

    project_root: Path
    task_name: str
    source_name: str
    seed: int
    paths: dict[str, Path]
    settings: Settings
    task: TaskConfig
    data_source: CsvSourceConfig | SqlServerSourceConfig


def _find_project_root(start: Path | None = None) -> Path:
    """Find the nearest ancestor containing the base configuration file.

    Args:
        start: File or directory from which to search. Defaults to this module.

    Raises:
        FileNotFoundError: If no ancestor contains ``configs/base.yaml``.
    """
    anchor = (start or Path(__file__)).resolve()
    if anchor.is_file():
        anchor = anchor.parent
    for candidate in (anchor, *anchor.parents):
        if (candidate / "configs" / "base.yaml").is_file():
            return candidate
    raise FileNotFoundError(
        f"Could not find project root from {anchor}; expected configs/base.yaml."
    )


def _read_yaml_mapping(path: Path) -> dict[str, object]:
    """Read one YAML file and require a top-level mapping.

    Args:
        path: YAML file to read.

    Raises:
        FileNotFoundError: If the requested file is missing.
        ValueError: If YAML is malformed.
        TypeError: If its root is not a mapping.
    """
    if not path.is_file():
        raise FileNotFoundError(f"Configuration file does not exist: {path}")
    try:
        with path.open("r", encoding="utf-8") as yaml_file:
            value = yaml.safe_load(yaml_file)
    except yaml.YAMLError as error:
        raise ValueError(f"Invalid YAML in {path}: {error}") from error
    if not isinstance(value, dict):
        raise TypeError(f"Configuration file must contain a YAML mapping: {path}")
    return value


def _validate_model(
    model_type: type[TModel],
    value: object,
    path: Path,
) -> TModel:
    """Validate a parsed mapping and attach the source path to errors.

    Args:
        model_type: Pydantic model used for validation.
        value: Parsed YAML value.
        path: Source file path used in the error message.
    """
    try:
        return model_type.model_validate(value)
    except ValidationError as error:
        raise ValueError(f"Invalid configuration in {path}:\n{error}") from error


def load_config(
    task_name: str,
    project_root: Path | None = None,
    source_name: str | None = None,
) -> AppConfig:
    """Load, validate, and resolve base, task, source, and environment settings.

    Args:
        task_name: Task YAML basename, such as ``attrition``.
        project_root: Explicit project root; found automatically when omitted.
        source_name: Optional data source basename overriding the task setting.

    Raises:
        FileNotFoundError: If a required YAML file or project root is missing.
        ValueError: If a YAML file is invalid or fails schema validation.
    """
    root = _find_project_root(project_root)
    base_path = root / "configs" / "base.yaml"
    task_path = root / "configs" / "tasks" / f"{task_name}.yaml"

    base = _validate_model(BaseYamlConfig, _read_yaml_mapping(base_path), base_path)
    task = _validate_model(TaskConfig, _read_yaml_mapping(task_path), task_path)
    if task.name != task_name:
        raise ValueError(
            f"Task file {task_path} declares name {task.name!r}, expected {task_name!r}."
        )

    selected_source = source_name or task.data_source
    source_path = root / "configs" / "data" / f"{selected_source}.yaml"
    source_mapping = _read_yaml_mapping(source_path)
    try:
        data_source = _SOURCE_ADAPTER.validate_python(source_mapping)
    except ValidationError as error:
        raise ValueError(f"Invalid configuration in {source_path}:\n{error}") from error

    env_path = root / ".env"
    try:
        settings = Settings(_env_file=env_path if env_path.is_file() else None)
    except ValidationError as error:
        raise ValueError(f"Invalid environment settings for project {root}:\n{error}") from error

    resolved_paths = {
        name: resolve_path(configured_path, root)
        for name, configured_path in base.paths.model_dump().items()
    }
    if settings.model_dir is not None:
        resolved_paths["artifacts"] = resolve_path(settings.model_dir, root)

    return AppConfig(
        project_root=root,
        task_name=task_name,
        source_name=selected_source,
        seed=base.seed,
        paths=resolved_paths,
        settings=settings,
        task=task,
        data_source=data_source,
    )
