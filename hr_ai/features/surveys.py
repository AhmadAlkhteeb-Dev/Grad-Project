"""Survey-derived features that retain missingness when all responses are absent."""

from __future__ import annotations

import pandas as pd

from hr_ai.data.sources.base import Tables
from hr_ai.features.registry import register_feature


@register_feature("satisfaction_mean")
def satisfaction_mean(tables: Tables, as_of: pd.Timestamp) -> pd.Series:
    """Return the mean of available satisfaction responses per employee."""
    del as_of
    values = tables.surveys.set_index("employee_id")[[
        "environment_satisfaction", "job_satisfaction", "work_life_balance"
    ]].astype("float64")
    return values.mean(axis=1, skipna=True)


@register_feature("satisfaction_min")
def satisfaction_min(tables: Tables, as_of: pd.Timestamp) -> pd.Series:
    """Return the lowest available satisfaction response per employee."""
    del as_of
    values = tables.surveys.set_index("employee_id")[[
        "environment_satisfaction", "job_satisfaction", "work_life_balance"
    ]].astype("float64")
    return values.min(axis=1, skipna=True)
