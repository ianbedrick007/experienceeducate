"""Two-way reconciliation workflow between ApprovalMax bills (Bill Reviews) and URA fiscal invoices (Payment Tracker)."""

from __future__ import annotations

from typing import Any

from sqlalchemy import select

from app.core.config import Settings, get_settings
from app.core.logging import get_logger
from app.core.text import clean_html, format_iso_timestamp
from app.integrations.google_sheets import GoogleSheetsClient
from app.models.bills import BillRecord
from app.models.database import session_scope
from app.models.invoices import FiscalInvoiceRecord, PaymentTrackerRowSchema

logger = get_logger("workflows.reconciliation")


class ReconciliationWorkflow:
    """Orchestrates cross-referencing and two-way synchronization across bills and fiscal invoices."""

    def __init__(
        self,
        settings: Settings | None = None,
        sheets_client: GoogleSheetsClient | None = None,
    ) -> None:
        self.settings = settings or get_settings()
        self.sheets = sheets_client or GoogleSheetsClient(self.settings)

    def reconcile_fiscal_invoice_to_tracker(
        self,
        extracted: dict[str, Any],
        default_date: str = "",
        nylas_message_id: str | None = None,
        nylas_grant_id: str | None = None,
        attachment_filename: str | None = None,
    ) -> PaymentTrackerRowSchema:
        """
        Match an extracted URA fiscal document against Bill Reviews bills, backfill URA FDN if needed,
        and upsert the reconciled record into Payment Tracker and the database.
        """
        inv_number = str(extracted.get("fiscal_document_number") or "").strip()
        payee = str(extracted.get("trade_name") or "").strip()
        amount = float(extracted.get("gross_amount") or 0.0)
        inv_date = str(extracted.get("invoice_date") or "").strip() or default_date
        confidence_notes = str(extracted.get("confidence_notes") or "").strip()

        request_details = ""
        date_approved = "Pending Approval"
        matched_request_id: str | None = None

        if inv_number:
            bill_match = self.sheets.find_bill_by_ura_or_doc(inv_number)
            if bill_match:
                req_id = str(bill_match.get("requestId") or "").strip() or None
                matched_request_id = req_id
                logger.info(
                    f"Matched fiscal invoice '{inv_number}' to Bill Reviews bill requestId={req_id} "
                    f"(status={bill_match.get('requestStatus')})."
                )

                current_ura = str(bill_match.get("uraNumber") or "").strip()
                if req_id and current_ura != inv_number:
                    self.sheets.update_bill_row_by_request_id(
                        req_id,
                        {
                            "uraNumber": inv_number,
                            "fiscalDocumentNumber": inv_number,
                        },
                    )
                    self._backfill_db_bill_ura(req_id, inv_number)

                request_details = (
                    clean_html(bill_match.get("description"))
                    or clean_html(bill_match.get("additionalInformation"))
                    or str(bill_match.get("friendlyName") or "").strip()
                    or str(bill_match.get("documentName") or "").strip()
                )
                status = str(bill_match.get("requestStatus") or "").strip()
                if "approv" in status.lower():
                    date_approved = format_iso_timestamp(
                        bill_match.get("decisionDate") or bill_match.get("modifiedAt") or ""
                    )
                else:
                    date_approved = f"Pending ({status})" if status else "Pending Approval"
            else:
                logger.info(
                    f"No matching Bill Reviews bill found for fiscal invoice '{inv_number}'; "
                    "recording finance approval as Pending Approval."
                )

        tracker_row = PaymentTrackerRowSchema(
            date=inv_date,
            invoice_number=inv_number or "N/A",
            request_details=request_details,
            payee=payee or "N/A",
            amount=amount,
            date_approved_by_finance=date_approved,
        )
        tracker_dict = tracker_row.to_sheet_dict()

        tracker_row_index: int | None = None
        existing_tracker = (
            self.sheets.find_payment_tracker_by_invoice(inv_number) if inv_number else None
        )
        if existing_tracker and existing_tracker.get("rowIndex"):
            tracker_row_index = int(existing_tracker["rowIndex"])
            self.sheets.update_payment_tracker_row(tracker_row_index, tracker_dict)
        else:
            tracker_row_index = self.sheets.append_payment_tracker_row(tracker_dict)

        self._persist_fiscal_invoice_db(
            fiscal_document_number=inv_number or "N/A",
            nylas_message_id=nylas_message_id,
            nylas_grant_id=nylas_grant_id,
            attachment_filename=attachment_filename,
            trade_name=payee or None,
            gross_amount=amount,
            invoice_date=inv_date,
            matched_bill_request_id=matched_request_id,
            request_details=request_details,
            date_approved_by_finance=date_approved,
            tracker_row_index=tracker_row_index,
            confidence_notes=confidence_notes,
        )
        return tracker_row

    def reconcile_approved_bill_to_tracker(
        self,
        doc_name: str,
        decision_date: str,
        description: str = "",
        ura_number: str = "",
    ) -> dict[str, str]:
        """
        When an ApprovalMax bill is approved, locate any matching Payment Tracker row,
        update its finance approval date, and return any official FDN to backfill onto Bill Reviews.
        """
        backfill_fields: dict[str, str] = {}
        lookup_key = (ura_number or doc_name or "").strip()
        if not lookup_key:
            return backfill_fields

        try:
            tracker_match = self.sheets.find_payment_tracker_by_invoice(lookup_key)
            if not tracker_match and ura_number and doc_name and ura_number != doc_name:
                tracker_match = self.sheets.find_payment_tracker_by_invoice(doc_name)

            if tracker_match and tracker_match.get("rowIndex"):
                row_idx = int(tracker_match["rowIndex"])
                tracker_updates: dict[str, Any] = {"dateApprovedByFinance": decision_date}
                if description and not tracker_match.get("requestDetails"):
                    tracker_updates["requestDetails"] = description
                self.sheets.update_payment_tracker_row(row_idx, tracker_updates)

                real_fdn = str(tracker_match.get("invoiceNumber") or "").strip()
                if real_fdn and real_fdn != "N/A":
                    self._update_db_invoice_approval(real_fdn, decision_date)
                    if real_fdn != doc_name:
                        backfill_fields["uraNumber"] = real_fdn
                        backfill_fields["fiscalDocumentNumber"] = real_fdn
        except Exception as exc:
            logger.warning(f"Error during approval two-way Payment Tracker sync: {exc}")

        return backfill_fields

    @staticmethod
    def _update_db_invoice_approval(fiscal_document_number: str, decision_date: str) -> None:
        try:
            with session_scope() as session:
                record = session.scalar(
                    select(FiscalInvoiceRecord).where(
                        FiscalInvoiceRecord.fiscal_document_number == fiscal_document_number
                    )
                )
                if record is not None:
                    record.date_approved_by_finance = decision_date
        except Exception as exc:
            logger.debug(f"Skipping DB fiscal invoice approval sync: {exc}")

    @staticmethod
    def _backfill_db_bill_ura(request_id: str, ura_number: str) -> None:
        try:
            with session_scope() as session:
                record = session.scalar(
                    select(BillRecord).where(BillRecord.request_id == request_id)
                )
                if record is not None:
                    record.ura_number = ura_number
        except Exception as exc:
            logger.debug(f"Skipping DB bill URA backfill: {exc}")

    @staticmethod
    def _persist_fiscal_invoice_db(
        *,
        fiscal_document_number: str,
        nylas_message_id: str | None,
        nylas_grant_id: str | None,
        attachment_filename: str | None,
        trade_name: str | None,
        gross_amount: float,
        invoice_date: str | None,
        matched_bill_request_id: str | None,
        request_details: str | None,
        date_approved_by_finance: str | None,
        tracker_row_index: int | None,
        confidence_notes: str | None,
    ) -> None:
        try:
            with session_scope() as session:
                existing: FiscalInvoiceRecord | None = None
                if fiscal_document_number and fiscal_document_number != "N/A":
                    existing = session.scalar(
                        select(FiscalInvoiceRecord).where(
                            FiscalInvoiceRecord.fiscal_document_number == fiscal_document_number
                        )
                    )
                if existing is None:
                    session.add(
                        FiscalInvoiceRecord(
                            fiscal_document_number=fiscal_document_number,
                            nylas_message_id=nylas_message_id,
                            nylas_grant_id=nylas_grant_id,
                            attachment_filename=attachment_filename,
                            trade_name=trade_name,
                            gross_amount=gross_amount,
                            invoice_date=invoice_date,
                            matched_bill_request_id=matched_bill_request_id,
                            request_details=request_details,
                            date_approved_by_finance=date_approved_by_finance,
                            tracker_row_index=tracker_row_index,
                            confidence_notes=confidence_notes,
                        )
                    )
                else:
                    existing.nylas_message_id = nylas_message_id or existing.nylas_message_id
                    existing.nylas_grant_id = nylas_grant_id or existing.nylas_grant_id
                    existing.attachment_filename = (
                        attachment_filename or existing.attachment_filename
                    )
                    existing.trade_name = trade_name or existing.trade_name
                    existing.gross_amount = gross_amount
                    existing.invoice_date = invoice_date or existing.invoice_date
                    existing.matched_bill_request_id = (
                        matched_bill_request_id or existing.matched_bill_request_id
                    )
                    existing.request_details = request_details or existing.request_details
                    existing.date_approved_by_finance = (
                        date_approved_by_finance or existing.date_approved_by_finance
                    )
                    existing.tracker_row_index = tracker_row_index or existing.tracker_row_index
                    existing.confidence_notes = confidence_notes or existing.confidence_notes
        except Exception as exc:
            logger.debug(f"Skipping DB fiscal invoice persistence: {exc}")
