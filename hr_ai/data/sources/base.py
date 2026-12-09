"""Shared table container and interface for HR data sources."""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass

import pandas as pd


@dataclass
class Tables:
    """Unified HR tables returned by every configured data source."""

    employees: pd.DataFrame
    attendance: pd.DataFrame
    performance: pd.DataFrame
    surveys: pd.DataFrame
    attributes: pd.DataFrame
    leaves: pd.DataFrame | None = None
    salary_requests: pd.DataFrame | None = None
    training: pd.DataFrame | None = None


class DataSource(ABC):
    """Abstract interface implemented by each HR data source."""

    @property
    @abstractmethod
    def name(self) -> str:
        """Return the configured source name."""
        raise NotImplementedError("Concrete data sources must define a source name.")

    @abstractmethod
    def load(self) -> Tables:
        """Load source data and return it in the unified table format."""
        raise NotImplementedError("Concrete data sources must load unified tables.")