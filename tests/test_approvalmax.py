"""Dedicated unit tests for ApprovalMax integration client and bill lifecycle handlers."""

from __future__ import annotations

import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

import pypdf
from sqlalchemy import select

from app.core.config import Settings
from app.integrations.approvalmax import (
    ApprovalMaxClient,
    reset_token_cache,
    update_token_cache,
)
from app.models.bills import BillRecord
from app.models.database import configure_database, init_db, session_scope
from app.models.invoices import FiscalInvoiceRecord
from app.models.oauth_tokens import OAuthTokenRecord
from app.models.webhook_events import WebhookEventRecord
from app.workflows.bill_lifecycle import (
    BillLifecycleWorkflow,
    classify_approvalmax_event,
)


class TestApprovalMaxClient(unittest.TestCase):
    """Unit tests for app/integrations/approvalmax.py (OAuth2, endpoints, author info, attachments)."""

    def setUp(self) -> None:
        reset_token_cache()
        self.tmp_dir = tempfile.TemporaryDirectory()
        self.db_url = f"sqlite:///{(Path(self.tmp_dir.name) / 'am_test.db').as_posix()}"
        init_db(self.db_url)

        self.settings = Settings(
            APP_ENV="test",
            DATABASE_URL=self.db_url,
            APPROVALMAX_CLIENT_ID="client_abc",
            APPROVALMAX_CLIENT_SECRET="secret_xyz",
            APPROVALMAX_REDIRECT_URI="https://app.example.com/callback",
            INITIAL_ACCESS_TOKEN="",
            INITIAL_REFRESH_TOKEN="",
        )
        self.client = ApprovalMaxClient(self.settings)

    def tearDown(self) -> None:
        reset_token_cache()
        configure_database("sqlite:///:memory:")
        self.tmp_dir.cleanup()

    def test_build_authorize_url_with_and_without_state(self) -> None:
        url_no_state = self.client.build_authorize_url()
        self.assertIn("client_id=client_abc", url_no_state)
        self.assertIn("response_type=code", url_no_state)
        self.assertNotIn("state=", url_no_state)

        url_with_state = self.client.build_authorize_url(state="csrf_9988")
        self.assertIn("state=csrf_9988", url_with_state)

    @patch("app.integrations.approvalmax.requests.post")
    def test_exchange_authorization_code_persists_db_and_cache(self, mock_post: MagicMock) -> None:
        ok_resp = MagicMock(status_code=200)
        ok_resp.json.return_value = {
            "access_token": "fresh_access_111",
            "refresh_token": "fresh_refresh_222",
            "expires_in": 3600,
            "token_type": "Bearer",
        }
        mock_post.return_value = ok_resp

        payload = self.client.exchange_authorization_code("auth_code_555", persist_env=False)
        self.assertEqual(payload.access_token, "fresh_access_111")
        self.assertEqual(payload.refresh_token, "fresh_refresh_222")

        # Subsequent get_access_token returns cached token with zero HTTP calls
        mock_post.reset_mock()
        self.assertEqual(self.client.get_access_token(persist_env=False), "fresh_access_111")
        mock_post.assert_not_called()

        # Persisted in SQLAlchemy oauth_tokens table
        with session_scope() as session:
            rec = session.scalar(
                select(OAuthTokenRecord).where(OAuthTokenRecord.provider == "approvalmax")
            )
            self.assertIsNotNone(rec)
            assert rec is not None
            self.assertEqual(rec.access_token, "fresh_access_111")
            self.assertEqual(rec.refresh_token, "fresh_refresh_222")

        # Non-200 raises RuntimeError
        err_resp = MagicMock(status_code=400, text="invalid_grant")
        mock_post.return_value = err_resp
        with self.assertRaises(RuntimeError):
            self.client.exchange_authorization_code("expired_code", persist_env=False)

    @patch("app.integrations.approvalmax.requests.post")
    def test_get_access_token_refresh_and_fallback_paths(self, mock_post: MagicMock) -> None:
        # 1. No tokens anywhere -> raises RuntimeError
        with self.assertRaises(RuntimeError):
            self.client.get_access_token(persist_env=False)

        # 2. Expired token in cache + valid refresh token -> calls refresh_token grant
        update_token_cache("old_access", "valid_refresh", expires_in=60)
        # Force expiry
        from app.integrations.approvalmax import _TOKEN_CACHE

        _TOKEN_CACHE["expires_at"] = time.time() - 10

        refresh_resp = MagicMock(status_code=200)
        refresh_resp.json.return_value = {
            "access_token": "rotated_access_333",
            "refresh_token": "rotated_refresh_444",
            "expires_in": 3600,
        }
        mock_post.return_value = refresh_resp

        token = self.client.get_access_token(persist_env=False)
        self.assertEqual(token, "rotated_access_333")
        mock_post.assert_called_once()
        self.assertEqual(mock_post.call_args.kwargs["data"]["grant_type"], "refresh_token")

        # 3. Refresh failure falls back to cached access token when available
        _TOKEN_CACHE["expires_at"] = time.time() - 10
        mock_post.return_value = MagicMock(status_code=503, text="Service Unavailable")
        fallback_tok = self.client.get_access_token(persist_env=False)
        self.assertEqual(fallback_tok, "rotated_access_333")

    def test_resolve_document_endpoint_all_request_types(self) -> None:
        cases = {
            "QBooksBill": "qbooks/bills",
            "QBooksPurchaseOrder": "qbooks/purchase-orders",
            "QBooksExpense": "qbooks/expenses",
            "StandaloneDocument": "standalone/documents",
            "XeroBill": "xero/bills",
            "XeroPurchaseOrder": "xero/purchase-orders",
            "UnmappedCustomType": "standalone/documents",
        }
        for req_type, expected_segment in cases.items():
            endpoint = self.client.resolve_document_endpoint("comp-1", "req-2", req_type)
            self.assertEqual(
                endpoint,
                f"https://public-api.approvalmax.com/api/v1/companies/comp-1/{expected_segment}/req-2",
            )

    @patch("app.integrations.approvalmax.requests.get")
    def test_get_request_details_and_author_info(self, mock_get: MagicMock) -> None:
        bill_json = {
            "documentNumber": "INV-77",
            "events": [{"eventType": "requesterSubmitted", "authorId": "user-42"}],
        }
        profile_json = {"firstName": "Grace", "lastName": "Achieng"}

        mock_get.side_effect = [
            MagicMock(status_code=200, json=lambda: bill_json),
            MagicMock(status_code=200, json=lambda: profile_json),
            MagicMock(status_code=404, text="Not Found"),
        ]

        details = self.client.get_request_details("comp-1", "req-77", "QBooksBill", token="tok")
        self.assertEqual(details, bill_json)

        # Passing bill_data avoids re-fetching bill details and only calls userProfiles
        author = self.client.get_author_info(
            "comp-1", "req-77", "QBooksBill", bill_data=bill_json, token="tok"
        )
        self.assertEqual(author, {"author_id": "user-42", "author_name": "Grace Achieng"})

        # Non-200 request details returns None
        missing = self.client.get_request_details("comp-1", "req-404", "QBooksBill", token="tok")
        self.assertIsNone(missing)

    @patch("app.integrations.approvalmax.requests.get")
    def test_download_attachment_sanitizes_filename_and_handles_failure(
        self, mock_get: MagicMock
    ) -> None:
        mock_get.return_value = MagicMock(status_code=200, content=b"%PDF-1.4 sample")
        dest_dir = os.path.join(self.tmp_dir.name, "dl")
        saved = self.client.download_attachment(
            company_id="comp-1",
            request_id="req-1",
            attachment_id="abcdef12-3456",
            file_name='Invoice:2026*01?.pdf',
            dest_dir=dest_dir,
            token="tok",
        )
        self.assertIsNotNone(saved)
        assert saved is not None
        self.assertTrue(os.path.exists(saved))
        self.assertEqual(os.path.basename(saved), "abcdef12_Invoice202601.pdf")

        mock_get.return_value = MagicMock(status_code=500, text="Server Error")
        failed = self.client.download_attachment(
            "comp-1", "req-1", "abcdef12", "bad.pdf", dest_dir, token="tok"
        )
        self.assertIsNone(failed)


class TestApprovalMaxLifecycleEdgeCases(unittest.TestCase):
    """Tests for handle_bill_approved fixes and non-defaulting unknown event routing."""

    def setUp(self) -> None:
        self.tmp_dir = tempfile.TemporaryDirectory()
        self.db_url = f"sqlite:///{(Path(self.tmp_dir.name) / 'wf_test.db').as_posix()}"
        init_db(self.db_url)
        self.settings = Settings(
            APP_ENV="test",
            DATABASE_URL=self.db_url,
            DOWNLOADS_DIR=os.path.join(self.tmp_dir.name, "downloads"),
            ENABLE_CSV_LOG=False,
        )

    def tearDown(self) -> None:
        configure_database("sqlite:///:memory:")
        self.tmp_dir.cleanup()

    @staticmethod
    def _write_pdf(path: str) -> str:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        writer = pypdf.PdfWriter()
        writer.add_blank_page(width=200, height=200)
        with open(path, "wb") as handle:
            writer.write(handle)
        return path

    def test_unknown_events_do_not_default_to_submission(self) -> None:
        for ev_type, sub_type in [
            ("CommentAdded", ""),
            ("CommentCreated", "UserComment"),
            ("StepAssigned", "ApproverAssigned"),
            ("DocumentUpdated", ""),
            ("Ping", ""),
            ("", ""),
        ]:
            self.assertEqual(
                classify_approvalmax_event(ev_type, sub_type),
                "unknown",
                f"Expected ({ev_type!r}, {sub_type!r}) to classify as 'unknown'",
            )

        mock_am = MagicMock()
        mock_sheets = MagicMock()
        workflow = BillLifecycleWorkflow(
            settings=self.settings,
            approvalmax_client=mock_am,
            drive_client=MagicMock(),
            sheets_client=mock_sheets,
            compliance_reviewer=MagicMock(),
        )

        unknown_payload = {
            "Events": [
                {
                    "EventType": "CommentAdded",
                    "EventSubType": "CommentCreated",
                    "RequestType": "QBooksBill",
                    "RequestId": "11112222-3333-4444-5555-666677778888",
                    "CompanyId": "comp-educate-ug",
                    "TimeStamp": "2026-12-14T01:00:00Z",
                }
            ]
        }
        result = workflow.process_webhook(unknown_payload)
        self.assertEqual(result, "Ignored")
        mock_am.get_access_token.assert_not_called()
        mock_am.get_request_details.assert_not_called()
        mock_sheets.append_bill_row.assert_not_called()

        with session_scope() as session:
            wh = session.scalar(select(WebhookEventRecord))
            self.assertIsNotNone(wh)
            assert wh is not None
            self.assertEqual(wh.status, "ignored")

    def test_handle_bill_approved_appends_audit_pdf_uses_cached_ura_and_handles_api_outage(
        self,
    ) -> None:
        # Seed existing submitted BillRecord (with AI-extracted URA FDN) and FiscalInvoiceRecord
        req_id = "req-approve-001"
        with session_scope() as session:
            session.add(
                BillRecord(
                    request_id=req_id,
                    company_id="comp-1",
                    request_type="QBooksBill",
                    request_status="Submitted",
                    document_number="INV-LOCAL-55",
                    ura_number="FDN-URA-889900",
                    vendor_name="Kampala Tech Supplies",
                    description="Laptops for regional mentors",
                )
            )
            session.add(
                FiscalInvoiceRecord(
                    fiscal_document_number="FDN-URA-889900",
                    trade_name="Kampala Tech Supplies",
                    gross_amount=1_500_000.0,
                    date_approved_by_finance="Pending (Submitted)",
                )
            )

        mock_am = MagicMock()
        mock_am.get_request_details.return_value = {
            "documentNumber": "INV-LOCAL-55",
            "friendlyName": "Kampala Tech Supplies",
            "description": "<p>Laptops for regional mentors</p>",
            "decisionDate": "2026-12-14T09:45:00+00:00",
            "events": [
                {"eventType": "requesterSubmitted"},
                {"eventType": "approved"},
            ],
            "attachments": [
                {"attachmentId": "att-inv-1", "fileName": "Invoice.pdf"},
                {"attachmentId": "att-aud-2", "fileName": "ApprovalMax_AuditReport.pdf"},
            ],
        }
        mock_am.download_attachment.side_effect = (
            lambda company_id, request_id, attachment_id, file_name, dest_dir, token=None: self._write_pdf(
                os.path.join(dest_dir, file_name)
            )
        )

        mock_drive = MagicMock()
        mock_drive.find_folder.return_value = ("folder-55", "https://drive/folder-55")
        mock_drive.find_file_in_folder.return_value = {"id": "combined-file-55"}
        mock_drive.download_file.side_effect = lambda file_id, dest_path: self._write_pdf(dest_path)

        mock_sheets = MagicMock()
        # Payment Tracker is keyed by the official URA FDN, NOT INV-LOCAL-55
        mock_sheets.find_payment_tracker_by_invoice.side_effect = (
            lambda key: {"rowIndex": 4, "invoiceNumber": "FDN-URA-889900", "requestDetails": ""}
            if key == "FDN-URA-889900"
            else None
        )

        workflow = BillLifecycleWorkflow(
            settings=self.settings,
            approvalmax_client=mock_am,
            drive_client=mock_drive,
            sheets_client=mock_sheets,
            compliance_reviewer=MagicMock(),
        )

        update_payload = workflow.handle_bill_approved(
            company_id="comp-1",
            request_id=req_id,
            request_type="QBooksBill",
            timestamp="2026-12-14T09:45:00Z",
            token="tok",
        )

        # 1. Verify update_payload properly constructed & synced to Bill Reviews
        self.assertEqual(update_payload["requestStatus"], "Approved")
        self.assertEqual(update_payload["decisionDate"], "2026-12-14 09:45:00")
        self.assertEqual(update_payload["comments"], "Passed")
        self.assertEqual(update_payload["events"], "requesterSubmitted -> approved")
        self.assertEqual(update_payload["uraNumber"], "FDN-URA-889900")
        mock_sheets.update_bill_row_by_request_id.assert_called_once_with(req_id, update_payload)

        # 2. Verify Audit Report PDF was appended in-place on Google Drive
        mock_drive.update_file.assert_called_once()
        self.assertEqual(mock_drive.update_file.call_args[0][0], "combined-file-55")

        # 3. Verify Payment Tracker & DB FiscalInvoiceRecord updated via cached URA FDN
        mock_sheets.update_payment_tracker_row.assert_called_once_with(
            4,
            {
                "dateApprovedByFinance": "2026-12-14 09:45:00",
                "requestDetails": "Laptops for regional mentors",
            },
        )
        with session_scope() as session:
            inv = session.scalar(
                select(FiscalInvoiceRecord).where(
                    FiscalInvoiceRecord.fiscal_document_number == "FDN-URA-889900"
                )
            )
            assert inv is not None
            self.assertEqual(inv.date_approved_by_finance, "2026-12-14 09:45:00")

        # 4. Transient ApprovalMax API failure (None) still updates sheet status gracefully
        mock_am.get_request_details.return_value = None
        mock_sheets.update_bill_row_by_request_id.reset_mock()
        fallback_payload = workflow.handle_bill_approved(
            company_id="comp-1",
            request_id=req_id,
            request_type="QBooksBill",
            timestamp="2026-12-14T10:30:00Z",
            token="tok",
        )
        self.assertEqual(fallback_payload["requestStatus"], "Approved")
        self.assertEqual(fallback_payload["decisionDate"], "2026-12-14 10:30:00")
        mock_sheets.update_bill_row_by_request_id.assert_called_once()


if __name__ == "__main__":
    unittest.main()
