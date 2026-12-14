"""Nylas fiscal email ingestion, URA e-invoice extraction, and reconciliation workflow."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import select

from app.compliance.extractor import FiscalInvoiceExtractor
from app.compliance.policy import CompliancePolicy, load_policy
from app.compliance.rules import has_fiscal_document_indicator
from app.core.config import Settings, get_settings
from app.core.logging import get_logger, set_correlation_id
from app.integrations.google_sheets import GoogleSheetsClient
from app.integrations.nylas import NylasClient
from app.models.database import session_scope
from app.models.invoices import PaymentTrackerRowSchema
from app.models.webhook_events import WebhookEventRecord
from app.workflows.reconciliation import ReconciliationWorkflow

logger = get_logger("workflows.fiscal_email")


class FiscalEmailWorkflow:
    """Orchestrates incoming Nylas email inspection, PDF extraction, and Payment Tracker sync."""

    def __init__(
        self,
        settings: Settings | None = None,
        nylas_client: NylasClient | None = None,
        sheets_client: GoogleSheetsClient | None = None,
        invoice_extractor: FiscalInvoiceExtractor | None = None,
        reconciliation_workflow: ReconciliationWorkflow | None = None,
        policy: CompliancePolicy | None = None,
    ) -> None:
        self.settings = settings or get_settings()
        self.nylas = nylas_client or NylasClient(self.settings)
        self.sheets = sheets_client or GoogleSheetsClient(self.settings)
        self.extractor = invoice_extractor or FiscalInvoiceExtractor(self.settings)
        self.reconciliation = reconciliation_workflow or ReconciliationWorkflow(
            settings=self.settings,
            sheets_client=self.sheets,
        )
        self.policy = policy or load_policy(
            self.settings.COMPLIANCE_POLICY_VERSION or None,
            policies_dir=self.settings.COMPLIANCE_POLICY_DIR,
        )

    def process_message(
        self,
        grant_id: str,
        message_id: str,
    ) -> list[PaymentTrackerRowSchema]:
        """Inspect an individual Nylas email message and process any attached fiscal documents."""
        set_correlation_id(f"nylas-{message_id[:8]}")
        logger.info(f"Inspecting Nylas message {message_id} (grant={grant_id})...")

        msg = self.nylas.get_message_details(grant_id, message_id)
        if not msg:
            logger.warning(f"Could not retrieve Nylas message details for {message_id}.")
            return []

        subject = str(msg.get("subject") or "")
        body = str(msg.get("body") or "")
        snippet = str(msg.get("snippet") or "")
        date_ts = msg.get("date_timestamp")
        attachments = msg.get("attachments") or []

        if date_ts:
            try:
                email_date_str = datetime.fromtimestamp(int(date_ts), timezone.utc).strftime(
                    "%Y-%m-%d"
                )
            except Exception:
                email_date_str = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        else:
            email_date_str = datetime.now(timezone.utc).strftime("%Y-%m-%d")

        attachment_names = " ".join(
            str(a.get("filename") or "") for a in attachments if isinstance(a, dict)
        )
        full_search_text = f"Subject: {subject}\nSnippet: {snippet}\n\n{body}\n{attachment_names}"

        if not has_fiscal_document_indicator(full_search_text, policy=self.policy):
            logger.info(f"No URA/Fiscal Document keyword detected in message {message_id}. Skipping.")
            return []

        if not attachments:
            logger.warning(f"Fiscal keyword matched in {message_id}, but message has no attachments.")
            return []

        dest_dir = os.path.join(self.settings.DOWNLOADS_DIR, f"email_{message_id[:8]}")
        os.makedirs(dest_dir, exist_ok=True)
        processed_rows: list[PaymentTrackerRowSchema] = []

        try:
            downloaded: list[tuple[str, str]] = []
            for att in attachments:
                if not isinstance(att, dict):
                    continue
                att_id = att.get("id")
                filename = str(att.get("filename") or "invoice.pdf")
                if not att_id:
                    continue

                dl_path = self.nylas.download_attachment(
                    grant_id=grant_id,
                    attachment_id=str(att_id),
                    message_id=message_id,
                    filename=filename,
                    dest_dir=dest_dir,
                )
                if dl_path and os.path.exists(dl_path):
                    downloaded.append((dl_path, filename))

            if not downloaded:
                logger.warning(f"No attachments could be downloaded for message {message_id}.")
                return []

            for file_path, orig_filename in downloaded:
                extracted = self.extractor.extract(
                    pdf_path=file_path,
                    email_body=snippet or subject,
                    email_date=email_date_str,
                )
                tracker_row = self.reconciliation.reconcile_fiscal_invoice_to_tracker(
                    extracted=extracted,
                    default_date=email_date_str,
                    nylas_message_id=message_id,
                    nylas_grant_id=grant_id,
                    attachment_filename=orig_filename,
                )
                processed_rows.append(tracker_row)

            return processed_rows
        finally:
            if os.path.exists(dest_dir):
                shutil.rmtree(dest_dir, ignore_errors=True)

    def process_webhook(self, payload: dict[str, Any]) -> None:
        """Entrypoint for validated Nylas v3 webhook payloads."""
        if not payload:
            logger.warning("Received empty Nylas webhook payload.")
            return

        event_type = str(payload.get("type") or "")
        if event_type and event_type not in ("message.created", "message.updated"):
            logger.info(f"Ignoring non-message Nylas event type '{event_type}'.")
            return

        targets = self._extract_message_targets(payload)
        if not targets:
            logger.warning("No (grant_id, message_id) pairs found in Nylas webhook payload.")
            return

        event_record_id = self._record_webhook_received(payload, event_type, targets[0][1])
        if event_record_id == -1:
            logger.info("Duplicate Nylas webhook skipped via idempotency check.")
            return

        try:
            for grant_id, message_id in targets:
                self.process_message(grant_id, message_id)
            self._mark_webhook_status(event_record_id, "processed")
        except Exception as exc:
            logger.error(f"Error processing Nylas webhook: {exc}", exc_info=True)
            self._mark_webhook_status(event_record_id, "failed", str(exc))
            raise

    @staticmethod
    def _extract_message_targets(payload: dict[str, Any]) -> list[tuple[str, str]]:
        data = payload.get("data")
        targets: list[tuple[str, str]] = []
        if isinstance(data, dict):
            obj = data.get("object") if isinstance(data.get("object"), dict) else {}
            grant_id = obj.get("grant_id") or data.get("grant_id")
            message_id = obj.get("id") or data.get("id")
            if grant_id and message_id:
                targets.append((str(grant_id), str(message_id)))
        elif isinstance(data, list):
            for item in data:
                if not isinstance(item, dict):
                    continue
                obj = item.get("object") if isinstance(item.get("object"), dict) else {}
                grant_id = item.get("grant_id") or obj.get("grant_id")
                message_id = item.get("id") or obj.get("id")
                if grant_id and message_id:
                    targets.append((str(grant_id), str(message_id)))
        return targets

    @staticmethod
    def _record_webhook_received(
        raw_payload: dict[str, Any],
        event_type: str,
        entity_id: str,
    ) -> int | None:
        payload_str = json.dumps(raw_payload, sort_keys=True, default=str)
        cloud_event_id = raw_payload.get("id")
        digest = cloud_event_id or hashlib.sha256(payload_str.encode("utf-8")).hexdigest()[:32]
        idem_key = f"nylas:{event_type or 'message'}:{entity_id}:{digest}"

        try:
            with session_scope() as session:
                existing = session.scalar(
                    select(WebhookEventRecord).where(
                        WebhookEventRecord.idempotency_key == idem_key
                    )
                )
                if existing is not None and existing.status == "processed":
                    return -1
                if existing is not None:
                    existing.status = "processing"
                    return existing.id

                rec = WebhookEventRecord(
                    source="nylas",
                    idempotency_key=idem_key,
                    event_type=event_type or "message.created",
                    entity_id=entity_id,
                    status="processing",
                    payload_json=payload_str,
                )
                session.add(rec)
                session.flush()
                return rec.id
        except Exception as exc:
            logger.debug(f"Skipping DB Nylas webhook event write: {exc}")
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
                    if status == "processed":
                        rec.processed_at = datetime.now(timezone.utc)
        except Exception:
            pass


def process_nylas_webhook(payload: dict[str, Any]) -> None:
    """Background task function for Nylas webhook processing."""
    FiscalEmailWorkflow().process_webhook(payload)
