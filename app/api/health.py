"""Health check endpoints — thin controller."""

from __future__ import annotations

from fastapi import APIRouter, Depends

from app.api.dependencies import get_app_settings
from app.core.config import Settings

router = APIRouter(tags=["health"])


@router.get("/")
@router.get("/health")
async def health_check(settings: Settings = Depends(get_app_settings)) -> dict[str, str]:
    """Liveness and readiness probe."""
    return {
        "status": "ok",
        "service": settings.APP_NAME,
        "version": settings.APP_VERSION,
        "environment": settings.APP_ENV,
    }
