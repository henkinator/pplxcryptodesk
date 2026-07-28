"""Structured JSON logging via stdlib ``logging`` (no external structlog dep).

Secrets must never reach the logs. Callers are responsible for redacting
sensitive values (see :func:`desk.config.redact`) before passing them to a
log call; this module additionally guards against a small set of known
secret-like field names as a defense-in-depth measure.
"""

from __future__ import annotations

import json
import logging
import sys
from datetime import UTC, datetime
from typing import Any

_SECRET_FIELD_HINTS = ("key", "secret", "token", "password", "confirm")


class JsonFormatter(logging.Formatter):
    """Render log records as single-line JSON objects."""

    def format(self, record: logging.LogRecord) -> str:  # noqa: A003
        payload: dict[str, Any] = {
            "timestamp": datetime.fromtimestamp(record.created, tz=UTC).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
        }
        extra = getattr(record, "extra_fields", None)
        if isinstance(extra, dict):
            for k, v in extra.items():
                payload[k] = _scrub(k, v)
        if record.exc_info:
            payload["exc_info"] = self.formatException(record.exc_info)
        return json.dumps(payload, default=str)


class TextFormatter(logging.Formatter):
    """Human-readable single-line formatter for local/dev usage."""

    def __init__(self) -> None:
        super().__init__(fmt="%(asctime)s %(levelname)-8s %(name)s: %(message)s")


def _scrub(key: str, value: Any) -> Any:
    lowered = key.lower()
    if any(hint in lowered for hint in _SECRET_FIELD_HINTS):
        return "<redacted>"
    return value


def configure_logging(level: str = "INFO", json_output: bool = True) -> None:
    """Configure the root ``desk`` logger. Safe to call multiple times."""
    logger = logging.getLogger("desk")
    logger.setLevel(level.upper())
    logger.propagate = False
    logger.handlers.clear()

    handler = logging.StreamHandler(stream=sys.stdout)
    handler.setFormatter(JsonFormatter() if json_output else TextFormatter())
    logger.addHandler(handler)


def get_logger(name: str) -> logging.Logger:
    """Return a child logger under the ``desk`` namespace."""
    return logging.getLogger(f"desk.{name}")


def log_event(logger: logging.Logger, level: int, message: str, **fields: Any) -> None:
    """Log ``message`` with structured ``fields`` attached (JSON-friendly)."""
    logger.log(level, message, extra={"extra_fields": fields})
