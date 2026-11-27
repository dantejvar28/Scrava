"""Logging setup for Scrava applications and background services.

Nothing is configured at import time: call :func:`configure_logging` from the
application entry point.
"""

from __future__ import annotations

import logging
from pathlib import Path

__all__ = ["configure_logging", "DEFAULT_LOG_FORMAT"]

DEFAULT_LOG_FORMAT = (
    "%(asctime)s | %(levelname)-8s | %(name)s | %(message)s"
)
DEFAULT_DATE_FORMAT = "%Y-%m-%d %H:%M:%S"

_HANDLER_MARKER = "_scrava_core_handler"


def _coerce_level(level: str | int) -> int:
    if isinstance(level, int):
        return level

    resolved = logging.getLevelName(str(level).upper())
    if isinstance(resolved, int):
        return resolved

    raise ValueError(f"Unknown log level: {level!r}")


def configure_logging(
    level: str = "INFO",
    log_file: str | Path | None = None,
) -> logging.Logger:
    """Configure and return the ``scrava_core`` logger.

    Handlers installed by previous calls are replaced, so calling this from
    several entry points does not duplicate log lines. A file handler is added
    when ``log_file`` is provided; its parent directory is created on demand.
    """
    logger = logging.getLogger("scrava_core")
    logger.setLevel(_coerce_level(level))
    logger.propagate = False

    for handler in list(logger.handlers):
        if getattr(handler, _HANDLER_MARKER, False):
            logger.removeHandler(handler)
            handler.close()

    formatter = logging.Formatter(DEFAULT_LOG_FORMAT, DEFAULT_DATE_FORMAT)

    stream_handler = logging.StreamHandler()
    stream_handler.setFormatter(formatter)
    setattr(stream_handler, _HANDLER_MARKER, True)
    logger.addHandler(stream_handler)

    if log_file is not None:
        path = Path(log_file)
        path.parent.mkdir(parents=True, exist_ok=True)

        file_handler = logging.FileHandler(path, encoding="utf-8")
        file_handler.setFormatter(formatter)
        setattr(file_handler, _HANDLER_MARKER, True)
        logger.addHandler(file_handler)

    return logger
