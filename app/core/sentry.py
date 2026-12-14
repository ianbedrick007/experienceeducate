"""Sentry error and performance monitoring initialization."""

from __future__ import annotations

import logging
import re
from typing import Any

import sentry_sdk
from sentry_sdk.integrations.fastapi import FastApiIntegration
from sentry_sdk.integrations.logging import LoggingIntegration
from sentry_sdk.integrations.sqlalchemy import SqlalchemyIntegration

from app.core.config import Settings, get_settings
from app.core.logging import get_logger

_SENSITIVE_HEADERS = {
    "authorization",
    "cookie",
    "set-cookie",
    "x-am-signature",
    "x-nylas-signature",
    "x-api-key",
}

_SENSITIVE_QUERY_RE = re.compile(
    r"((?:^|&)(?:code|access_token|refresh_token|client_secret)=)[^&]*",
    re.IGNORECASE,
)


def _scrub_sensitive_data(event: dict[str, Any], hint: dict[str, Any]) -> dict[str, Any]:
    """Redact authentication headers, webhook signatures, and OAuth query tokens before sending to Sentry."""
    del hint
    request_data = event.get("request")
    if isinstance(request_data, dict):
        headers = request_data.get("headers")
        if isinstance(headers, dict):
            request_data["headers"] = {
                k: ("[REDACTED]" if k.lower() in _SENSITIVE_HEADERS else v)
                for k, v in headers.items()
            }
        query_string = request_data.get("query_string")
        if isinstance(query_string, str) and query_string:
            request_data["query_string"] = _SENSITIVE_QUERY_RE.sub(
                r"\1[REDACTED]", query_string
            )
    return event


def init_sentry(settings: Settings | None = None) -> bool:
    """Initialize Sentry SDK when SENTRY_DSN is configured. Returns True if enabled."""
    active_settings = settings or get_settings()
    dsn = (active_settings.SENTRY_DSN or "").strip()
    if not dsn:
        return False

    logger = get_logger("core.sentry", active_settings)
    environment = active_settings.SENTRY_ENVIRONMENT or active_settings.APP_ENV

    sentry_sdk.init(
        dsn=dsn,
        environment=environment,
        release=f"experience-educate@{active_settings.APP_VERSION}",
        traces_sample_rate=active_settings.SENTRY_TRACES_SAMPLE_RATE,
        send_default_pii=False,
        before_send=_scrub_sensitive_data,
        integrations=[
            FastApiIntegration(),
            SqlalchemyIntegration(),
            LoggingIntegration(level=logging.INFO, event_level=logging.ERROR),
        ],
    )
    logger.info(f"Sentry initialized for environment '{environment}'.")
    return True
