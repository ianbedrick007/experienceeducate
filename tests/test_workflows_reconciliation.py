"""Golden-fixture tests for app/workflows/ orchestration, two-way reconciliation, and SQLAlchemy models."""

from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock

import pypdf
from sqlalchemy import select

from app.core.config import Settings
from app.models.bills import BillRecord
from app.models.database import init_db, session_scope
from app.models.invoices import FiscalInvoiceRecord
from app.models.webhook_events import WebhookEventRecord
from app.workflows.bill_lifecycle import (
    BillLifecycleWorkflow,
    classify_approvalmax_event,
)
from app.workflows.fiscal_email import FiscalEmailWorkflow
from app.workflows.reconciliation import ReconciliationWorkflow

FIXTURES_DIR = Path(__file__).resolve().parent / "fixtures"


def _load_fixture(name: str) -> dict:
    with open(FIXTURES_DIR / name, "r", encoding="utf-8") as handle:
        return json.load(handle)


class TestWorkflowsAndReconciliation(unittest.TestCase):
    """Verify end-to-end workflow orchestration, idempotency, DB persistence, and two-way Sheets sync."""

    def setUp(self) -> None:
        self.tmp_dir = tempfile.TemporaryDirectory()
        self.db_path = os.path.join(self.tmp_dir.name, "test_finance.db")
        self.db_url = f"sqlite:///{Path(self.db_path).as_posix()}"
        init_db(self.db_url)

        self.settings = Settings(
            APP_ENV="test",
            DATABASE_URL=self.db_url,
            DOWNLOADS_DIR=os.path.join(self.tmp_dir.name, "downloads"),
            ENABLE_CSV_LOG=False,
            OPENROUTER_API_KEY="test-key",
        )

    def tearDown(self) -> None:
        from app.models.database import configure_database

        configure_database("sqlite:///:memory:")
        self.tmp_dir.cleanup()

    def _write_dummy_pdf(self, path: str) -> str:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        writer = pypdf.PdfWriter()
        writer.add_blank_page(width=200, height=200)
        with open(path, "wb") as handle:
            writer.write(handle)
        return path

    def test_event_classification_order_prevents_approval_rejected_bug(self) -> None:
        self.assertEqual(classify_approvalmax_event("Submitted for approval", "SubmittedByRequester"), "submitted")
        self.assertEqual(classify_approvalmax_event("ApprovalDecisionMade", "Approved"), "approved")
        self.assertEqual(classify_approvalmax_event("ApprovalRejected", "Rejected"), "rejected")
        self.assertEqual(classify_approvalmax_event("ApprovalRejected", ""), "rejected")
        self.assertEqual(classify_approvalmax_event("Cancelled", ""), "rejected")

    def test_bill_lifecycle_submitted_approved_and_idempotency(self) -> None:
        submitted_webhook = _load_fixture("approvalmax_submitted_webhook.json")
        approved_webhook = _load_fixture("approvalmax_approved_webhook.json")
        rejected_webhook = _load_fixture("approvalmax_rejected_webhook.json")
        golden_bill = _load_fixture("bill_compliant_pass.json")

        mock_am = MagicMock()
        mock_am.get_access_token.return_value = "am_bearer_token"
        mock_am.get_request_details.return_value = golden_bill["bill_data"]
        mock_am.get_author_info.return_value = {
            "author_id": "a3f1c134",
            "author_name": "Sarah Namukasa",
        }

        def _fake_download(company_id, request_id, attachment_id, file_name, dest_dir, token=None):
            del company_id, request_id, attachment_id, token
            return self._write_dummy_pdf(os.path.join(dest_dir, file_name))

        mock_am.download_attachment.side_effect = _fake_download

        mock_drive = MagicMock()
        mock_drive.create_or_get_folder.return_value = (
            "folder_101",
            "https://drive.google.com/drive/folders/folder_101",
        )
        mock_drive.upload_file.return_value = (
            "file_101",
            "https://drive.google.com/file/d/file_101/view",
        )
        mock_drive.find_folder.return_value = (None, None)

        mock_sheets = MagicMock()
        mock_sheets.append_bill_row.return_value = 42

        mock_reviewer = MagicMock()
        mock_reviewer.review_bill.return_value = {
            "policy_version": "uganda_v1",
            "overall_status": "PASS",
            "amount_match": True,
            "requires_director_approval": False,
            "summary": "Compliant",
            "summary_formatted": "[PASS] Amount Match: YES | Director Approval: NO\nCompliant",
            "raw_result": {
                "extracted_invoice": {"ura_reference": "FDN-2026-009911"}
            },
        }

        workflow = BillLifecycleWorkflow(
            settings=self.settings,
            approvalmax_client=mock_am,
            drive_client=mock_drive,
            sheets_client=mock_sheets,
            compliance_reviewer=mock_reviewer,
        )

        # 1. Process Submitted webhook
        status_first = workflow.process_webhook(submitted_webhook)
        self.assertEqual(status_first, "Done")
        mock_sheets.append_bill_row.assert_called_once()
        sheet_payload = mock_sheets.append_bill_row.call_args[0][0]
        self.assertEqual(sheet_payload["requestId"], "f473099f-2b0a-40c5-833f-7b6e1e366a7f")
        self.assertEqual(sheet_payload["uraNumber"], "FDN-2026-009911")
        self.assertEqual(sheet_payload["aiDecision"], "PASS")
        self.assertEqual(sheet_payload["comments"], "Passed")
        self.assertEqual(sheet_payload["authorFullName"], "Sarah Namukasa")
        self.assertIn("Folder: https://drive.google.com", sheet_payload["driveLinks"])
        self.assertIn("File: https://drive.google.com", sheet_payload["driveLinks"])

        # 2. Duplicate delivery is idempotently skipped
        status_dup = workflow.process_webhook(submitted_webhook)
        self.assertEqual(status_dup, "Duplicate skipped")
        self.assertEqual(mock_sheets.append_bill_row.call_count, 1)

        # Verify BillRecord & WebhookEventRecord in SQLAlchemy DB
        with session_scope() as session:
            bill_rec = session.scalar(
                select(BillRecord).where(
                    BillRecord.request_id == "f473099f-2b0a-40c5-833f-7b6e1e366a7f"
                )
            )
            self.assertIsNotNone(bill_rec)
            assert bill_rec is not None
            self.assertEqual(bill_rec.ai_decision, "PASS")
            self.assertEqual(bill_rec.ura_number, "FDN-2026-009911")
            self.assertEqual(bill_rec.sheets_row_index, 42)

            wh_rec = session.scalar(select(WebhookEventRecord))
            self.assertIsNotNone(wh_rec)
            assert wh_rec is not None
            self.assertEqual(wh_rec.status, "processed")

        # 3. Process Approved webhook -> two-way sync with Payment Tracker + FDN backfill
        approved_details = dict(golden_bill["bill_data"])
        approved_details["decisionDate"] = "2026-09-12T14:30:00+00:00"
        mock_am.get_request_details.return_value = approved_details
        mock_sheets.find_payment_tracker_by_invoice.return_value = {
            "rowIndex": 7,
            "invoiceNumber": "FDN-OFFICIAL-9911",
            "requestDetails": "",
        }

        workflow.process_webhook(approved_webhook)
        mock_sheets.update_payment_tracker_row.assert_called_once_with(
            7,
            {
                "dateApprovedByFinance": "2026-09-12 14:30:00",
                "requestDetails": "Stationery and printing supplies for Jinja regional office",
            },
        )
        mock_sheets.update_bill_row_by_request_id.assert_called_once()
        updated_req_id, update_fields = mock_sheets.update_bill_row_by_request_id.call_args[0]
        self.assertEqual(updated_req_id, "f473099f-2b0a-40c5-833f-7b6e1e366a7f")
        self.assertEqual(update_fields["requestStatus"], "Approved")
        self.assertEqual(update_fields["comments"], "Passed")
        self.assertEqual(update_fields["uraNumber"], "FDN-OFFICIAL-9911")

        # 4. Process ApprovalRejected webhook -> status must be Rejected
        mock_sheets.update_bill_row_by_request_id.reset_mock()
        workflow.process_webhook(rejected_webhook)
        rej_req_id, rej_fields = mock_sheets.update_bill_row_by_request_id.call_args[0]
        self.assertEqual(rej_req_id, "99887766-2b0a-40c5-833f-7b6e1e366a7f")
        self.assertEqual(rej_fields["requestStatus"], "Rejected")

    def test_fiscal_email_workflow_and_two_way_reconciliation(self) -> None:
        nylas_webhook = _load_fixture("nylas_message_created_webhook.json")
        nylas_msg = _load_fixture("nylas_fiscal_message.json")

        mock_nylas = MagicMock()
        mock_nylas.get_message_details.return_value = nylas_msg
        mock_nylas.download_attachment.side_effect = (
            lambda grant_id, attachment_id, message_id, filename, dest_dir: self._write_dummy_pdf(
                os.path.join(dest_dir, filename)
            )
        )

        mock_extractor = MagicMock()
        mock_extractor.extract.return_value = {
            "fiscal_document_number": "FDN-2026-009911",
            "trade_name": "Kampala Stationers Ltd",
            "gross_amount": 850000.0,
            "invoice_date": "2026-09-05",
            "confidence_notes": "High confidence",
        }

        mock_sheets = MagicMock()
        mock_sheets.find_bill_by_ura_or_doc.return_value = {
            "requestId": "f473099f-2b0a-40c5-833f-7b6e1e366a7f",
            "documentName": "INV-2026-101",
            "uraNumber": "INV-2026-101",  # fallback placeholder before email arrived
            "description": "<p>Stationery and printing supplies for Jinja regional office</p>",
            "requestStatus": "Approved",
            "decisionDate": "2026-09-12T14:30:00+00:00",
        }
        mock_sheets.find_payment_tracker_by_invoice.return_value = None
        mock_sheets.append_payment_tracker_row.return_value = 15

        recon = ReconciliationWorkflow(settings=self.settings, sheets_client=mock_sheets)
        email_wf = FiscalEmailWorkflow(
            settings=self.settings,
            nylas_client=mock_nylas,
            sheets_client=mock_sheets,
            invoice_extractor=mock_extractor,
            reconciliation_workflow=recon,
        )

        email_wf.process_webhook(nylas_webhook)

        # Verify Bill Reviews received backfilled official URA FDN
        mock_sheets.update_bill_row_by_request_id.assert_called_once_with(
            "f473099f-2b0a-40c5-833f-7b6e1e366a7f",
            {
                "uraNumber": "FDN-2026-009911",
                "fiscalDocumentNumber": "FDN-2026-009911",
            },
        )

        # Verify Payment Tracker row appended with matched approval details
        mock_sheets.append_payment_tracker_row.assert_called_once()
        tracker_dict = mock_sheets.append_payment_tracker_row.call_args[0][0]
        self.assertEqual(tracker_dict["invoiceNumber"], "FDN-2026-009911")
        self.assertEqual(tracker_dict["payee"], "Kampala Stationers Ltd")
        self.assertEqual(tracker_dict["amount"], 850000.0)
        self.assertEqual(tracker_dict["date"], "2026-09-05")
        self.assertEqual(
            tracker_dict["requestDetails"],
            "Stationery and printing supplies for Jinja regional office",
        )
        self.assertEqual(tracker_dict["dateApprovedByFinance"], "2026-09-12 14:30:00")

        # Verify FiscalInvoiceRecord persisted in SQLAlchemy DB
        with session_scope() as session:
            inv_rec = session.scalar(
                select(FiscalInvoiceRecord).where(
                    FiscalInvoiceRecord.fiscal_document_number == "FDN-2026-009911"
                )
            )
            self.assertIsNotNone(inv_rec)
            assert inv_rec is not None
            self.assertEqual(
                inv_rec.matched_bill_request_id, "f473099f-2b0a-40c5-833f-7b6e1e366a7f"
            )
            self.assertEqual(inv_rec.tracker_row_index, 15)


if __name__ == "__main__":
    unittest.main()
