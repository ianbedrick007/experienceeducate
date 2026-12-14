"""Dedicated unit tests for AI compliance reviewer (app/compliance/reviewer.py) and OpenRouterClient."""

from __future__ import annotations

import os
import tempfile
import unittest
from datetime import date
from unittest.mock import MagicMock, patch

import pypdf
from PIL import Image

from app.compliance.policy import load_policy
from app.compliance.reviewer import (
    ComplianceReviewer,
    build_reviewer_system_prompt,
    format_compliance_summary,
    format_review_comment,
    review_bill_with_ai,
)
from app.core.config import Settings
from app.integrations.openrouter import OpenRouterClient


class TestAIReviewerAndOpenRouter(unittest.TestCase):
    """Unit tests covering ComplianceReviewer, prompt building, comment formatting, and OpenRouter multimodal calls."""

    def setUp(self) -> None:
        self.policy = load_policy("uganda_v1")
        self.ref_date = date(2026, 9, 15)
        self.base_bill = {
            "documentNumber": "INV-2026-300",
            "friendlyName": "Makerere Print House Ltd",
            "currencyCode": "UGX",
            "total": 940_000.0,
            "date": "2026-09-10",
            "businessClass": "EBA",
            "description": "Training workbooks printing (Net of 6% WHT)",
        }

    def test_build_reviewer_system_prompt_contains_policy_rules(self) -> None:
        prompt = build_reviewer_system_prompt(self.policy)
        self.assertIn("Educate! Uganda", prompt)
        self.assertIn("uganda_v1", prompt)
        self.assertIn("2,000,000", prompt)
        self.assertIn("30 days", prompt)
        self.assertIn("6%", prompt)
        self.assertIn("EBA/EXP/SEE CHANGE/OTHERS", prompt)
        self.assertIn("VENDOR PAYMENTS", prompt)

    @patch("app.integrations.openrouter.OpenAI")
    def test_openrouter_client_encodes_multimodal_pdf_and_image_attachments(
        self, mock_openai_cls: MagicMock
    ) -> None:
        mock_sdk = MagicMock()
        mock_openai_cls.return_value = mock_sdk
        mock_sdk.chat.completions.create.return_value = MagicMock(
            choices=[
                MagicMock(
                    message=MagicMock(
                        content='```json\n{"overall_status": "PASS", "summary": "Verified"}\n```'
                    )
                )
            ]
        )

        with tempfile.TemporaryDirectory() as tmp_dir:
            pdf_file = os.path.join(tmp_dir, "ura_invoice.pdf")
            writer = pypdf.PdfWriter()
            writer.add_blank_page(width=200, height=200)
            with open(pdf_file, "wb") as handle:
                writer.write(handle)

            png_file = os.path.join(tmp_dir, "delivery_note.png")
            Image.new("RGB", (80, 80), color=(0, 128, 255)).save(png_file)

            client = OpenRouterClient(
                Settings(OPENROUTER_API_KEY="or-test-key", OPENROUTER_MODEL="google/gemini-3.7-flash")
            )
            parsed = client.complete_json(
                system_prompt="System instructions",
                user_prompt="Inspect documents",
                attachment_paths=[pdf_file, png_file],
            )

        self.assertEqual(parsed["overall_status"], "PASS")
        call_kwargs = mock_sdk.chat.completions.create.call_args.kwargs
        user_blocks = call_kwargs["messages"][1]["content"]
        self.assertEqual(len(user_blocks), 3)
        self.assertEqual(user_blocks[0]["type"], "text")
        self.assertTrue(
            user_blocks[1]["image_url"]["url"].startswith("data:application/pdf;base64,")
        )
        self.assertTrue(
            user_blocks[2]["image_url"]["url"].startswith("data:image/png;base64,")
        )

    def test_reviewer_net_of_wht_pass_sets_passed_comment(self) -> None:
        mock_or = MagicMock()
        mock_or.is_configured = True
        mock_or.complete_json.return_value = {
            "overall_status": "PASS",
            "summary": "Gross 1,000,000 UGX less 6% WHT matches 940,000 UGX net bill.",
            "comment": "Passed",
            "extracted_invoice": {
                "vendor_name": "Makerere Print House Ltd",
                "invoice_amount": 1_000_000.0,
                "invoice_date": "2026-09-10",
                "ura_reference": "FDN-300100",
            },
            "checks": [
                {"check_id": "C1", "label": "URA E-Invoice", "result": "PASS", "detail": "FDN-300100"},
                {"check_id": "C3", "label": "Documentation", "result": "PASS", "detail": "Complete"},
                {"check_id": "C4", "label": "Vendor Name", "result": "PASS", "detail": "Matches"},
            ],
        }

        reviewer = ComplianceReviewer(
            settings=Settings(OPENROUTER_API_KEY="test-key"),
            openrouter_client=mock_or,
            policy=self.policy,
        )
        res = reviewer.review_bill(self.base_bill, reference_date=self.ref_date)

        self.assertEqual(res["overall_status"], "PASS")
        self.assertTrue(res["amount_match"])
        self.assertFalse(res["requires_director_approval"])
        self.assertEqual(res["comment"], "Passed")
        self.assertIn("[PASS] Amount Match: YES | Director Approval: NO", res["summary_formatted"])

    def test_reviewer_flags_vendor_name_discrepancy_and_old_invoice(self) -> None:
        mock_or = MagicMock()
        mock_or.is_configured = True
        mock_or.complete_json.return_value = {
            "overall_status": "FLAG",
            "summary": "URA receipt shows business name while bill lists individual name; invoice >30 days old.",
            "extracted_invoice": {
                "vendor_name": "John Mukasa Trading Enterprises",
                "invoice_amount": 940_000.0,
                "invoice_date": "2026-07-01",
                "ura_reference": "FDN-300200",
            },
            "checks": [
                {"check_id": "C1", "label": "URA E-Invoice", "result": "PASS", "detail": "FDN-300200"},
                {"check_id": "C3", "label": "Documentation", "result": "PASS", "detail": "Complete"},
                {
                    "check_id": "C4",
                    "label": "Vendor Name Consistency",
                    "result": "FLAG",
                    "detail": "URA shows business name vs individual name on bill.",
                },
            ],
        }

        reviewer = ComplianceReviewer(
            settings=Settings(OPENROUTER_API_KEY="test-key"),
            openrouter_client=mock_or,
            policy=self.policy,
        )
        res = reviewer.review_bill(self.base_bill, reference_date=self.ref_date)
        self.assertEqual(res["overall_status"], "FLAG")
        self.assertTrue(res["amount_match"])
        self.assertNotEqual(res["comment"], "Passed")
        self.assertLessEqual(len(res["comment"].splitlines()), 3)

    def test_reviewer_rejects_missing_ura_einvoice_on_vendor_payment(self) -> None:
        mock_or = MagicMock()
        mock_or.is_configured = True
        mock_or.complete_json.return_value = {
            "overall_status": "REJECT",
            "summary": "Mandatory URA EFRIS e-invoice is missing for vendor payment.",
            "extracted_invoice": {
                "vendor_name": "Makerere Print House Ltd",
                "invoice_amount": 940_000.0,
                "invoice_date": "2026-09-10",
                "ura_reference": "",
            },
            "checks": [
                {
                    "check_id": "C1",
                    "label": "URA E-Invoice / E-Receipt",
                    "result": "FAIL",
                    "detail": "Missing mandatory URA e-invoice for vendor payment.",
                }
            ],
        }

        reviewer = ComplianceReviewer(
            settings=Settings(OPENROUTER_API_KEY="test-key"),
            openrouter_client=mock_or,
            policy=self.policy,
        )
        res = reviewer.review_bill(self.base_bill, reference_date=self.ref_date)
        self.assertEqual(res["overall_status"], "REJECT")
        self.assertIn("Missing mandatory URA e-invoice", res["comment"])

    def test_reviewer_handles_unparseable_llm_text_and_api_exceptions(self) -> None:
        # 1. Unparseable non-JSON text returned by LLM -> degrades cleanly to FLAG
        mock_or = MagicMock()
        mock_or.is_configured = True
        mock_or.complete_json.return_value = {
            "_raw_unparsed_text": "Sorry, I could not read the scanned receipt clearly."
        }

        reviewer = ComplianceReviewer(
            settings=Settings(OPENROUTER_API_KEY="test-key"),
            openrouter_client=mock_or,
            policy=self.policy,
        )
        unparsed_res = reviewer.review_bill(self.base_bill, reference_date=self.ref_date)
        self.assertEqual(unparsed_res["overall_status"], "FLAG")
        self.assertIn("could not read the scanned receipt", unparsed_res["summary"])

        # 2. Runtime exception from OpenRouter -> caught and returned as FLAG
        mock_or.complete_json.side_effect = RuntimeError("OpenRouter 502 Bad Gateway")
        err_res = reviewer.review_bill(self.base_bill, reference_date=self.ref_date)
        self.assertEqual(err_res["overall_status"], "FLAG")
        self.assertIn("Error during AI review: OpenRouter 502 Bad Gateway", err_res["summary"])

    @patch.dict(os.environ, {"OPENROUTER_API_KEY": ""}, clear=False)
    def test_convenience_review_bill_with_ai_without_key(self) -> None:
        res = review_bill_with_ai(
            {"friendlyName": "Vendor", "total": 2_200_000.0, "date": "2026-09-10", "description": "Fuel"}
        )
        self.assertEqual(res["overall_status"], "FLAG")
        self.assertTrue(res["requires_director_approval"])
        self.assertEqual(format_review_comment("PASS", "All good"), "Passed")
        self.assertIn("Amount Match:", format_compliance_summary(
            {
                "overall_status": "PASS",
                "amount_match": True,
                "requires_director_approval": False,
                "summary": "OK",
                "checks": [],
            }
        ))


if __name__ == "__main__":
    unittest.main()
