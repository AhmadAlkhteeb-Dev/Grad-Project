"""Registry for deterministic feature computation functions."""

from __future__ import annotations

from collections.abc import Callable
from typing import TypeAlias

import pandas as pd

from hr_ai.data.sources.base import Tables

FeatureFunction: TypeAlias = Callable[[Tables, pd.Timestamp], pd.Series]
FEATURES: dict[str, FeatureFunction] = {}


def register_feature(name: str) -> Callable[[FeatureFunction], FeatureFunction]:
    """Register one computed feature under a stable configuration name.

    Args:
        name: Feature key used by the task YAML.

    Raises:
        ValueError: If the name is already registered.
    """
    def decorator(function: FeatureFunction) -> FeatureFunction:
        if name in FEATURES:
            raise ValueError(f"Feature {name!r} is already registered.")
        FEATURES[name] = function
        return function

    return decorator


def get_feature(name: str) -> FeatureFunction:
    """Return a registered feature or raise a readable lookup error.

    Args:
        name: Feature registry key.
    """
    try:
        return FEATURES[name]
    except KeyError as error:
        raise KeyError(f"Computed feature {name!r} is not registered.") from error
