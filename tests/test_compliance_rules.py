"""Unit and golden-fixture tests for app/compliance/ rules, policies, reviewers, and PDF utilities."""

from __future__ import annotations

import json
import os
import tempfile
import unittest
from datetime import date
from pathlib import Path
from unittest.mock import MagicMock, patch

import pypdf
import yaml
from PIL import Image
from pydantic import ValidationError

from app.compliance.extractor import FiscalInvoiceExtractor, extract_invoice_via_regex
from app.compliance.policy import (
    CompliancePolicy,
    clear_policy_cache,
    list_available_policy_versions,
    load_policy,
    resolve_active_policy_version,
)
from app.compliance.reviewer import ComplianceReviewer, build_reviewer_system_prompt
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

    def test_multi_currency_director_threshold_and_fx_fallback(self) -> None:
        # 1. Direct USD threshold from YAML (USD: 554.0)
        usd_below = validate_director_threshold(400.0, self.policy, currency_code="USD")
        self.assertEqual(usd_below["result"], "PASS")
        self.assertFalse(usd_below["requires_director"])

        usd_above = validate_director_threshold(600.0, self.policy, currency_code="USD")
        self.assertEqual(usd_above["result"], "FLAG")
        self.assertTrue(usd_above["requires_director"])
        self.assertIn("554 USD", usd_above["label"])

        # 2. Unlisted currency (KES) with valid exchangeRate into UGX
        kes_high = validate_director_threshold(
            100_000.0, self.policy, currency_code="KES", exchange_rate=28.5
        )
        self.assertEqual(kes_high["result"], "FLAG")
        self.assertTrue(kes_high["requires_director"])
        self.assertIn("2,850,000.00 UGX", kes_high["detail"])

        kes_low = validate_director_threshold(
            20_000.0, self.policy, currency_code="KES", exchange_rate=28.5
        )
        self.assertEqual(kes_low["result"], "PASS")
        self.assertFalse(kes_low["requires_director"])

        # 3. Unlisted currency (EUR) without valid exchangeRate -> FLAG (no silent pass)
        eur_unknown_fx = validate_director_threshold(
            900.0, self.policy, currency_code="EUR", exchange_rate=1.0
        )
        self.assertEqual(eur_unknown_fx["result"], "FLAG")
        self.assertFalse(eur_unknown_fx["requires_director"])
        self.assertIn("No threshold configured for currency 'EUR'", eur_unknown_fx["detail"])

    def test_version_discovery_env_selection_and_yaml_rule_overrides(self) -> None:
        clear_policy_cache()
        with tempfile.TemporaryDirectory() as tmp_dir:
            tmp_path = Path(tmp_dir)
            base_dict = self.policy.model_dump(by_alias=True)

            # Write v1, v2, and v10 to verify natural version sort (v10 > v2 > v1)
            for ver_num, ugx_limit in ((1, 2_000_000.0), (2, 3_000_000.0), (10, 5_000_000.0)):
                doc = json.loads(json.dumps(base_dict))
                doc["version"] = f"uganda_v{ver_num}"
                doc["rules"]["director_threshold"]["thresholds_by_currency"]["UGX"] = ugx_limit
                if ver_num == 2:
                    # Promote stale invoice violation from FLAG -> FAIL and disable business_class
                    doc["rules"]["invoice_recency"]["on_violation"] = "FAIL"
                    doc["rules"]["business_class"]["enabled"] = False
                with open(tmp_path / f"uganda_v{ver_num}.yaml", "w", encoding="utf-8") as handle:
                    yaml.safe_dump(doc, handle)

            self.assertEqual(
                list_available_policy_versions(tmp_path),
                ["uganda_v1", "uganda_v2", "uganda_v10"],
            )

            # Unset COMPLIANCE_POLICY_VERSION -> defaults to highest natural version (uganda_v10)
            with patch.dict(os.environ, {"COMPLIANCE_POLICY_VERSION": ""}, clear=False):
                self.assertEqual(resolve_active_policy_version(policies_dir=tmp_path), "uganda_v10")
                v10_policy = load_policy(policies_dir=tmp_path)
                self.assertEqual(v10_policy.version, "uganda_v10")
                self.assertEqual(v10_policy.thresholds.director_approval_ugx, 5_000_000.0)

            # Explicit COMPLIANCE_POLICY_VERSION=uganda_v2 pins v2 and enforces YAML severity overrides
            with patch.dict(os.environ, {"COMPLIANCE_POLICY_VERSION": "uganda_v2"}, clear=False):
                v2_policy = load_policy(policies_dir=tmp_path)
                self.assertEqual(v2_policy.version, "uganda_v2")

                # Stale invoice now resolves to FAIL -> REJECT purely from YAML edit
                suite = evaluate_compliance_suite(
                    bill_data={
                        "friendlyName": "Acme Ltd",
                        "total": 500_000.0,
                        "currencyCode": "UGX",
                        "date": "2026-07-01",
                        "description": "Supplies",
                        "businessClass": "INVALID_CLASS",
                    },
                    llm_result={
                        "extracted_invoice": {
                            "vendor_name": "Acme Ltd",
                            "invoice_amount": 500_000.0,
                            "invoice_date": "2026-07-01",
                            "ura_reference": "FDN-1",
                        }
                    },
                    policy=v2_policy,
                    reference_date=self.ref_date,
                )
                self.assertEqual(suite["overall_status"], "REJECT")
                check_ids = [c["check_id"] for c in suite["checks"]]
                self.assertNotIn("CHK-07", check_ids)  # business_class disabled in v2

                # Prompt dynamically omits disabled business_class rule and reflects 3,000,000 UGX
                prompt = build_reviewer_system_prompt(v2_policy)
                self.assertIn("3,000,000", prompt)
                self.assertNotIn("BUSINESS CLASS VALIDATION", prompt)

        # Fail-fast Pydantic validation on invalid YAML rule config
        with self.assertRaises(ValidationError):
            CompliancePolicy.model_validate(
                {
                    "version": "bad_v1",
                    "rules": {"withholding_tax": {"rate": 1.5}},
                }
            )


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

    def test_format_review_comment_passed_and_three_line_cap(self) -> None:
        from app.compliance.reviewer import format_review_comment

        # PASS always yields "Passed"
        self.assertEqual(
            format_review_comment("PASS", "All good.", ai_comment="Detailed note"),
            "Passed",
        )

        # FLAG/REJECT with >3 lines from AI is capped at 3 lines
        long_ai = "Line 1: Amount mismatch.\nLine 2: Missing URA receipt.\nLine 3: Older than 90 days.\nLine 4: Extra line."
        comment = format_review_comment("REJECT", "Summary", ai_comment=long_ai)
        lines = comment.splitlines()
        self.assertEqual(len(lines), 3)
        self.assertEqual(lines[0], "Line 1: Amount mismatch.")
        self.assertEqual(lines[2], "Line 3: Older than 90 days.")

        # Deterministic override: LLM said "Passed", but rule flagged -> uses check details (max 3 lines)
        flagged_checks = [
            {"result": "PASS", "label": "Mandatory", "detail": "OK"},
            {"result": "FLAG", "label": "Director", "detail": "Exceeds 2,000,000 UGX threshold."},
            {"result": "FAIL", "label": "Amount", "detail": "Bill total does not match invoice."},
        ]
        override_comment = format_review_comment(
            "REJECT", "Summary", checks=flagged_checks, ai_comment="Passed"
        )
        self.assertNotEqual(override_comment, "Passed")
        self.assertIn("Exceeds 2,000,000 UGX threshold.", override_comment)
        self.assertIn("Bill total does not match invoice.", override_comment)
        self.assertLessEqual(len(override_comment.splitlines()), 3)


if __name__ == "__main__":
    unittest.main()
