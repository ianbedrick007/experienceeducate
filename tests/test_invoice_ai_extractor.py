import os
import io
import unittest
from unittest.mock import patch, MagicMock
from PIL import Image
import pypdf

from services.invoice_ai_extractor import extract_invoice_data_with_ai, parse_ai_json


class TestInvoiceAIExtractor(unittest.TestCase):

    def setUp(self):
        # Create a test PDF file with mock fiscal receipt content
        self.test_pdf_path = "test_fiscal_receipt.pdf"
        pdf_writer = pypdf.PdfWriter()
        # Add a blank page
        pdf_writer.add_blank_page(width=400, height=600)
        with open(self.test_pdf_path, "wb") as f:
            pdf_writer.write(f)

    def tearDown(self):
        if os.path.exists(self.test_pdf_path):
            os.remove(self.test_pdf_path)

    def test_parse_ai_json(self):
        sample_json_text = """```json
        {
            "fiscal_document_number": "URA-2026-998811",
            "trade_name": "Kampala Stationers & Supplies Ltd",
            "gross_amount": 750000.0,
            "invoice_date": "2026-08-15",
            "confidence_notes": "Extracted with high confidence"
        }
        ```"""
        parsed = parse_ai_json(sample_json_text)
        self.assertEqual(parsed["fiscal_document_number"], "URA-2026-998811")
        self.assertEqual(parsed["trade_name"], "Kampala Stationers & Supplies Ltd")
        self.assertEqual(parsed["gross_amount"], 750000.0)
        self.assertEqual(parsed["invoice_date"], "2026-08-15")

    @patch("services.invoice_ai_extractor.OpenAI")
    def test_extract_invoice_data_with_ai_mocked(self, mock_openai_class):
        mock_client = MagicMock()
        mock_openai_class.return_value = mock_client

        mock_response = MagicMock()
        mock_response.choices = [
            MagicMock(
                message=MagicMock(
                    content='{"fiscal_document_number": "FDN-10293847", "trade_name": "Acme Tools Uganda", "gross_amount": 1250000.0, "invoice_date": "2026-07-20"}'
                )
            )
        ]
        mock_client.chat.completions.create.return_value = mock_response

        with patch.dict(os.environ, {"OPENROUTER_API_KEY": "test-key"}):
            res = extract_invoice_data_with_ai(
                pdf_path=self.test_pdf_path,
                email_body="Attached is the fiscal receipt",
                email_date="2026-07-20"
            )

        self.assertEqual(res["fiscal_document_number"], "FDN-10293847")
        self.assertEqual(res["trade_name"], "Acme Tools Uganda")
        self.assertEqual(res["gross_amount"], 1250000.0)
        self.assertEqual(res["invoice_date"], "2026-07-20")


if __name__ == "__main__":
    unittest.main()
