"""SQLAlchemy ORM model and Pydantic schemas for ApprovalMax bills."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import Boolean, Float, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.models.database import Base, TimestampMixin


class BillRecord(TimestampMixin, Base):
    """Persisted ApprovalMax bill lifecycle state and compliance audit result."""

    __tablename__ = "bills"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    request_id: Mapped[str] = mapped_column(String(128), unique=True, index=True, nullable=False)
    company_id: Mapped[str | None] = mapped_column(String(128), index=True)
    request_type: Mapped[str] = mapped_column(String(64), default="StandaloneDocument")
    request_status: Mapped[str] = mapped_column(String(64), default="Submitted", index=True)

    document_number: Mapped[str | None] = mapped_column(String(128), index=True)
    ura_number: Mapped[str | None] = mapped_column(String(128), index=True)
    vendor_name: Mapped[str | None] = mapped_column(String(255))
    currency_code: Mapped[str | None] = mapped_column(String(16))
    exchange_rate: Mapped[float | None] = mapped_column(Float)
    total_amount: Mapped[float | None] = mapped_column(Float)

    bill_date: Mapped[str | None] = mapped_column(String(64))
    submitted_at: Mapped[str | None] = mapped_column(String(64))
    modified_at: Mapped[str | None] = mapped_column(String(64))
    decision_date: Mapped[str | None] = mapped_column(String(64))

    author_id: Mapped[str | None] = mapped_column(String(128))
    author_full_name: Mapped[str | None] = mapped_column(String(255))
    description: Mapped[str | None] = mapped_column(Text)
    additional_information: Mapped[str | None] = mapped_column(Text)
    events_summary: Mapped[str | None] = mapped_column(Text)

    ai_decision: Mapped[str | None] = mapped_column(String(32), index=True)
    amount_match: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    requires_director_approval: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    policy_version: Mapped[str | None] = mapped_column(String(32))
    ai_review_summary: Mapped[str | None] = mapped_column(Text)

    drive_folder_id: Mapped[str | None] = mapped_column(String(128))
    drive_folder_link: Mapped[str | None] = mapped_column(Text)
    drive_file_id: Mapped[str | None] = mapped_column(String(128))
    drive_file_link: Mapped[str | None] = mapped_column(Text)
    sheets_row_index: Mapped[int | None] = mapped_column(Integer)
    raw_payload_json: Mapped[str | None] = mapped_column(Text)


class BillAttachmentSchema(BaseModel):
    """Attachment descriptor returned by ApprovalMax request details."""

    attachment_id: str = Field(default="")
    file_name: str = Field(default="unnamed_file.pdf")
    file_size: int | None = None

    @classmethod
    def from_api_dict(cls, raw: dict[str, Any]) -> BillAttachmentSchema:
        return cls(
            attachment_id=str(raw.get("attachmentId") or raw.get("Id") or ""),
            file_name=str(raw.get("fileName") or raw.get("FileName") or "unnamed_file.pdf"),
            file_size=raw.get("fileSize"),
        )


class SheetBillRowSchema(BaseModel):
    """Canonical schema mapping a bill record to Educate!'s Google Sheet (Bill Reviews)."""

    request_id: str
    version: Any = None
    origin: str | None = None
    friendly_name: str | None = None
    currency_code: str | None = None
    exchange_rate: float | None = None
    created_at: str = ""
    modified_at: str = ""
    decision_date: str = ""
    request_status: str = "Submitted"
    total: Any = None
    document_name: str | None = None
    ura_number: str = ""
    events: str = ""
    description: str = ""
    date: str = ""
    additional_information: str = ""
    request_type: str = "StandaloneDocument"
    author_full_name: str = "Unknown Author"
    amount_match: bool = False
    ai_decision: str = "FLAG"
    ai_review: str = ""
    comments: str = ""
    drive_links: list[str] = Field(default_factory=list)

    def to_sheet_dict(self) -> dict[str, Any]:
        """Serialize to exact column headers configured in Google Sheets (Bill Reviews)."""
        return {
            "requestId": self.request_id,
            "version": self.version,
            "origin": self.origin,
            "friendlyName": self.friendly_name,
            "currencyCode": self.currency_code,
            "exchangeRate": self.exchange_rate,
            "createdAt": self.created_at,
            "modifiedAt": self.modified_at,
            "decisionDate": self.decision_date,
            "requestStatus": self.request_status,
            "total": self.total,
            "documentName": self.document_name,
            "uraNumber": self.ura_number,
            "fiscalDocumentNumber": self.ura_number,
            "events": self.events,
            "description": self.description,
            "date": self.date,
            "additionalInformation": self.additional_information,
            "requestType": self.request_type,
            "authorFullName": self.author_full_name,
            "amountMatch": self.amount_match,
            "aiDecision": self.ai_decision,
            "aidecision": self.ai_decision,
            "aiReview": self.ai_review,
            "comments": self.comments,
            "driveLinks": "\n".join(self.drive_links),
        }

    to_sheetson_dict = to_sheet_dict


class BillReadSchema(BaseModel):
    """Read DTO for persisted BillRecord entities."""

    model_config = ConfigDict(from_attributes=True)

    id: int
    request_id: str
    company_id: str | None = None
    request_type: str
    request_status: str
    document_number: str | None = None
    ura_number: str | None = None
    vendor_name: str | None = None
    currency_code: str | None = None
    total_amount: float | None = None
    ai_decision: str | None = None
    amount_match: bool
    requires_director_approval: bool
    policy_version: str | None = None
    decision_date: str | None = None
    created_at: datetime
    updated_at: datetime
