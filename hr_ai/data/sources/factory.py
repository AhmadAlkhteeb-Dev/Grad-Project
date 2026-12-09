"""Factory for selecting a configured HR data source."""

from __future__ import annotations

from hr_ai.config import AppConfig, CsvSourceConfig, SqlServerSourceConfig
from hr_ai.data.sources.base import DataSource
from hr_ai.data.sources.csv_source import CsvDataSource
from hr_ai.data.sources.sql_server import SqlServerDataSource


def get_source(config: AppConfig) -> DataSource:
    """Build the data source selected by the loaded application config.

    Args:
        config: Fully validated application configuration.

    Raises:
        ValueError: If the configured data source type is unsupported.
    """
    source_config = config.data_source
    if isinstance(source_config, CsvSourceConfig):
        return CsvDataSource(
            config=source_config,
            project_root=config.project_root,
            source_name=config.source_name,
        )
    if isinstance(source_config, SqlServerSourceConfig):
        connection_string = (
            config.settings.sql_conn
            if source_config.connection_env == "SQL_CONN"
            else None
        )
        return SqlServerDataSource(
            config=source_config,
            connection_string=connection_string,
            source_name=config.source_name,
        )
    configured_type = getattr(source_config, "type", type(source_config).__name__)
    raise ValueError(f"Unsupported data source type {configured_type!r}.")