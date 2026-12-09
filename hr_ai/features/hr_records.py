"""HR record features derived from employee dates."""

from __future__ import annotations

import pandas as pd

from hr_ai.data.sources.base import Tables
from hr_ai.features.registry import register_feature


@register_feature("tenure_months")
def tenure_months(tables: Tables, as_of: pd.Timestamp) -> pd.Series:
    """Return employee tenure in whole calendar months at ``as_of``."""
    dates = pd.to_datetime(tables.employees["hire_date"], errors="coerce")
    return _months_between(dates, pd.Timestamp(as_of)).set_axis(tables.employees["employee_id"].to_numpy())


@register_feature("months_since_promotion")
def months_since_promotion(tables: Tables, as_of: pd.Timestamp) -> pd.Series:
    """Return whole calendar months since the last recorded promotion."""
    dates = pd.to_datetime(tables.employees["last_promotion_date"], errors="coerce")
    result = _months_between(dates, pd.Timestamp(as_of))
    return result.set_axis(tables.employees["employee_id"].to_numpy())


@register_feature("promotion_stagnation")
def promotion_stagnation(tables: Tables, as_of: pd.Timestamp) -> pd.Series:
    """Return promotion wait as a share of employee tenure."""
    tenure = tenure_months(tables, as_of)
    since = months_since_promotion(tables, as_of)
    return since.div(tenure.clip(lower=1)).set_axis(tenure.index)


def _months_between(start: pd.Series, end: pd.Timestamp) -> pd.Series:
    """Calculate month-boundary differences, matching SQL Server DATEDIFF(MONTH)."""
    months = (end.year - start.dt.year) * 12 + end.month - start.dt.month
    return months.astype("float64")
