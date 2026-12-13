"""Structured logging configuration with correlation ID context."""

from __future__ import annotations

import contextvars
import json
import logging
import os
import sys
from datetime import datetime, timezone
from logging.handlers import RotatingFileHandler
from typing import Any

from app.core.config import Settings, get_settings

_correlation_id_var: contextvars.ContextVar[str] = contextvars.ContextVar(
    "correlation_id", default="-"
)


def set_correlation_id(correlation_id: str) -> contextvars.Token[str]:
    """Bind a correlation ID to the current execution context."""
    return _correlation_id_var.set(correlation_id or "-")


def get_correlation_id() -> str:
    """Retrieve the active correlation ID for the current context."""
    return _correlation_id_var.get()


class CorrelationFilter(logging.Filter):
    """Injects correlation_id into every LogRecord."""

    def filter(self, record: logging.LogRecord) -> bool:
        if not hasattr(record, "correlation_id"):
            record.correlation_id = get_correlation_id()
        return True


class JsonLogFormatter(logging.Formatter):
    """Structured JSON log formatter for production log ingestion."""

    _RESERVED = {
        "args",
        "asctime",
        "created",
        "exc_info",
        "exc_text",
        "filename",
        "funcName",
        "levelname",
        "levelno",
        "lineno",
        "module",
        "msecs",
        "message",
        "msg",
        "name",
        "pathname",
        "process",
        "processName",
        "relativeCreated",
        "stack_info",
        "thread",
        "threadName",
        "taskName",
    }

    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "timestamp": datetime.fromtimestamp(record.created, tz=timezone.utc).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "correlation_id": getattr(record, "correlation_id", get_correlation_id()),
            "message": record.getMessage(),
        }
        for key, value in record.__dict__.items():
            if key not in self._RESERVED and not key.startswith("_") and key != "correlation_id":
                payload[key] = value
        if record.exc_info:
            payload["exception"] = self.formatException(record.exc_info)
        return json.dumps(payload, default=str)


class ConsoleLogFormatter(logging.Formatter):
    """Human-readable structured formatter for local development and rotating file logs."""

    def __init__(self) -> None:
        super().__init__(
            fmt="[%(asctime)s] [%(levelname)s] [%(name)s] [corr=%(correlation_id)s]: %(message)s",
            datefmt="%Y-%m-%d %H:%M:%S",
        )


def _configure_logger(logger: logging.Logger, settings: Settings) -> logging.Logger:
    level = getattr(logging, settings.LOG_LEVEL.upper(), logging.INFO)
    logger.setLevel(level)

    if logger.handlers:
        return logger

    corr_filter = CorrelationFilter()
    formatter: logging.Formatter = (
        JsonLogFormatter() if settings.LOG_JSON else ConsoleLogFormatter()
    )

    console_handler = logging.StreamHandler(sys.stdout)
    console_handler.setLevel(level)
    console_handler.addFilter(corr_filter)
    console_handler.setFormatter(formatter)
    logger.addHandler(console_handler)

    try:
        os.makedirs(settings.LOGS_DIR, exist_ok=True)
        log_file = os.path.join(settings.LOGS_DIR, "app.log")
        file_handler = RotatingFileHandler(
            filename=log_file,
            maxBytes=10 * 1024 * 1024,
            backupCount=5,
            encoding="utf-8",
        )
        file_handler.setLevel(level)
        file_handler.addFilter(corr_filter)
        file_handler.setFormatter(formatter)
        logger.addHandler(file_handler)
    except OSError:
        # Read-only filesystem fallback: console handler remains active.
        pass

    logger.propagate = False
    return logger


def setup_logging(settings: Settings | None = None) -> logging.Logger:
    """Initialize root application logger."""
    active_settings = settings or get_settings()
    return _configure_logger(logging.getLogger("app"), active_settings)


def get_logger(name: str = "app", settings: Settings | None = None) -> logging.Logger:
    """Return a configured domain logger."""
    active_settings = settings or get_settings()
    qualified_name = name if name.startswith("app.") or name == "app" else f"app.{name}"
    return _configure_logger(logging.getLogger(qualified_name), active_settings)
