"""FastAPI router assembly for thin HTTP controllers."""

from __future__ import annotations

from fastapi import APIRouter

from app.api.auth import router as auth_router
from app.api.health import router as health_router
from app.api.webhooks import router as webhooks_router

api_router = APIRouter()
api_router.include_router(health_router)
api_router.include_router(auth_router)
api_router.include_router(webhooks_router)

__all__ = ["api_router", "health_router", "auth_router", "webhooks_router"]
