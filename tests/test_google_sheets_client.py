"""Unit tests for the native Google Sheets API v4 client (app/integrations/google_sheets.py)."""

from __future__ import annotations

import unittest
from unittest.mock import MagicMock, patch

from app.core.config import Settings
from app.integrations.google_sheets import (
    GoogleSheetsClient,
    column_letter,
)


class TestGoogleSheetsClient(unittest.TestCase):
    """Verify header mapping, single-call reads, Row 2 top insertion, partial updates, and fallbacks."""

    def setUp(self) -> None:
        self.settings = Settings(
            APP_ENV="test",
            DATABASE_URL="sqlite:///:memory:",
            GOOGLE_SPREADSHEET_ID="test_spreadsheet_123",
            GOOGLE_BILLS_SHEET_NAME="Bill Reviews",
            GOOGLE_PAYMENT_TRACKER_SHEET_NAME="Payment Tracker",
        )
        self.client = GoogleSheetsClient(self.settings)

    def test_column_letter_helper(self) -> None:
        self.assertEqual(column_letter(0), "A")
        self.assertEqual(column_letter(22), "W")
        self.assertEqual(column_letter(25), "Z")
        self.assertEqual(column_letter(26), "AA")
        self.assertEqual(column_letter(27), "AB")

    @patch.object(GoogleSheetsClient, "_service")
    def test_append_bill_row_inserts_at_row_2(self, mock_service_fn: MagicMock) -> None:
        service = MagicMock()
        mock_service_fn.return_value = service

        values_api = service.spreadsheets.return_value.values.return_value
        values_api.get.return_value.execute.return_value = {
            "values": [["requestId", "createdAt", "total", "requestStatus", "uraNumber"]]
        }
        service.spreadsheets.return_value.get.return_value.execute.return_value = {
            "sheets": [
                {
                    "properties": {
                        "title": "Bill Reviews",
                        "sheetId": 42,
                        "gridProperties": {"rowCount": 200},
                    }
                }
            ]
        }

        row_idx = self.client.append_bill_row(
            {
                "requestId": "req-001",
                "createdAt": "2026-09-10 09:15:00",
                "total": 850000.0,
                "uraNumber": "FDN-9911",
                "extraIgnoredKey": "ignored",
            }
        )

        self.assertEqual(row_idx, 2)

        # 1. Verify insertDimension inserted 1 row at index 1 (Row 2) with inheritFromBefore=False
        service.spreadsheets.return_value.batchUpdate.assert_called_once_with(
            spreadsheetId="test_spreadsheet_123",
            body={
                "requests": [
                    {
                        "insertDimension": {
                            "range": {
                                "sheetId": 42,
                                "dimension": "ROWS",
                                "startIndex": 1,
                                "endIndex": 2,
                            },
                            "inheritFromBefore": False,
                        }
                    }
                ]
            },
        )

        # 2. Verify aligned row was written to 'Bill Reviews'!A2
        update_kwargs = values_api.update.call_args.kwargs
        self.assertEqual(update_kwargs["range"], "'Bill Reviews'!A2")
        self.assertEqual(update_kwargs["valueInputOption"], "RAW")
        self.assertEqual(
            update_kwargs["body"]["values"],
            [["req-001", "2026-09-10 09:15:00", 850000.0, None, "FDN-9911"]],
        )

    @patch.object(GoogleSheetsClient, "_service")
    def test_find_and_update_bill_row_by_request_id(self, mock_service_fn: MagicMock) -> None:
        service = MagicMock()
        mock_service_fn.return_value = service
        values_api = service.spreadsheets.return_value.values.return_value

        sheet_rows = [
            ["requestId", "documentName", "requestStatus", "decisionDate", "uraNumber"],
            ["req-100", "INV-100", "Submitted", "", ""],
            ["req-200", "INV-200", "Submitted", "", "FDN-200"],
        ]
        values_api.get.return_value.execute.side_effect = [
            {"values": sheet_rows},
            {"values": [sheet_rows[0]]},
        ]

        ok = self.client.update_bill_row_by_request_id(
            "req-200",
            {
                "requestStatus": "Approved",
                "decisionDate": "2026-09-12 14:30:00",
                "fiscalDocumentNumber": "ignored-nonexistent-column",
            },
        )
        self.assertTrue(ok)
        batch_body = values_api.batchUpdate.call_args.kwargs["body"]
        self.assertEqual(
            batch_body["data"],
            [
                {"range": "'Bill Reviews'!C3", "values": [["Approved"]]},
                {"range": "'Bill Reviews'!D3", "values": [["2026-09-12 14:30:00"]]},
            ],
        )

    @patch.object(GoogleSheetsClient, "_service")
    def test_find_bill_by_ura_or_doc_and_payment_tracker_fallback(
        self, mock_service_fn: MagicMock
    ) -> None:
        service = MagicMock()
        mock_service_fn.return_value = service
        values_api = service.spreadsheets.return_value.values.return_value

        values_api.get.return_value.execute.return_value = {
            "values": [
                ["requestId", "documentName", "uraNumber", "requestStatus"],
                ["req-55", "INV-2026-55", "FDN-0055", "Approved"],
            ]
        }
        found = self.client.find_bill_by_ura_or_doc("fdn-0055")
        self.assertIsNotNone(found)
        assert found is not None
        self.assertEqual(found["rowIndex"], 2)
        self.assertEqual(found["requestId"], "req-55")

        # Update missing Payment Tracker row falls back to Row 2 insert
        values_api.get.return_value.execute.side_effect = [
            {"values": []},  # row 99 missing (attempt 1)
            {"values": [["date", "invoiceNumber", "amount"]]},  # headers for fallback insert
        ]
        service.spreadsheets.return_value.get.return_value.execute.return_value = {
            "sheets": [
                {
                    "properties": {
                        "title": "Payment Tracker",
                        "sheetId": 7,
                        "gridProperties": {"rowCount": 50},
                    }
                }
            ]
        }
        updated = self.client.update_payment_tracker_row(
            99,
            {"date": "2026-09-12", "invoiceNumber": "FDN-0055", "amount": 500000.0},
            max_retries=1,
            fallback_append=True,
        )
        self.assertTrue(updated)
        values_api.update.assert_called_once()
        self.assertEqual(values_api.update.call_args.kwargs["range"], "'Payment Tracker'!A2")


if __name__ == "__main__":
    unittest.main()
