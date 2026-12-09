"""Shared logging setup for the HR AI package."""

from __future__ import annotations

import logging


def configure_logging(level: str = "INFO") -> None:
    """Configure standard logging once using the requested level name.

    Args:
        level: A logging level name, such as ``INFO`` or ``DEBUG``.

    Raises:
        ValueError: If ``level`` is not a recognized logging level name.
    """
    normalized_level = level.upper()
    resolved_level = logging.getLevelName(normalized_level)
    if not isinstance(resolved_level, int):
        # The input has the correct type but an unsupported value.
        raise ValueError(f"Unknown logging level {level!r}.")  # noqa: TRY004

    logging.basicConfig(
        level=resolved_level,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
        datefmt="%Y-%m-%dT%H:%M:%S",
    )


def get_logger(name: str) -> logging.Logger:
    """Return a named logger for a package module.

    Args:
        name: Usually ``__name__`` from the calling module.
    """
    return logging.getLogger(name)