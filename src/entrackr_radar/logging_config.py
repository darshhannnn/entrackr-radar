"""Rotating file logging so scheduled daily runs are never silent on failure."""

from __future__ import annotations

import logging
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Optional

DEFAULT_LOG_PATH = Path("logs/entrackr.log")
_CONFIGURED = False


def configure_logging(log_path: Optional[Path] = None, level: int = logging.INFO) -> Path:
    """Configure package-wide rotating file logging (idempotent)."""
    global _CONFIGURED
    target = log_path or DEFAULT_LOG_PATH
    target.parent.mkdir(parents=True, exist_ok=True)

    root_logger = logging.getLogger("entrackr_radar")
    root_logger.setLevel(level)

    if not _CONFIGURED:
        handler = RotatingFileHandler(
            str(target),
            maxBytes=2 * 1024 * 1024,
            backupCount=3,
            encoding="utf-8",
        )
        formatter = logging.Formatter(
            "%(asctime)s [%(levelname)s] %(name)s: %(message)s",
            datefmt="%Y-%m-%d %H:%M:%S",
        )
        handler.setFormatter(formatter)
        root_logger.addHandler(handler)
        root_logger.propagate = False
        _CONFIGURED = True

    return target


def get_logger(name: str) -> logging.Logger:
    return logging.getLogger(name)
