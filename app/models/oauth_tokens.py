"""SQLAlchemy ORM model and Pydantic schemas for OAuth2 credentials."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict
from sqlalchemy import Float, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.models.database import Base, TimestampMixin


class OAuthTokenRecord(TimestampMixin, Base):
    """Persisted OAuth2 access & refresh tokens keyed by integration provider."""

    __tablename__ = "oauth_tokens"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    provider: Mapped[str] = mapped_column(String(64), unique=True, index=True, nullable=False)
    access_token: Mapped[str] = mapped_column(Text, nullable=False)
    refresh_token: Mapped[str | None] = mapped_column(Text)
    token_type: Mapped[str] = mapped_column(String(32), default="Bearer")
    scopes: Mapped[str | None] = mapped_column(Text)
    expires_at: Mapped[float | None] = mapped_column(Float)


class OAuthTokenPayload(BaseModel):
    """Token payload returned by an OAuth2 token endpoint."""

    model_config = ConfigDict(extra="allow")

    access_token: str
    refresh_token: str | None = None
    expires_in: int = 3600
    token_type: str = "Bearer"
    scope: str | None = None


class OAuthCallbackResponse(BaseModel):
    """HTTP response returned by the /callback OAuth endpoint."""

    status: str
    message: str | None = None
    provider: str = "approvalmax"
    access_token_preview: str | None = None
    refresh_token_preview: str | None = None
    error: str | None = None
    error_description: str | None = None
    status_code: int | None = None
