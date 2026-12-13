"""Unit and golden-fixture tests for app/compliance/ rules, policies, reviewers, and PDF utilities."""

from __future__ import annotations

import json
import os
import tempfile
import unittest
from datetime import date
from pathlib import Path
from unittest.mock import MagicMock

import pypdf
from PIL import Image

from app.compliance.extractor import FiscalInvoiceExtractor, extract_invoice_via_regex
from app.compliance.policy import load_policy
from app.compliance.reviewer import ComplianceReviewer
from app.compliance.rules import (
    clean_numerical_value,
    evaluate_compliance_suite,
    has_fiscal_document_indicator,
    parse_flexible_date,
    validate_amount_match,
    validate_business_class,
    validate_director_threshold,
    validate_invoice_recency,
    validate_mandatory_fields,
    validate_wht_calculation,
)
from app.core.config import Settings
from app.core.pdf import append_pdf, merge_attachments_to_pdf
from app.integrations.openrouter import parse_json_object

FIXTURES_DIR = Path(__file__).resolve().parent / "fixtures"


def _load_fixture(name: str) -> dict:
    with open(FIXTURES_DIR / name, "r", encoding="utf-8") as handle:
        return json.load(handle)


class TestCompliancePolicyAndDeterministicRules(unittest.TestCase):
    """Test versioned policy loader and pure deterministic compliance rules."""

    def setUp(self) -> None:
        self.policy = load_policy("uganda_v1")
        self.ref_date = date(2026, 9, 15)

    def test_load_policy_uganda_v1(self) -> None:
        self.assertEqual(self.policy.version, "uganda_v1")
        self.assertEqual(self.policy.currency, "UGX")
        self.assertEqual(self.policy.thresholds.director_approval_ugx, 2_000_000.0)
        self.assertEqual(self.policy.thresholds.wht_rate, 0.06)
        self.assertEqual(self.policy.thresholds.invoice_max_age_days, 30)
        self.assertIn("EBA", self.policy.allowed_business_classes)
        self.assertIn("vendor_payments", self.policy.documentation_requirements)

    def test_clean_numerical_value_and_dates(self) -> None:
        self.assertEqual(clean_numerical_value("UGX 1,850,000.50"), 1850000.50)
        self.assertEqual(clean_numerical_value(42000), 42000.0)
        self.assertIsNone(clean_numerical_value(None))
        self.assertIsNone(clean_numerical_value(True))
        self.assertEqual(parse_flexible_date("2026-09-05T10:20:00Z").date(), date(2026, 9, 5))
        self.assertEqual(parse_flexible_date("05/09/2026").date(), date(2026, 9, 5))
        self.assertIsNone(parse_flexible_date("not-a-date"))

    def test_mandatory_fields_validation(self) -> None:
        complete = {
            "friendlyName": "Acme Supplies",
            "total": 500000,
            "date": "2026-09-01",
            "description": "Office printer toner",
        }
        self.assertEqual(validate_mandatory_fields(complete, self.policy)["result"], "PASS")

        incomplete = {"friendlyName": "Acme Supplies", "total": None}
        res = validate_mandatory_fields(incomplete, self.policy)
        self.assertEqual(res["result"], "FLAG")
        self.assertIn("Total Amount", res["detail"])
        self.assertIn("Bill Date", res["detail"])

    def test_amount_match_gross_wht_and_mismatch(self) -> None:
        # 1. Exact gross match
        gross_ok = validate_amount_match(850_000.0, 850_000.0, self.policy)
        self.assertEqual(gross_ok["result"], "PASS")
        self.assertTrue(gross_ok["match"])

        # 2. Net of 6% WHT match (1,000,000 gross -> 940,000 net bill)
        wht_ok = validate_amount_match(940_000.0, 1_000_000.0, self.policy)
        self.assertEqual(wht_ok["result"], "PASS")
        self.assertTrue(wht_ok["match"])
        self.assertIn("Net of 6% WHT", wht_ok["detail"])

        # 3. Arithmetic mismatch
        mismatch = validate_amount_match(910_000.0, 1_000_000.0, self.policy)
        self.assertEqual(mismatch["result"], "FAIL")
        self.assertFalse(mismatch["match"])

        # 4. Missing extracted amount -> FLAG
        unextracted = validate_amount_match(500_000.0, None, self.policy)
        self.assertEqual(unextracted["result"], "FLAG")
        self.assertFalse(unextracted["match"])

    def test_invoice_recency_boundaries(self) -> None:
        fresh = validate_invoice_recency("2026-09-01", self.policy, reference_date=self.ref_date)
        self.assertEqual(fresh["result"], "PASS")

        stale = validate_invoice_recency("2026-07-15", self.policy, reference_date=self.ref_date)
        self.assertEqual(stale["result"], "FLAG")
        self.assertIn("older than 30 days", stale["detail"])

        future = validate_invoice_recency("2026-09-25", self.policy, reference_date=self.ref_date)
        self.assertEqual(future["result"], "FLAG")
        self.assertIn("Future invoice date", future["detail"])

    def test_director_threshold_wht_and_business_class(self) -> None:
        below = validate_director_threshold(1_999_999.0, self.policy)
        self.assertEqual(below["result"], "PASS")
        self.assertFalse(below["requires_director"])

        above = validate_director_threshold(2_000_000.0, self.policy)
        self.assertEqual(above["result"], "FLAG")
        self.assertTrue(above["requires_director"])

        self.assertEqual(validate_wht_calculation(1_000_000.0, 60_000.0, self.policy)["result"], "PASS")
        self.assertEqual(validate_wht_calculation(1_000_000.0, 25_000.0, self.policy)["result"], "FAIL")
        self.assertEqual(validate_wht_calculation(1_000_000.0, 0.0, self.policy)["result"], "N/A")

        self.assertEqual(validate_business_class("see change", self.policy)["result"], "PASS")
        self.assertEqual(validate_business_class("UNKNOWN_DEPT", self.policy)["result"], "FLAG")

    def test_fiscal_document_keyword_detection(self) -> None:
        self.assertTrue(has_fiscal_document_indicator("Fiscal Document Number: 100234", self.policy))
        self.assertTrue(has_fiscal_document_indicator("Attached URA E-Invoice receipt", self.policy))
        self.assertTrue(has_fiscal_document_indicator("Electronic Fiscal Receipt attached", self.policy))
        self.assertTrue(has_fiscal_document_indicator("Invoice FDN 991122", self.policy))
        self.assertFalse(has_fiscal_document_indicator("Weekly team standup agenda", self.policy))


class TestGoldenComplianceFixtures(unittest.TestCase):
    """Golden-fixture regression tests for ComplianceReviewer and FiscalInvoiceExtractor."""

    def _run_golden_fixture(self, fixture_filename: str) -> dict:
        fixture = _load_fixture(fixture_filename)
        ref_date = date.fromisoformat(fixture["reference_date"])
        mock_or = MagicMock()
        mock_or.is_configured = True
        mock_or.complete_json.return_value = fixture["llm_extraction"]

        reviewer = ComplianceReviewer(
            settings=Settings(OPENROUTER_API_KEY="test-key"),
            openrouter_client=mock_or,
            policy=load_policy("uganda_v1"),
        )
        result = reviewer.review_bill(
            bill_data=fixture["bill_data"],
            attachment_paths=[],
            reference_date=ref_date,
        )
        expected = fixture["expected"]
        self.assertEqual(result["overall_status"], expected["overall_status"])
        self.assertEqual(result["amount_match"], expected["amount_match"])
        self.assertEqual(
            result["requires_director_approval"], expected["requires_director_approval"]
        )
        self.assertEqual(result["policy_version"], "uganda_v1")
        return result

    def test_golden_compliant_bill_passes(self) -> None:
        res = self._run_golden_fixture("bill_compliant_pass.json")
        self.assertIn("[PASS] Amount Match: YES | Director Approval: NO", res["summary_formatted"])

    def test_golden_wht_high_value_bill_flags_director(self) -> None:
        res = self._run_golden_fixture("bill_wht_high_value_flag.json")
        self.assertIn("[FLAG] Amount Match: YES | Director Approval: YES", res["summary_formatted"])

    def test_golden_amount_mismatch_bill_rejects(self) -> None:
        res = self._run_golden_fixture("bill_amount_mismatch_reject.json")
        self.assertIn("[REJECT] Amount Match: NO", res["summary_formatted"])

    def test_reviewer_fallback_without_openrouter_key(self) -> None:
        mock_or = MagicMock()
        mock_or.is_configured = False
        reviewer = ComplianceReviewer(
            settings=Settings(OPENROUTER_API_KEY=""),
            openrouter_client=mock_or,
        )
        res = reviewer.review_bill({"friendlyName": "Vendor", "total": 2_500_000, "date": "2026-09-01", "description": "Equipment"})
        self.assertEqual(res["overall_status"], "FLAG")
        self.assertTrue(res["requires_director_approval"])
        self.assertIn("No OPENROUTER_API_KEY", res["summary"])

    def test_invoice_extractor_and_regex_fallback(self) -> None:
        fenced = """```json
        {
          "fiscal_document_number": "URA-2026-998811",
          "trade_name": "Kampala Stationers & Supplies Ltd",
          "gross_amount": 750000.0,
          "invoice_date": "2026-08-15"
        }
        ```"""
        parsed = parse_json_object(fenced)
        self.assertEqual(parsed["fiscal_document_number"], "URA-2026-998811")

        with tempfile.TemporaryDirectory() as tmp_dir:
            pdf_path = os.path.join(tmp_dir, "receipt.pdf")
            writer = pypdf.PdfWriter()
            writer.add_blank_page(width=300, height=400)
            with open(pdf_path, "wb") as handle:
                writer.write(handle)

            # Regex fallback when OpenRouter is unconfigured
            mock_or = MagicMock()
            mock_or.is_configured = False
            extractor = FiscalInvoiceExtractor(openrouter_client=mock_or)
            fallback = extractor.extract(
                pdf_path=pdf_path,
                email_body="Fiscal Document No: FDN-778899\nTrade Name: Nile Office Mart\nGross Amount: UGX 1,250,000.00",
                email_date="2026-09-10",
            )
            self.assertEqual(fallback["fiscal_document_number"], "FDN-778899")
            self.assertEqual(fallback["trade_name"], "Nile Office Mart")
            self.assertEqual(fallback["gross_amount"], 1250000.0)
            self.assertEqual(fallback["invoice_date"], "2026-09-10")

    def test_pdf_merge_and_audit_append(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            pdf_one = os.path.join(tmp_dir, "one.pdf")
            writer = pypdf.PdfWriter()
            writer.add_blank_page(width=200, height=200)
            with open(pdf_one, "wb") as handle:
                writer.write(handle)

            rgba_png = os.path.join(tmp_dir, "receipt.png")
            Image.new("RGBA", (120, 120), color=(255, 0, 0, 128)).save(rgba_png)

            combined = os.path.join(tmp_dir, "combined.pdf")
            merge_attachments_to_pdf([pdf_one, rgba_png], combined)
            self.assertEqual(len(pypdf.PdfReader(combined).pages), 2)

            audit_pdf = os.path.join(tmp_dir, "audit.pdf")
            audit_writer = pypdf.PdfWriter()
            audit_writer.add_blank_page(width=200, height=200)
            with open(audit_pdf, "wb") as handle:
                audit_writer.write(handle)

            with_audit = os.path.join(tmp_dir, "final_with_audit.pdf")
            append_pdf(combined, audit_pdf, with_audit)
            self.assertEqual(len(pypdf.PdfReader(with_audit).pages), 3)


if __name__ == "__main__":
    unittest.main()
