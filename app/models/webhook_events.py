"""SQLAlchemy ORM model and Pydantic schemas for inbound webhook events."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import DateTime, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.models.database import Base, TimestampMixin


class WebhookEventRecord(TimestampMixin, Base):
    """Inbound webhook audit log and idempotency ledger."""

    __tablename__ = "webhook_events"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    source: Mapped[str] = mapped_column(String(32), index=True, nullable=False)
    idempotency_key: Mapped[str] = mapped_column(String(255), unique=True, index=True, nullable=False)
    event_type: Mapped[str | None] = mapped_column(String(128), index=True)
    event_subtype: Mapped[str | None] = mapped_column(String(128))
    entity_id: Mapped[str | None] = mapped_column(String(128), index=True)
    status: Mapped[str] = mapped_column(String(32), default="received", index=True, nullable=False)
    error_message: Mapped[str | None] = mapped_column(Text)
    payload_json: Mapped[str] = mapped_column(Text, nullable=False)
    processed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class ApprovalMaxEventItem(BaseModel):
    """Individual ApprovalMax event inside a webhook envelope."""

    model_config = ConfigDict(extra="allow")

    EventType: str = ""
    EventSubType: str = ""
    RequestType: str = "StandaloneDocument"
    RequestId: str | None = None
    CompanyId: str | None = None
    TimeStamp: str = ""


class ApprovalMaxWebhookPayload(BaseModel):
    """Top-level ApprovalMax webhook request payload."""

    model_config = ConfigDict(extra="allow")

    Events: list[ApprovalMaxEventItem] = Field(default_factory=list)
    Entropy: str | None = None


class NylasWebhookPayload(BaseModel):
    """Top-level Nylas v3 CloudEvents webhook request payload."""

    model_config = ConfigDict(extra="allow")

    specversion: str | None = "1.0"
    type: str = ""
    id: str | None = None
    data: dict[str, Any] | list[dict[str, Any]] = Field(default_factory=dict)


class WebhookAckResponse(BaseModel):
    """Standard immediate HTTP 200 acknowledgement returned to webhook senders."""

    status: str = "received"
    message: str
