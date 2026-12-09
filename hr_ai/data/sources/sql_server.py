"""Read-only SQLAlchemy adapter for the HR project database."""

from __future__ import annotations

import os

import pandas as pd
from sqlalchemy import MetaData, Table, create_engine, select
from sqlalchemy.engine import URL, Connection, Engine
from sqlalchemy.exc import NoSuchTableError, SQLAlchemyError

from hr_ai.config import SqlServerSourceConfig, SqlTableConfig
from hr_ai.data.sources.base import DataSource, Tables
from hr_ai.utils.logging import get_logger

LOGGER = get_logger(__name__)
_OPTIONAL_TABLES = ("leaves", "salary_requests", "training")


class SqlServerDataSource(DataSource):
    """Load configured HR tables using SQL SELECT statements only."""

    def __init__(
        self,
        config: SqlServerSourceConfig,
        connection_string: str | None = None,
        engine: Engine | None = None,
        source_name: str = "sql_server",
    ) -> None:
        """Create a SQL source using a connection string or an existing engine.

        Args:
            config: Validated SQL Server table and column mappings.
            connection_string: SQL_CONN-compatible string; read from the named
                environment variable when omitted.
            engine: Existing SQLAlchemy engine, useful for tests and SQLite.
            source_name: Name reported by this data source.

        Raises:
            ValueError: If no engine or connection string is available.
        """
        self.config = config
        self._name = source_name
        self._owns_engine = engine is None
        if engine is not None:
            self.engine = engine
            return

        resolved_connection = connection_string or os.environ.get(config.connection_env)
        if not resolved_connection:
            raise ValueError(
                f"SQL connection is missing; set {config.connection_env} or pass an engine."
            )
        self.engine = self._create_engine(resolved_connection)

    @property
    def name(self) -> str:
        """Return the selected configuration name for this SQL source."""
        return self._name

    @staticmethod
    def _create_engine(connection_string: str) -> Engine:
        """Create an engine from a URL or a raw ODBC connection string.

        Args:
            connection_string: SQLAlchemy URL or ODBC connection string.
        """
        if "://" in connection_string:
            return create_engine(connection_string)
        connection_url = URL.create(
            "mssql+pyodbc",
            query={"odbc_connect": connection_string},
        )
        return create_engine(connection_url)

    def load(self) -> Tables:
        """Read configured tables and map their columns to unified names.

        Raises:
            ValueError: If required tables or mapped columns are missing.
            RuntimeError: If the database read fails.
        """
        try:
            with self.engine.connect() as connection:
                loaded = {
                    table_key: self._read_mapped_table(connection, table_key, table_config)
                    for table_key, table_config in self.config.tables.items()
                }
        except (NoSuchTableError, KeyError, SQLAlchemyError, ValueError) as error:
            if isinstance(error, ValueError):
                raise
            raise RuntimeError(f"Could not read configured HR tables: {error}") from error

        required_tables = {"employees", "attendance", "performance", "surveys"}
        missing_tables = sorted(required_tables - set(loaded))
        if missing_tables:
            raise ValueError(f"SQL source configuration is missing required tables: {missing_tables}.")

        employees = loaded["employees"]
        if "departments" in loaded:
            employees = self._resolve_department_names(employees, loaded["departments"])

        optional_tables = {
            table_name: loaded.get(table_name) for table_name in _OPTIONAL_TABLES
        }
        LOGGER.info(
            "Loaded SQL HR tables: %s",
            {name: len(frame) for name, frame in loaded.items()},
        )
        return Tables(
            employees=employees,
            attendance=loaded["attendance"],
            performance=loaded["performance"],
            surveys=loaded["surveys"],
            attributes=pd.DataFrame({"employee_id": employees["employee_id"]}),
            leaves=optional_tables["leaves"],
            salary_requests=optional_tables["salary_requests"],
            training=optional_tables["training"],
        )

    def close(self) -> None:
        """Dispose the engine when this source created and owns it."""
        if self._owns_engine:
            self.engine.dispose()

    @staticmethod
    def _read_mapped_table(
        connection: Connection,
        table_key: str,
        table_config: SqlTableConfig,
    ) -> pd.DataFrame:
        """Select mapped columns from one reflected database table.

        Args:
            connection: Active SQLAlchemy connection.
            table_key: Logical table name used in the configuration.
            table_config: Physical table and column mapping.
        """
        name_parts = table_config.name.split(".")
        if any(not part.strip() for part in name_parts):
            raise ValueError(f"Invalid configured SQL table name {table_config.name!r}.")
        table_name = name_parts[-1]
        schema = name_parts[-2] if len(name_parts) > 1 else None
        try:
            table = Table(
                table_name,
                MetaData(),
                schema=schema,
                autoload_with=connection,
            )
        except NoSuchTableError as error:
            raise ValueError(
                f"Configured SQL table {table_config.name!r} for {table_key!r} does not exist."
            ) from error

        missing_columns = sorted(
            set(table_config.columns.values()) - set(table.columns.keys())
        )
        if missing_columns:
            raise ValueError(
                f"SQL table {table_config.name!r} is missing configured columns: "
                f"{missing_columns}."
            )
        selected_columns = [
            table.c[physical_name].label(unified_name)
            for unified_name, physical_name in table_config.columns.items()
        ]
        statement = select(*selected_columns)
        return pd.read_sql_query(statement, connection)

    @staticmethod
    def _resolve_department_names(
        employees: pd.DataFrame,
        departments: pd.DataFrame,
    ) -> pd.DataFrame:
        """Replace employee department IDs with names when a lookup is available.

        Args:
            employees: Unified employee rows.
            departments: Department lookup table mapped from SQL.
        """
        if (
            "department" not in employees.columns
            or "department_id" not in departments.columns
            or "department" not in departments.columns
        ):
            return employees
        lookup = dict(
            zip(
                departments["department_id"],
                departments["department"],
                strict=True,
            )
        )
        if not lookup:
            return employees
        result = employees.copy()
        result["department"] = result["department"].map(lambda value: lookup.get(value, value))
        return result