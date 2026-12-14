"""ApprovalMax bill lifecycle orchestration workflow (Submitted, Approved, Rejected)."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
from datetime import datetime, timezone
from typing import Any, Literal

from sqlalchemy import select

from app.compliance.reviewer import ComplianceReviewer, format_review_comment
from app.compliance.rules import clean_numerical_value
from app.core.config import Settings, get_settings
from app.core.logging import get_logger, set_correlation_id
from app.core.pdf import append_pdf, merge_attachments_to_pdf
from app.core.text import (
    append_to_csv_archive,
    clean_html,
    format_iso_timestamp,
    sanitize_filename,
    summarize_events,
)
from app.integrations.approvalmax import ApprovalMaxClient
from app.integrations.google_drive import GoogleDriveClient
from app.integrations.google_sheets import GoogleSheetsClient
from app.models.bills import BillAttachmentSchema, BillRecord, SheetBillRowSchema
from app.models.database import session_scope
from app.models.webhook_events import ApprovalMaxWebhookPayload, WebhookEventRecord
from app.workflows.reconciliation import ReconciliationWorkflow

logger = get_logger("workflows.bill_lifecycle")

EventCategory = Literal["submitted", "approved", "rejected", "unknown"]


def classify_approvalmax_event(event_type: str, event_sub_type: str = "") -> EventCategory:
    """
    Classify an ApprovalMax webhook event into 'submitted', 'approved', 'rejected', or 'unknown'.

    - Rejection keywords are checked BEFORE approval keywords so events like
      'ApprovalRejected' are never misclassified as 'approved'.
    - Unknown or non-lifecycle events (e.g. 'CommentAdded', 'StepAssigned') return
      'unknown' and are safely ignored rather than defaulting to bill submission.
    """
    et = (event_type or "").strip().lower()
    est = (event_sub_type or "").strip().lower()
    if not et and not est:
        return "unknown"

    combined = f"{et} {est}".strip()

    if any(kw in combined for kw in ("reject", "declin", "cancel")):
        return "rejected"

    if "submit" in combined or et in (
        "workflowstarted",
        "requestcreated",
        "billcreated",
        "created",
    ):
        return "submitted"

    if (
        "approved" in combined
        or et in ("decided", "approvaldecisionmade")
        or est == "decided"
    ):
        return "approved"

    return "unknown"


def build_bill_folder_name(doc_name: str, vendor_name: str, request_id: str) -> str:
    """Construct the canonical Google Drive folder name for an ApprovalMax bill."""
    safe_doc = sanitize_filename(doc_name) or "Bill"
    safe_vendor = sanitize_filename(vendor_name) or "Vendor"
    return f"{safe_doc} - {safe_vendor} - {request_id[:8]}".strip(" -_")


class BillLifecycleWorkflow:
    """End-to-end business orchestration for ApprovalMax bill webhooks."""

    def __init__(
        self,
        settings: Settings | None = None,
        approvalmax_client: ApprovalMaxClient | None = None,
        drive_client: GoogleDriveClient | None = None,
        sheets_client: GoogleSheetsClient | None = None,
        compliance_reviewer: ComplianceReviewer | None = None,
        reconciliation_workflow: ReconciliationWorkflow | None = None,
    ) -> None:
        self.settings = settings or get_settings()
        self.approvalmax = approvalmax_client or ApprovalMaxClient(self.settings)
        self.drive = drive_client or GoogleDriveClient(self.settings)
        self.sheets = sheets_client or GoogleSheetsClient(self.settings)
        self.reviewer = compliance_reviewer or ComplianceReviewer(self.settings)
        self.reconciliation = reconciliation_workflow or ReconciliationWorkflow(
            settings=self.settings,
            sheets_client=self.sheets,
        )

    def handle_bill_submitted(
        self,
        company_id: str,
        request_id: str,
        request_type: str,
        timestamp: str = "",
        token: str | None = None,
    ) -> SheetBillRowSchema | None:
        """Orchestrate Drive bundling, AI/deterministic compliance review, and Bill Reviews/DB persistence."""
        del timestamp
        bearer = token or self.approvalmax.get_access_token()
        data = self.approvalmax.get_request_details(
            company_id=company_id,
            request_id=request_id,
            request_type=request_type,
            token=bearer,
        )
        if not data:
            logger.error(f"Aborting submission workflow: could not fetch details for {request_id}.")
            return None

        doc_name = str(data.get("documentNumber") or data.get("name") or "Bill")
        friendly_name = str(data.get("friendlyName") or "")
        safe_doc = sanitize_filename(doc_name) or "Bill"
        folder_name = build_bill_folder_name(doc_name, friendly_name, request_id)

        folder_id, folder_link = self.drive.create_or_get_folder(folder_name)
        drive_links: list[str] = []
        if folder_link:
            drive_links.append(f"Folder: {folder_link}")

        download_dir = os.path.join(self.settings.DOWNLOADS_DIR, request_id)
        downloaded_files: list[str] = []
        drive_file_id: str | None = None
        drive_file_link: str | None = None

        try:
            raw_attachments = data.get("attachments") or data.get("Attachments") or []
            for raw_att in raw_attachments:
                if not isinstance(raw_att, dict):
                    continue
                att = BillAttachmentSchema.from_api_dict(raw_att)
                if not att.attachment_id:
                    continue
                dl_path = self.approvalmax.download_attachment(
                    company_id=company_id,
                    request_id=request_id,
                    attachment_id=att.attachment_id,
                    file_name=att.file_name,
                    dest_dir=download_dir,
                    token=bearer,
                )
                if dl_path:
                    downloaded_files.append(dl_path)

            if downloaded_files:
                output_pdf_name = f"{safe_doc}_Combined.pdf"
                output_pdf_path = os.path.join(download_dir, output_pdf_name)
                try:
                    merged_pdf = merge_attachments_to_pdf(downloaded_files, output_pdf_path)
                    drive_file_id, drive_file_link = self.drive.upload_file(
                        merged_pdf, folder_id, output_pdf_name
                    )
                    if drive_file_link:
                        drive_links.append(f"File: {drive_file_link}")
                except Exception as drive_exc:
                    logger.error(f"Failed merging/uploading PDF bundle for {request_id}: {drive_exc}")

            author_info = self.approvalmax.get_author_info(
                company_id=company_id,
                request_id=request_id,
                request_type=request_type,
                bill_data=data,
                token=bearer,
            )
            author_full_name = author_info.get("author_name") or "Unknown Author"

            ai_res = self.reviewer.review_bill(data, attachment_paths=downloaded_files)
            amount_match = bool(ai_res.get("amount_match", False))
            ai_decision = str(ai_res.get("overall_status", "FLAG"))
            requires_director = bool(ai_res.get("requires_director_approval", False))
            policy_version = str(
                ai_res.get("policy_version")
                or getattr(getattr(self.reviewer, "policy", None), "version", None)
                or self.settings.COMPLIANCE_POLICY_VERSION
                or "uganda_v1"
            )
            ai_review_text = str(ai_res.get("summary_formatted") or ai_res.get("summary") or "")
            ai_comment = str(ai_res.get("comment") or "").strip() or format_review_comment(
                ai_decision,
                str(ai_res.get("summary") or ai_review_text),
                ai_res.get("checks"),
            )
            raw_ext = (ai_res.get("raw_result") or {}).get("extracted_invoice") or {}
            ura_number = str(
                raw_ext.get("ura_reference") or raw_ext.get("fiscal_document_number") or ""
            ).strip()
            if not ura_number:
                ura_number = str(data.get("documentNumber") or data.get("name") or "").strip()

        finally:
            if os.path.exists(download_dir):
                shutil.rmtree(download_dir, ignore_errors=True)

        row_schema = SheetBillRowSchema(
            request_id=request_id,
            version=data.get("version"),
            origin=data.get("origin"),
            friendly_name=data.get("friendlyName"),
            currency_code=data.get("currencyCode"),
            exchange_rate=clean_numerical_value(data.get("exchangeRate")),
            created_at=format_iso_timestamp(data.get("createdAt")),
            modified_at=format_iso_timestamp(data.get("modifiedAt")),
            decision_date=format_iso_timestamp(data.get("decisionDate")),
            request_status=str(data.get("requestStatus") or "Submitted"),
            total=data.get("total"),
            document_name=data.get("documentNumber") or data.get("name"),
            ura_number=ura_number,
            events=summarize_events(data.get("events", [])),
            description=clean_html(data.get("description")),
            date=format_iso_timestamp(data.get("date")),
            additional_information=clean_html(data.get("additionalInformation")),
            request_type=request_type,
            author_full_name=author_full_name,
            amount_match=amount_match,
            ai_decision=ai_decision,
            ai_review=ai_review_text,
            comments=ai_comment,
            drive_links=drive_links,
        )
        row_dict = row_schema.to_sheet_dict()
        sheets_row_idx = self.sheets.append_bill_row(row_dict)

        self._upsert_bill_db(
            request_id=request_id,
            company_id=company_id,
            request_type=request_type,
            row_schema=row_schema,
            author_id=author_info.get("author_id"),
            requires_director_approval=requires_director,
            policy_version=policy_version,
            drive_folder_id=folder_id,
            drive_folder_link=folder_link,
            drive_file_id=drive_file_id,
            drive_file_link=drive_file_link,
            sheets_row_index=sheets_row_idx,
            raw_data=data,
        )

        if self.settings.ENABLE_CSV_LOG and self.settings.BILLS_CSV_PATH:
            try:
                append_to_csv_archive(self.settings.BILLS_CSV_PATH, row_dict)
            except Exception as csv_exc:
                logger.warning(f"Local CSV archive append warning: {csv_exc}")

        return row_schema

    def handle_bill_approved(
        self,
        company_id: str,
        request_id: str,
        request_type: str,
        timestamp: str = "",
        token: str | None = None,
    ) -> dict[str, Any]:
        """Orchestrate approval status sync, audit-report PDF append, and two-way Payment Tracker reconciliation."""
        bearer = token or self.approvalmax.get_access_token()
        data = self.approvalmax.get_request_details(
            company_id=company_id,
            request_id=request_id,
            request_type=request_type,
            token=bearer,
        )

        existing_meta = self._get_bill_reconciliation_meta_db(request_id)
        fallback_ts = timestamp or datetime.now(timezone.utc).isoformat()

        if data:
            decision_date = format_iso_timestamp(data.get("decisionDate") or fallback_ts)
            doc_name = (
                str(data.get("documentNumber") or data.get("name") or "").strip()
                or existing_meta["doc_name"]
            )
            friendly_name = (
                str(data.get("friendlyName") or "").strip() or existing_meta["vendor_name"]
            )
            description = (
                clean_html(data.get("description") or "") or existing_meta["description"]
            )
            events_summary = summarize_events(data.get("events", []))
            attachments = data.get("attachments") or data.get("Attachments") or []
        else:
            logger.warning(
                f"Could not fetch ApprovalMax details for approved bill {request_id}; "
                "proceeding with webhook timestamp and cached metadata."
            )
            decision_date = format_iso_timestamp(fallback_ts)
            doc_name = existing_meta["doc_name"]
            friendly_name = existing_meta["vendor_name"]
            description = existing_meta["description"]
            events_summary = "Bill Approved"
            attachments = []

        update_payload: dict[str, Any] = {
            "requestStatus": "Approved",
            "decisionDate": decision_date,
            "comments": "Passed",
        }
        if events_summary:
            update_payload["events"] = events_summary

        # Append native ApprovalMax Audit Report PDF to the bill's Drive bundle if present
        if attachments:
            self._try_append_audit_report_to_drive(
                company_id=company_id,
                request_id=request_id,
                doc_name=doc_name,
                friendly_name=friendly_name,
                attachments=attachments,
                token=bearer,
            )

        # Two-way Payment Tracker sync + FDN backfill (checks both stored URA FDN and doc_name)
        backfill = self.reconciliation.reconcile_approved_bill_to_tracker(
            doc_name=doc_name,
            decision_date=decision_date,
            description=description,
            ura_number=existing_meta["ura_number"],
        )
        update_payload.update(backfill)

        self.sheets.update_bill_row_by_request_id(request_id, update_payload)
        self._update_bill_status_db(
            request_id=request_id,
            status="Approved",
            decision_date=decision_date,
            events_summary=events_summary,
            ura_number=backfill.get("uraNumber"),
        )
        return update_payload

    def handle_bill_rejected(
        self,
        company_id: str,
        request_id: str,
        request_type: str,
        timestamp: str = "",
        token: str | None = None,
    ) -> dict[str, Any]:
        """Orchestrate rejection status sync to Bill Reviews and database."""
        bearer = token or self.approvalmax.get_access_token()
        decision_date = format_iso_timestamp(
            timestamp or datetime.now(timezone.utc).isoformat()
        )
        events_summary = "Bill Rejected"

        data = self.approvalmax.get_request_details(
            company_id=company_id,
            request_id=request_id,
            request_type=request_type,
            token=bearer,
        )
        if data:
            decision_date = format_iso_timestamp(
                data.get("decisionDate") or timestamp or datetime.now(timezone.utc).isoformat()
            )
            events_summary = summarize_events(data.get("events", [])) or events_summary

        update_payload = {
            "requestStatus": "Rejected",
            "decisionDate": decision_date,
            "events": events_summary,
        }
        self.sheets.update_bill_row_by_request_id(request_id, update_payload)
        self._update_bill_status_db(
            request_id=request_id,
            status="Rejected",
            decision_date=decision_date,
            events_summary=events_summary,
        )
        return update_payload

    def process_webhook(self, payload: dict[str, Any]) -> str:
        """Entrypoint for validated ApprovalMax webhook payloads."""
        if not payload:
            return "No payload"

        parsed = ApprovalMaxWebhookPayload.model_validate(payload)
        if not parsed.Events:
            return "No events"

        event_record_id = self._record_webhook_received(payload, parsed)
        if event_record_id == -1:
            logger.info("Duplicate ApprovalMax webhook skipped via idempotency check.")
            return "Duplicate skipped"

        try:
            actionable_events = [
                (item, classify_approvalmax_event(item.EventType, item.EventSubType))
                for item in parsed.Events
                if item.RequestId and item.CompanyId
            ]
            has_lifecycle_event = any(cat != "unknown" for _, cat in actionable_events)
            token = self.approvalmax.get_access_token() if has_lifecycle_event else None

            for item, category in actionable_events:
                assert item.RequestId is not None and item.CompanyId is not None
                set_correlation_id(f"am-{item.RequestId[:8]}")
                if category == "unknown":
                    logger.info(
                        f"Ignoring unrecognized ApprovalMax event '{item.EventType}' "
                        f"(sub='{item.EventSubType}') for {item.RequestId}."
                    )
                    continue

                logger.info(
                    f"Dispatching ApprovalMax event '{item.EventType}' "
                    f"(sub='{item.EventSubType}') -> {category.upper()} for {item.RequestId}"
                )
                if category == "submitted":
                    self.handle_bill_submitted(
                        item.CompanyId,
                        item.RequestId,
                        item.RequestType,
                        item.TimeStamp,
                        token,
                    )
                elif category == "approved":
                    self.handle_bill_approved(
                        item.CompanyId,
                        item.RequestId,
                        item.RequestType,
                        item.TimeStamp,
                        token,
                    )
                elif category == "rejected":
                    self.handle_bill_rejected(
                        item.CompanyId,
                        item.RequestId,
                        item.RequestType,
                        item.TimeStamp,
                        token,
                    )

            final_status = "processed" if has_lifecycle_event else "ignored"
            self._mark_webhook_status(event_record_id, final_status)
            return "Done" if has_lifecycle_event else "Ignored"
        except Exception as exc:
            logger.error(f"Error processing ApprovalMax webhook: {exc}", exc_info=True)
            self._mark_webhook_status(event_record_id, "failed", str(exc))
            raise

    def _try_append_audit_report_to_drive(
        self,
        *,
        company_id: str,
        request_id: str,
        doc_name: str,
        friendly_name: str,
        attachments: list[Any],
        token: str,
    ) -> None:
        """If an Audit Report PDF attachment exists on an approved bill, append it to the Drive PDF."""
        audit_candidates = [
            BillAttachmentSchema.from_api_dict(a)
            for a in attachments
            if isinstance(a, dict)
            and "audit" in str(a.get("fileName") or a.get("FileName") or "").lower()
        ]
        if not audit_candidates:
            return

        audit_att = audit_candidates[-1]
        if not audit_att.attachment_id:
            return

        work_dir = os.path.join(self.settings.DOWNLOADS_DIR, f"audit_{request_id}")
        try:
            folder_name = build_bill_folder_name(doc_name, friendly_name, request_id)
            folder_id, _ = self.drive.find_folder(folder_name)
            if not folder_id:
                return

            existing_file = self.drive.find_file_in_folder(folder_id)
            if not existing_file or not existing_file.get("id"):
                return

            os.makedirs(work_dir, exist_ok=True)
            base_pdf_path = os.path.join(work_dir, "existing_combined.pdf")
            self.drive.download_file(existing_file["id"], base_pdf_path)

            audit_pdf_path = self.approvalmax.download_attachment(
                company_id=company_id,
                request_id=request_id,
                attachment_id=audit_att.attachment_id,
                file_name=audit_att.file_name,
                dest_dir=work_dir,
                token=token,
            )
            if not audit_pdf_path:
                return

            updated_pdf_path = os.path.join(work_dir, "updated_with_audit.pdf")
            append_pdf(base_pdf_path, audit_pdf_path, updated_pdf_path)
            self.drive.update_file(existing_file["id"], updated_pdf_path)
        except Exception as exc:
            logger.warning(f"Audit report PDF append skipped for {request_id}: {exc}")
        finally:
            if os.path.exists(work_dir):
                shutil.rmtree(work_dir, ignore_errors=True)

    @staticmethod
    def _record_webhook_received(
        raw_payload: dict[str, Any],
        parsed: ApprovalMaxWebhookPayload,
    ) -> int | None:
        payload_str = json.dumps(raw_payload, sort_keys=True, default=str)
        digest = hashlib.sha256(payload_str.encode("utf-8")).hexdigest()[:32]
        first = parsed.Events[0]
        idem_key = f"approvalmax:{first.EventType}:{first.RequestId}:{first.TimeStamp}:{digest}"

        try:
            with session_scope() as session:
                existing = session.scalar(
                    select(WebhookEventRecord).where(
                        WebhookEventRecord.idempotency_key == idem_key
                    )
                )
                if existing is not None and existing.status in ("processed", "ignored"):
                    return -1
                if existing is not None:
                    existing.status = "processing"
                    return existing.id

                rec = WebhookEventRecord(
                    source="approvalmax",
                    idempotency_key=idem_key,
                    event_type=first.EventType,
                    event_subtype=first.EventSubType,
                    entity_id=first.RequestId,
                    status="processing",
                    payload_json=payload_str,
                )
                session.add(rec)
                session.flush()
                return rec.id
        except Exception as exc:
            logger.debug(f"Skipping DB webhook event write: {exc}")
            return None

    @staticmethod
    def _mark_webhook_status(
        record_id: int | None,
        status: str,
        error_message: str | None = None,
    ) -> None:
        if not record_id or record_id < 0:
            return
        try:
            with session_scope() as session:
                rec = session.get(WebhookEventRecord, record_id)
                if rec is not None:
                    rec.status = status
                    rec.error_message = error_message
                    if status in ("processed", "ignored"):
                        rec.processed_at = datetime.now(timezone.utc)
        except Exception as exc:
            logger.debug(f"Skipping DB webhook status update: {exc}", exc_info=True)

    @staticmethod
    def _upsert_bill_db(
        *,
        request_id: str,
        company_id: str,
        request_type: str,
        row_schema: SheetBillRowSchema,
        author_id: str | None,
        requires_director_approval: bool,
        policy_version: str,
        drive_folder_id: str | None,
        drive_folder_link: str | None,
        drive_file_id: str | None,
        drive_file_link: str | None,
        sheets_row_index: int | None,
        raw_data: dict[str, Any],
    ) -> None:
        try:
            with session_scope() as session:
                record = session.scalar(
                    select(BillRecord).where(BillRecord.request_id == request_id)
                )
                total_val = clean_numerical_value(row_schema.total)
                raw_json = json.dumps(raw_data, default=str)
                if record is None:
                    session.add(
                        BillRecord(
                            request_id=request_id,
                            company_id=company_id,
                            request_type=request_type,
                            request_status=row_schema.request_status,
                            document_number=row_schema.document_name,
                            ura_number=row_schema.ura_number,
                            vendor_name=row_schema.friendly_name,
                            currency_code=row_schema.currency_code,
                            exchange_rate=row_schema.exchange_rate,
                            total_amount=total_val,
                            bill_date=row_schema.date,
                            submitted_at=row_schema.created_at,
                            modified_at=row_schema.modified_at,
                            decision_date=row_schema.decision_date,
                            author_id=author_id,
                            author_full_name=row_schema.author_full_name,
                            description=row_schema.description,
                            additional_information=row_schema.additional_information,
                            events_summary=row_schema.events,
                            ai_decision=row_schema.ai_decision,
                            amount_match=row_schema.amount_match,
                            requires_director_approval=requires_director_approval,
                            policy_version=policy_version,
                            ai_review_summary=row_schema.ai_review,
                            drive_folder_id=drive_folder_id,
                            drive_folder_link=drive_folder_link,
                            drive_file_id=drive_file_id,
                            drive_file_link=drive_file_link,
                            sheets_row_index=sheets_row_index,
                            raw_payload_json=raw_json,
                        )
                    )
                else:
                    record.request_status = row_schema.request_status
                    record.document_number = row_schema.document_name or record.document_number
                    record.ura_number = row_schema.ura_number or record.ura_number
                    record.vendor_name = row_schema.friendly_name or record.vendor_name
                    record.total_amount = total_val
                    record.ai_decision = row_schema.ai_decision
                    record.amount_match = row_schema.amount_match
                    record.requires_director_approval = requires_director_approval
                    record.policy_version = policy_version
                    record.ai_review_summary = row_schema.ai_review
                    record.drive_folder_id = drive_folder_id or record.drive_folder_id
                    record.drive_folder_link = drive_folder_link or record.drive_folder_link
                    record.drive_file_id = drive_file_id or record.drive_file_id
                    record.drive_file_link = drive_file_link or record.drive_file_link
                    record.sheets_row_index = sheets_row_index or record.sheets_row_index
                    record.raw_payload_json = raw_json
        except Exception as exc:
            logger.debug(f"Skipping DB bill persistence: {exc}")

    @staticmethod
    def _get_bill_reconciliation_meta_db(request_id: str) -> dict[str, str]:
        meta = {"doc_name": "", "ura_number": "", "vendor_name": "", "description": ""}
        try:
            with session_scope() as session:
                record = session.scalar(
                    select(BillRecord).where(BillRecord.request_id == request_id)
                )
                if record is not None:
                    meta["doc_name"] = str(record.document_number or "").strip()
                    meta["ura_number"] = str(record.ura_number or "").strip()
                    meta["vendor_name"] = str(record.vendor_name or "").strip()
                    meta["description"] = str(record.description or "").strip()
        except Exception as exc:
            logger.debug(f"Skipping DB bill metadata lookup: {exc}")
        return meta

    @staticmethod
    def _update_bill_status_db(
        *,
        request_id: str,
        status: str,
        decision_date: str,
        events_summary: str = "",
        ura_number: str | None = None,
    ) -> None:
        try:
            with session_scope() as session:
                record = session.scalar(
                    select(BillRecord).where(BillRecord.request_id == request_id)
                )
                if record is not None:
                    record.request_status = status
                    record.decision_date = decision_date
                    if events_summary:
                        record.events_summary = events_summary
                    if ura_number:
                        record.ura_number = ura_number
        except Exception as exc:
            logger.debug(f"Skipping DB bill status update: {exc}")


def process_approvalmax_webhook(payload: dict[str, Any]) -> str:
    """Background task function for ApprovalMax webhook processing."""
    return BillLifecycleWorkflow().process_webhook(payload)
