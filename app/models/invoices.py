"""SQLAlchemy ORM model and Pydantic schemas for URA fiscal e-invoices."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict
from sqlalchemy import Float, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.models.database import Base, TimestampMixin


class FiscalInvoiceRecord(TimestampMixin, Base):
    """Persisted URA fiscal document extracted from incoming Nylas emails."""

    __tablename__ = "fiscal_invoices"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    fiscal_document_number: Mapped[str] = mapped_column(String(128), index=True, nullable=False)
    nylas_message_id: Mapped[str | None] = mapped_column(String(128), index=True)
    nylas_grant_id: Mapped[str | None] = mapped_column(String(128))
    attachment_filename: Mapped[str | None] = mapped_column(String(255))

    trade_name: Mapped[str | None] = mapped_column(String(255))
    gross_amount: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    currency_code: Mapped[str | None] = mapped_column(String(16), default="UGX")
    invoice_date: Mapped[str | None] = mapped_column(String(64))

    matched_bill_request_id: Mapped[str | None] = mapped_column(String(128), index=True)
    request_details: Mapped[str | None] = mapped_column(Text)
    date_approved_by_finance: Mapped[str | None] = mapped_column(String(128))
    tracker_row_index: Mapped[int | None] = mapped_column(Integer)
    confidence_notes: Mapped[str | None] = mapped_column(Text)


class ExtractedInvoiceSchema(BaseModel):
    """Structured output extracted from a URA fiscal receipt / e-invoice PDF."""

    fiscal_document_number: str = ""
    trade_name: str = ""
    gross_amount: float = 0.0
    invoice_date: str = ""
    confidence_notes: str = ""


class PaymentTrackerRowSchema(BaseModel):
    """Canonical schema mapping a fiscal invoice to Educate!'s Payment Tracker sheet."""

    date: str
    invoice_number: str = "N/A"
    request_details: str = ""
    payee: str = "N/A"
    amount: float = 0.0
    date_approved_by_finance: str = "Pending Approval"

    def to_sheet_dict(self) -> dict[str, Any]:
        """Serialize to exact column headers configured in Google Sheets (Payment Tracker)."""
        return {
            "date": self.date,
            "invoiceNumber": self.invoice_number or "N/A",
            "requestDetails": self.request_details,
            "payee": self.payee or "N/A",
            "amount": self.amount,
            "dateApprovedByFinance": self.date_approved_by_finance,
        }

    to_sheetson_dict = to_sheet_dict


class FiscalInvoiceReadSchema(BaseModel):
    """Read DTO for persisted FiscalInvoiceRecord entities."""

    model_config = ConfigDict(from_attributes=True)

    id: int
    fiscal_document_number: str
    nylas_message_id: str | None = None
    trade_name: str | None = None
    gross_amount: float
    invoice_date: str | None = None
    matched_bill_request_id: str | None = None
    date_approved_by_finance: str | None = None
    created_at: datetime
    updated_at: datetime
