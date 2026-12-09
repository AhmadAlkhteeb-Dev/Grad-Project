"""Factories for the configured classification algorithms."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any, TypeAlias

from catboost import CatBoostClassifier
from lightgbm import LGBMClassifier
from sklearn.base import BaseEstimator
from sklearn.dummy import DummyClassifier
from sklearn.ensemble import RandomForestClassifier
from sklearn.linear_model import LogisticRegression

ModelFactory: TypeAlias = Callable[[dict[str, Any], int], BaseEstimator]
MODELS: dict[str, ModelFactory] = {}


def register_model(name: str) -> Callable[[ModelFactory], ModelFactory]:
    """Register one estimator factory by its task-config name."""
    def decorator(factory: ModelFactory) -> ModelFactory:
        if name in MODELS:
            raise ValueError(f"Model {name!r} is already registered.")
        MODELS[name] = factory
        return factory
    return decorator


@register_model("dummy")
def _dummy(parameters: dict[str, Any], seed: int) -> BaseEstimator:
    """Build a constant-prior baseline classifier."""
    del seed
    return DummyClassifier(**parameters)


@register_model("logreg")
def _logistic(parameters: dict[str, Any], seed: int) -> BaseEstimator:
    """Build a seeded logistic regression classifier."""
    return LogisticRegression(random_state=seed, **parameters)


@register_model("lightgbm")
def _lightgbm(parameters: dict[str, Any], seed: int) -> BaseEstimator:
    """Build a seeded LightGBM classifier."""
    return LGBMClassifier(random_state=seed, **parameters)


@register_model("catboost")
def _catboost(parameters: dict[str, Any], seed: int) -> BaseEstimator:
    """Build a seeded CatBoost classifier without filesystem side effects."""
    configured = {**parameters}
    configured.setdefault("allow_writing_files", False)
    return CatBoostClassifier(random_seed=seed, **configured)


@register_model("random_forest")
def _random_forest(parameters: dict[str, Any], seed: int) -> BaseEstimator:
    """Build a seeded random forest classifier."""
    return RandomForestClassifier(random_state=seed, **parameters)


def build_model(name: str, fixed: dict[str, Any], parameters: dict[str, Any], seed: int) -> BaseEstimator:
    """Build an estimator using fixed and trial-selected parameters.

    Args:
        name: Registered model name.
        fixed: Model YAML fixed parameters.
        parameters: Parameters selected by the search.
        seed: Project seed.
    """
    try:
        factory = MODELS[name]
    except KeyError as error:
        raise KeyError(f"Model {name!r} is not registered.") from error
    combined = {**fixed, **parameters}
    if name == "dummy":
        combined.setdefault("strategy", "prior")
    return factory(combined, seed)
