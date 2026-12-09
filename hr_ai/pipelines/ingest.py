"""Command-line pipeline that loads, cleans, validates, and stores HR tables."""

from __future__ import annotations

import argparse
import os
import sys
import tempfile
from collections.abc import Sequence
from pathlib import Path

import pandas as pd

from hr_ai.config import AppConfig, CsvSourceConfig, load_config
from hr_ai.data.cleaning import clean_tables
from hr_ai.data.sources.base import Tables
from hr_ai.data.sources.factory import get_source
from hr_ai.data.validation import DataValidationError, QualityReport, validate_tables
from hr_ai.utils.io import atomic_write_json, read_json, resolve_path, sha256_file
from hr_ai.utils.logging import configure_logging, get_logger

LOGGER = get_logger(__name__)
_REQUIRED_OUTPUT_TABLES = (
    "employees",
    "attendance",
    "performance",
    "surveys",
    "attributes",
)


def build_parser() -> argparse.ArgumentParser:
    """Create the CLI argument parser for the ingest pipeline."""
    parser = argparse.ArgumentParser(description="Load and validate HR source data.")
    parser.add_argument("--task", required=True, help="Task configuration name.")
    parser.add_argument("--source", help="Optional data source configuration override.")
    parser.add_argument("--force", action="store_true", help="Run even when inputs are unchanged.")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """Run the ingest pipeline and return a process exit code.

    Args:
        argv: Optional CLI arguments, primarily for automated invocation.

    Returns:
        Zero after a successful or safely skipped run, otherwise non-zero.
    """
    arguments = build_parser().parse_args(argv)
    configure_logging()
    config = load_config(arguments.task, source_name=arguments.source)
    report_path = config.paths["interim"] / "quality_report.json"
    input_hashes = _source_hashes(config)
    if not arguments.force and input_hashes and _outputs_match_previous_run(
        report_path,
        config.paths["interim"],
        input_hashes,
    ):
        LOGGER.info("Inputs are unchanged; skipping ingest. Use --force to run again.")
        print("Ingest skipped: source inputs are unchanged.")
        return 0

    source = get_source(config)
    try:
        raw_tables = source.load()
        dropped_columns = getattr(source, "dropped_columns", ())
    finally:
        close_source = getattr(source, "close", None)
        if close_source is not None:
            close_source()
    tables = clean_tables(raw_tables, dropped_columns=dropped_columns)
    try:
        report = validate_tables(tables)
    except DataValidationError as error:
        LOGGER.error("%s", error)
        return 1

    _write_tables(tables, config.paths["interim"])
    _write_quality_report(report, report_path, input_hashes)
    _print_summary(report)
    return 0


def _source_hashes(config: AppConfig) -> dict[str, str]:
    """Hash all configured raw CSV inputs, returning empty for live SQL sources.

    Args:
        config: Loaded application configuration.
    """
    if not isinstance(config.data_source, CsvSourceConfig):
        return {}
    configured_files = config.data_source.files
    hashes: dict[str, str] = {}
    for input_name, configured_path in configured_files.items():
        input_path = resolve_path(configured_path, config.project_root)
        if not input_path.is_file():
            raise FileNotFoundError(f"Configured HR input {input_name!r} does not exist: {input_path}")
        relative_path = input_path.relative_to(config.project_root).as_posix()
        hashes[relative_path] = sha256_file(input_path)
    return hashes


def _outputs_match_previous_run(
    report_path: Path,
    interim_path: Path,
    input_hashes: dict[str, str],
) -> bool:
    """Return whether the prior report and required outputs match these inputs.

    Args:
        report_path: Existing quality report path.
        interim_path: Directory containing the generated parquet files.
        input_hashes: Current raw input hashes.
    """
    if not report_path.is_file():
        return False
    try:
        previous = read_json(report_path)
    except (OSError, ValueError):
        LOGGER.warning("Existing quality report is unreadable; ingest will run again.")
        return False
    if not isinstance(previous, dict) or previous.get("input_hashes") != input_hashes:
        return False
    return all(
        (interim_path / f"{table_name}.parquet").is_file()
        for table_name in _REQUIRED_OUTPUT_TABLES
    )


def _write_tables(tables: Tables, interim_path: Path) -> None:
    """Write each available unified table as an atomic parquet file.

    Args:
        tables: Unified tables returned by the cleaner.
        interim_path: Destination directory for parquet outputs.
    """
    interim_path.mkdir(parents=True, exist_ok=True)
    for table_name in _REQUIRED_OUTPUT_TABLES:
        frame = getattr(tables, table_name)
        _write_parquet_atomic(frame, interim_path / f"{table_name}.parquet")
    for table_name in ("leaves", "salary_requests", "training"):
        frame = getattr(tables, table_name)
        if frame is not None:
            _write_parquet_atomic(frame, interim_path / f"{table_name}.parquet")


def _write_parquet_atomic(frame: pd.DataFrame, destination: Path) -> None:
    """Write one dataframe to parquet and atomically replace the destination.

    Args:
        frame: Table dataframe to serialize.
        destination: Final parquet path.
    """
    destination.parent.mkdir(parents=True, exist_ok=True)
    temporary_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="wb",
            dir=destination.parent,
            prefix=f".{destination.stem}.",
            suffix=".parquet",
            delete=False,
        ) as temporary_file:
            temporary_path = Path(temporary_file.name)
        frame.to_parquet(temporary_path, engine="pyarrow", index=False)
        with temporary_path.open("rb+") as parquet_file:
            os.fsync(parquet_file.fileno())
        os.replace(temporary_path, destination)
    except Exception:
        if temporary_path is not None:
            temporary_path.unlink(missing_ok=True)
        raise


def _write_quality_report(
    report: QualityReport,
    destination: Path,
    input_hashes: dict[str, str],
) -> None:
    """Write the quality report and raw-input hashes as JSON atomically.

    Args:
        report: Validated quality metrics.
        destination: Final JSON report path.
        input_hashes: SHA-256 digests for file-based source inputs.
    """
    payload = report.model_dump(mode="json")
    payload["input_hashes"] = input_hashes
    atomic_write_json(destination, payload)


def _print_summary(report: QualityReport) -> None:
    """Print the concise final CLI summary table.

    Args:
        report: Quality report from the successful validation step.
    """
    table_names = [name for name, count in report.rows_per_table.items() if count is not None]
    name_width = max(len("Table"), *(len(name) for name in table_names))
    row_width = max(
        len("Rows"),
        *(len(str(report.rows_per_table[name])) for name in table_names),
    )
    heading = f"| {'Table':<{name_width}} | {'Rows':>{row_width}} |"
    divider = f"|{'-' * (name_width + 2)}|{'-' * (row_width + 2)}|"
    print(heading)
    print(divider)
    for table_name in table_names:
        print(
            f"| {table_name:<{name_width}} | "
            f"{report.rows_per_table[table_name]:>{row_width}} |"
        )
    print("\nQuality report: data/interim/quality_report.json")


if __name__ == "__main__":
    sys.exit(main())
