import os
import unittest
from unittest.mock import patch, MagicMock

from services.email_workflow import has_fiscal_document_number, process_nylas_message


class TestEmailWorkflow(unittest.TestCase):

    def test_has_fiscal_document_number_detection(self):
        # Matching cases
        self.assertTrue(has_fiscal_document_number("Here is the email with Fiscal Document Number: 100234"))
        self.assertTrue(has_fiscal_document_number("Attached please find fiscal document no 998"))
        self.assertTrue(has_fiscal_document_number("URA E-Invoice receipt attached for your review"))
        self.assertTrue(has_fiscal_document_number("Please find Electronic Fiscal Receipt attached"))
        self.assertTrue(has_fiscal_document_number("URA Ref # 192837465"))

        # Non-matching cases
        self.assertFalse(has_fiscal_document_number("Hey team, here are the meeting notes for today."))
        self.assertFalse(has_fiscal_document_number("Lunch reminder for tomorrow"))

    @patch("services.email_workflow.get_message_details")
    @patch("services.email_workflow.download_attachment_from_nylas")
    @patch("services.email_workflow.extract_invoice_data_with_ai")
    @patch("services.email_workflow.find_sheet1_record_by_ura")
    @patch("services.email_workflow.find_payment_tracker_by_invoice")
    @patch("services.email_workflow.append_to_payment_tracker")
    def test_process_nylas_message_success(
            self,
            mock_append_tracker,
            mock_find_tracker,
            mock_find_sheet1,
            mock_extract_ai,
            mock_download_att,
            mock_get_msg
    ):
        mock_get_msg.return_value = {
            "id": "msg_001",
            "grant_id": "grant_001",
            "subject": "Fiscal Document Number: URA-998877",
            "body": "Hello, please find the tax receipt with Fiscal Document Number URA-998877.",
            "snippet": "Fiscal Document Number URA-998877",
            "date_timestamp": 1756800000,
            "attachments": [{"id": "att_001", "filename": "receipt.pdf"}]
        }

        # Create dummy downloaded attachment
        test_att_path = "downloads/test_receipt.pdf"
        os.makedirs("downloads", exist_ok=True)
        with open(test_att_path, "wb") as f:
            f.write(b"%PDF-1.4 test")

        mock_download_att.return_value = test_att_path

        mock_extract_ai.return_value = {
            "fiscal_document_number": "URA-998877",
            "trade_name": "Acme Supplies Uganda Ltd",
            "gross_amount": 850000.0,
            "invoice_date": "2026-09-01"
        }

        # Match in Sheet1
        mock_find_sheet1.return_value = {
            "requestId": "req_123",
            "documentName": "INV-101",
            "uraNumber": "URA-998877",
            "description": "Stationery and printing supplies for Jinja branch",
            "requestStatus": "Approved",
            "decisionDate": "2026-09-02 10:00:00"
        }

        mock_find_tracker.return_value = None  # New row
        mock_append_tracker.return_value = True

        process_nylas_message("grant_001", "msg_001")

        # Verify append_to_payment_tracker was called with complete matched data
        self.assertTrue(mock_append_tracker.called)
        args, _ = mock_append_tracker.call_args
        tracker_data = args[0]

        self.assertEqual(tracker_data["invoiceNumber"], "URA-998877")
        self.assertEqual(tracker_data["payee"], "Acme Supplies Uganda Ltd")
        self.assertEqual(tracker_data["amount"], 850000.0)
        self.assertEqual(tracker_data["date"], "2026-09-01")
        self.assertEqual(tracker_data["requestDetails"], "Stationery and printing supplies for Jinja branch")
        self.assertEqual(tracker_data["dateApprovedByFinance"], "2026-09-02 10:00:00")


if __name__ == "__main__":
    unittest.main()
