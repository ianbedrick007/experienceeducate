"""Hybrid AI + deterministic compliance reviewer for ApprovalMax bills."""

from __future__ import annotations

import json
from datetime import date, datetime
from typing import Any

from app.compliance.policy import CompliancePolicy, load_policy
from app.compliance.rules import (
    clean_numerical_value,
    evaluate_compliance_suite,
    validate_director_threshold,
    validate_mandatory_fields,
)
from app.core.config import Settings, get_settings
from app.core.logging import get_logger
from app.integrations.openrouter import OpenRouterClient

logger = get_logger("compliance.reviewer")


def build_reviewer_system_prompt(policy: CompliancePolicy) -> str:
    """Render the multimodal reviewer system prompt from the active CompliancePolicy."""
    t = policy.thresholds
    doc_lines: list[str] = []
    for rule in policy.documentation_requirements.values():
        docs = ", ".join(rule.required_documents) if rule.required_documents else "No receipt required"
        note_suffix = f" ({rule.notes})" if rule.notes else ""
        doc_lines.append(f"   - {rule.label.upper()}: {docs}.{note_suffix}")

    docs_block = "\n".join(doc_lines)
    classes_str = "/".join(policy.allowed_business_classes)

    return f"""You are a senior finance review assistant for {policy.organization} (Policy: {policy.version}).
You will receive bill details AND the actual attached documents (URA e-invoices, purchase orders, delivery notes, receipts, cash receiver forms, etc.). Read each document carefully and cross-check against the bill data according to {policy.organization} financial compliance rules.

Compliance Rules & Checks:
1. MANDATORY FIELDS: Verify vendor, bill date, business class, category, description, amount are populated.
2. URA E-INVOICE / E-RECEIPT:
   - Mandatory for VENDOR PAYMENTS — payment cannot proceed without this.
   - Extract: invoice_amount, vendor_name, invoice_date, and URA reference number.
   - Check if invoice date is within {t.invoice_max_age_days} days — flag if older.
   - Cross-check vendor name: note if URA receipt shows business name while bill shows individual name (flag if different, do not auto-reject).
3. AMOUNT MATCH:
   - Verify if the total amount in the attachment (URA e-invoice, receipt, or PO) matches the bill total amount (exact gross or net of {t.wht_rate * 100:.0f}% WHT).
4. TRANSACTION-SPECIFIC DOCUMENTATION REQUIREMENTS:
{docs_block}
5. BUSINESS CLASS & CHART OF ACCOUNTS:
   - Business class must be {classes_str}.
   - Chart of Accounts category must match the nature of expenditure in invoice.
6. WITHHOLDING TAX (WHT):
   - Check that WHT line at {t.wht_rate * 100:.0f}% is included where vendor is subject to withholding tax — verify gross and net amounts are arithmetically correct.
7. HIGH-VALUE THRESHOLD:
   - If bill amount >= {policy.currency} {t.director_approval_ugx:,.0f} (~USD {t.director_approval_usd_equiv:,.0f}), set requires_director_approval = true (Approves after Finance Manager).

Decision Rules:
- PASS: All required documents are present, amounts match, and all compliance checks pass.
- FLAG: Minor discrepancies (e.g., vendor name differs between individual and business name, invoice older than {t.invoice_max_age_days} days with justification, high amount requiring director approval).
- REJECT: Missing mandatory documents (e.g. missing URA e-invoice for vendor payment, missing signed delivery note/PO without justification, arithmetic mismatch on WHT/total without justification).

Output Format:
Return ONLY valid JSON (no markdown formatting, no code fences):
{{
  "overall_status": "PASS" | "FLAG" | "REJECT",
  "amount_match": true | false,
  "requires_director_approval": true | false,
  "summary": "1-3 sentence executive review summary explaining the decision.",
  "extracted_invoice": {{
    "vendor_name": "...",
    "invoice_amount": 0.0,
    "invoice_date": "YYYY-MM-DD",
    "ura_reference": "..."
  }},
  "checks": [
    {{"check_id": "C1", "label": "URA E-Invoice / E-Receipt", "result": "PASS" | "FLAG" | "FAIL" | "N/A", "detail": "..."}},
    {{"check_id": "C2", "label": "Amount Match", "result": "PASS" | "FLAG" | "FAIL", "detail": "..."}},
    {{"check_id": "C3", "label": "Required Documentation Completeness", "result": "PASS" | "FLAG" | "FAIL", "detail": "..."}},
    {{"check_id": "C4", "label": "Vendor Name Consistency", "result": "PASS" | "FLAG" | "FAIL", "detail": "..."}},
    {{"check_id": "C5", "label": "High Value Approval Threshold", "result": "PASS" | "FLAG" | "N/A", "detail": "..."}},
    {{"check_id": "C6", "label": "WHT Calculation", "result": "PASS" | "FLAG" | "FAIL" | "N/A", "detail": "..."}}
  ]
}}"""


def format_compliance_summary(validated: dict[str, Any]) -> str:
    """Format compliance decision and per-check bullets for Google Sheets display."""
    overall_status = validated["overall_status"]
    amount_match = validated["amount_match"]
    req_director = validated["requires_director_approval"]
    summary = validated["summary"]
    checks = validated.get("checks") or []

    header = (
        f"[{overall_status}] Amount Match: {'YES' if amount_match else 'NO'} | "
        f"Director Approval: {'YES' if req_director else 'NO'}\n{summary}"
    )
    bullet_lines = [
        f"• [{c.get('result', '')}] {c.get('label', '')}: {c.get('detail', '')}"
        for c in checks
        if isinstance(c, dict)
    ]
    if bullet_lines:
        return header + "\n\nChecks:\n" + "\n".join(bullet_lines)
    return header


class ComplianceReviewer:
    """Orchestrates multimodal AI document inspection + deterministic policy enforcement."""

    def __init__(
        self,
        settings: Settings | None = None,
        openrouter_client: OpenRouterClient | None = None,
        policy: CompliancePolicy | None = None,
    ) -> None:
        self.settings = settings or get_settings()
        self.openrouter = openrouter_client or OpenRouterClient(self.settings)
        self.policy = policy or load_policy(self.settings.COMPLIANCE_POLICY_VERSION)

    def review_bill(
        self,
        bill_data: dict[str, Any],
        attachment_paths: list[str] | None = None,
        reference_date: date | datetime | None = None,
    ) -> dict[str, Any]:
        """Run compliance review on an ApprovalMax bill and its downloaded attachments."""
        if not self.openrouter.is_configured:
            bill_total = clean_numerical_value(bill_data.get("total"))
            chk_dir = validate_director_threshold(bill_total, policy=self.policy)
            chk_mand = validate_mandatory_fields(bill_data, policy=self.policy)
            msg = "AI Review Skipped: No OPENROUTER_API_KEY provided."
            return {
                "policy_version": self.policy.version,
                "overall_status": "FLAG",
                "amount_match": False,
                "requires_director_approval": chk_dir["requires_director"],
                "summary": msg,
                "summary_formatted": msg,
                "checks": [chk_mand, chk_dir],
                "raw_result": {"extracted_invoice": {}},
            }

        try:
            bill_json = json.dumps(bill_data, indent=2, default=str)
            user_prompt = (
                f"Bill Metadata:\n{bill_json}\n\n"
                f"Please inspect the attached document(s) in full and perform the financial "
                f"compliance review according to {self.policy.organization} policies."
            )
            system_prompt = build_reviewer_system_prompt(self.policy)
            raw_llm = self.openrouter.complete_json(
                system_prompt=system_prompt,
                user_prompt=user_prompt,
                attachment_paths=attachment_paths or [],
                temperature=0.0,
            )
            if "_raw_unparsed_text" in raw_llm and "checks" not in raw_llm:
                raw_llm = {
                    "overall_status": "FLAG",
                    "amount_match": False,
                    "requires_director_approval": False,
                    "summary": str(raw_llm["_raw_unparsed_text"])[:500],
                    "checks": [],
                }

            validated = evaluate_compliance_suite(
                bill_data=bill_data,
                llm_result=raw_llm,
                policy=self.policy,
                reference_date=reference_date,
            )
            return {
                "policy_version": self.policy.version,
                "overall_status": validated["overall_status"],
                "amount_match": validated["amount_match"],
                "requires_director_approval": validated["requires_director_approval"],
                "summary": validated["summary"],
                "checks": validated["checks"],
                "summary_formatted": format_compliance_summary(validated),
                "raw_result": validated,
            }
        except Exception as exc:
            logger.error(f"Compliance review failed: {exc}", exc_info=True)
            err_msg = f"Error during AI review: {exc}"
            return {
                "policy_version": self.policy.version,
                "overall_status": "FLAG",
                "amount_match": False,
                "requires_director_approval": False,
                "summary": err_msg,
                "summary_formatted": err_msg,
                "checks": [],
                "raw_result": {"extracted_invoice": {}},
            }


def review_bill_with_ai(
    bill_data: dict[str, Any],
    attachment_paths: list[str] | None = None,
    reference_date: date | datetime | None = None,
) -> dict[str, Any]:
    """Convenience entrypoint using default settings and active policy."""
    return ComplianceReviewer().review_bill(
        bill_data=bill_data,
        attachment_paths=attachment_paths,
        reference_date=reference_date,
    )
