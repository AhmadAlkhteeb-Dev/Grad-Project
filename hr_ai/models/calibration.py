"""Probability calibration fitted on the dedicated calibration partition."""

from __future__ import annotations

from sklearn.calibration import CalibratedClassifierCV
from sklearn.frozen import FrozenEstimator
from sklearn.pipeline import Pipeline


def calibrate_pipeline(base_pipeline: Pipeline, X_cal: object, y_cal: object, method: str) -> CalibratedClassifierCV:
    """Fit a calibrated wrapper around an already trained base pipeline.

    Args:
        base_pipeline: Estimator fitted only on training rows.
        X_cal: Dedicated calibration predictors.
        y_cal: Calibration labels.
        method: Calibration curve method, normally ``sigmoid``.
    """
    if method not in {"sigmoid", "isotonic"}:
        raise ValueError(f"Unsupported calibration method {method!r}.")
    calibrated = CalibratedClassifierCV(FrozenEstimator(base_pipeline), method=method)
    calibrated.fit(X_cal, y_cal)
    return calibrated
