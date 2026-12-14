"""Hybrid AI + deterministic compliance reviewer driven by versioned CompliancePolicy YAML."""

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
    """Dynamically render the multimodal AI system prompt strictly from enabled YAML rules."""
    r = policy.rules
    rule_sections: list[str] = []
    json_check_specs: list[str] = []
    idx = 1

    if r.mandatory_fields.enabled:
        field_labels = ", ".join(f.label for f in r.mandatory_fields.required_fields.values())
        rule_sections.append(
            f"{idx}. {r.mandatory_fields.label.upper()} (on violation: {r.mandatory_fields.on_violation}):\n"
            f"   - Required metadata: {field_labels}.\n"
            f"   - {r.mandatory_fields.prompt_guidance}"
        )
        idx += 1

    if r.ura_efris.enabled:
        rule_sections.append(
            f"{idx}. {r.ura_efris.label.upper()} "
            f"(vendor payment missing: {r.ura_efris.on_vendor_payment_missing}; "
            f"other missing: {r.ura_efris.on_missing_default}):\n"
            f"   - {r.ura_efris.prompt_guidance}"
        )
        json_check_specs.append(
            f'    {{"check_id": "{r.ura_efris.llm_check_id}", "label": "{r.ura_efris.label}", '
            f'"result": "PASS" | "FLAG" | "FAIL" | "N/A", "detail": "..."}}'
        )
        idx += 1

    if r.amount_match.enabled:
        tol_parts = ", ".join(
            f"{ccy} ±{val:,.2f}" for ccy, val in r.amount_match.tolerances_by_currency.items()
        )
        wht_note = (
            f" (supports net of {r.withholding_tax.rate * 100:.0f}% WHT)"
            if r.amount_match.allow_net_of_wht
            else ""
        )
        rule_sections.append(
            f"{idx}. {r.amount_match.label.upper()} (on mismatch: {r.amount_match.on_mismatch}; "
            f"tolerances: {tol_parts}){wht_note}:\n"
            f"   - {r.amount_match.prompt_guidance}"
        )
        json_check_specs.append(
            f'    {{"check_id": "{r.amount_match.llm_check_id}", "label": "{r.amount_match.label}", '
            f'"result": "PASS" | "FLAG" | "FAIL", "detail": "..."}}'
        )
        idx += 1

    if r.vendor_consistency.enabled:
        rule_sections.append(
            f"{idx}. {r.vendor_consistency.label.upper()} (on discrepancy: {r.vendor_consistency.on_violation}):\n"
            f"   - {r.vendor_consistency.prompt_guidance}"
        )
        json_check_specs.append(
            f'    {{"check_id": "{r.vendor_consistency.llm_check_id}", "label": "{r.vendor_consistency.label}", '
            f'"result": "PASS" | "FLAG" | "FAIL", "detail": "..."}}'
        )
        idx += 1

    if r.invoice_recency.enabled:
        rule_sections.append(
            f"{idx}. {r.invoice_recency.label.upper()} (max age: {r.invoice_recency.max_age_days} days; "
            f"on violation: {r.invoice_recency.on_violation}):\n"
            f"   - {r.invoice_recency.prompt_guidance}"
        )
        idx += 1

    if r.documentation_completeness.enabled:
        doc_lines: list[str] = []
        for cat in r.documentation_completeness.categories.values():
            docs = (
                ", ".join(cat.required_documents)
                if cat.required_documents
                else "No receipt required"
            )
            note_suffix = f" ({cat.notes})" if cat.notes else ""
            doc_lines.append(
                f"   - {cat.label.upper()} [missing -> {cat.on_missing}]: {docs}.{note_suffix}"
            )
        docs_block = "\n".join(doc_lines)
        rule_sections.append(
            f"{idx}. {r.documentation_completeness.label.upper()} "
            f"(on missing mandatory docs: {r.documentation_completeness.on_violation}):\n"
            f"   - {r.documentation_completeness.prompt_guidance}\n{docs_block}"
        )
        json_check_specs.append(
            f'    {{"check_id": "{r.documentation_completeness.llm_check_id}", '
            f'"label": "{r.documentation_completeness.label}", '
            f'"result": "PASS" | "FLAG" | "FAIL", "detail": "..."}}'
        )
        idx += 1

    if r.business_class.enabled:
        classes_str = "/".join(r.business_class.allowed_classes)
        rule_sections.append(
            f"{idx}. {r.business_class.label.upper()} (allowed: {classes_str}; "
            f"on violation: {r.business_class.on_violation}):\n"
            f"   - {r.business_class.prompt_guidance}"
        )
        idx += 1

    if r.withholding_tax.enabled:
        pct = r.withholding_tax.rate * 100
        rule_sections.append(
            f"{idx}. {r.withholding_tax.label.upper()} (rate: {pct:.0f}%; "
            f"on error: {r.withholding_tax.on_violation}):\n"
            f"   - {r.withholding_tax.prompt_guidance}"
        )
        json_check_specs.append(
            f'    {{"check_id": "{r.withholding_tax.llm_check_id}", "label": "{r.withholding_tax.label}", '
            f'"result": "PASS" | "FLAG" | "FAIL" | "N/A", "detail": "..."}}'
        )
        idx += 1

    if r.director_threshold.enabled:
        thresh_parts = " / ".join(
            f"{ccy} {amt:,.0f}"
            for ccy, amt in r.director_threshold.thresholds_by_currency.items()
        )
        rule_sections.append(
            f"{idx}. {r.director_threshold.label.upper()} (>= {thresh_parts}; "
            f"action: {r.director_threshold.on_threshold_met}):\n"
            f"   - {r.director_threshold.prompt_guidance}"
        )
        json_check_specs.append(
            f'    {{"check_id": "{r.director_threshold.llm_check_id}", '
            f'"label": "{r.director_threshold.label}", '
            f'"result": "PASS" | "FLAG" | "N/A", "detail": "..."}}'
        )

    rules_text = "\n".join(rule_sections)
    checks_json_block = ",\n".join(json_check_specs)
    d = policy.decision_rules

    return f"""You are a senior finance review assistant for {policy.organization} (Policy: {policy.version}, v{policy.semantic_version}, effective {policy.effective_date}).
You will receive bill details AND the actual attached documents (URA e-invoices, purchase orders, delivery notes, receipts, cash receiver forms, etc.). Read each document carefully and cross-check against the bill data according to {policy.organization} financial compliance rules.

Compliance Rules & Checks:
{rules_text}

Decision Rules:
- PASS: {d.pass_rule}
- FLAG: {d.flag}
- REJECT: {d.reject}

Output Format:
Return ONLY valid JSON (no markdown formatting, no code fences):
{{
  "overall_status": "PASS" | "FLAG" | "REJECT",
  "amount_match": true | false,
  "requires_director_approval": true | false,
  "summary": "1-3 sentence executive review summary explaining the decision.",
  "comment": "If overall_status is PASS, write 'Passed'. If FLAG or REJECT, write a concise 1-3 line explanation (max 3 lines) of why it was flagged or rejected.",
  "extracted_invoice": {{
    "vendor_name": "...",
    "invoice_amount": 0.0,
    "invoice_date": "YYYY-MM-DD",
    "ura_reference": "..."
  }},
  "checks": [
{checks_json_block}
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


def format_review_comment(
    overall_status: str,
    summary: str = "",
    checks: list[dict[str, Any]] | None = None,
    ai_comment: str = "",
) -> str:
    """
    Build a concise 3-line max comment for the Bill Reviews 'comments' column.
    Returns 'Passed' when overall_status is PASS.
    """
    status = (overall_status or "").strip().upper()
    if status == "PASS":
        return "Passed"

    lines: list[str] = []

    cleaned_ai = (ai_comment or "").strip()
    if cleaned_ai and cleaned_ai.lower() != "passed":
        for line in cleaned_ai.splitlines():
            stripped = line.strip()
            if stripped:
                lines.append(stripped)

    for chk in checks or []:
        if not isinstance(chk, dict):
            continue
        if chk.get("result") in ("FAIL", "FLAG"):
            detail = str(chk.get("detail") or chk.get("label") or "").strip()
            if detail and all(detail not in existing for existing in lines):
                lines.append(detail)
        if len(lines) >= 3:
            break

    if not lines and summary:
        for line in summary.splitlines():
            stripped = line.strip()
            if stripped:
                lines.append(stripped)
            if len(lines) >= 3:
                break

    if not lines:
        return f"{status or 'FLAG'}: Requires finance review."

    return "\n".join(lines[:3])


class ComplianceReviewer:
    """Orchestrates multimodal AI document inspection + deterministic YAML policy enforcement."""

    def __init__(
        self,
        settings: Settings | None = None,
        openrouter_client: OpenRouterClient | None = None,
        policy: CompliancePolicy | None = None,
    ) -> None:
        self.settings = settings or get_settings()
        self.openrouter = openrouter_client or OpenRouterClient(self.settings)
        self.policy = policy or load_policy(
            self.settings.COMPLIANCE_POLICY_VERSION or None,
            policies_dir=self.settings.COMPLIANCE_POLICY_DIR,
        )

    def review_bill(
        self,
        bill_data: dict[str, Any],
        attachment_paths: list[str] | None = None,
        reference_date: date | datetime | None = None,
    ) -> dict[str, Any]:
        """Run compliance review on an ApprovalMax bill and its downloaded attachments."""
        if not self.openrouter.is_configured:
            bill_total = clean_numerical_value(bill_data.get("total"))
            currency_code = bill_data.get("currencyCode") or self.policy.base_currency
            exchange_rate = clean_numerical_value(bill_data.get("exchangeRate"))

            checks: list[dict[str, Any]] = []
            if self.policy.rules.mandatory_fields.enabled:
                checks.append(validate_mandatory_fields(bill_data, policy=self.policy))

            chk_dir = validate_director_threshold(
                bill_total,
                policy=self.policy,
                currency_code=currency_code,
                exchange_rate=exchange_rate,
            )
            if self.policy.rules.director_threshold.enabled:
                checks.append(chk_dir)

            msg = "AI Review Skipped: No OPENROUTER_API_KEY provided."
            return {
                "policy_version": self.policy.version,
                "overall_status": "FLAG",
                "amount_match": False,
                "requires_director_approval": bool(chk_dir.get("requires_director", False)),
                "summary": msg,
                "summary_formatted": msg,
                "comment": format_review_comment("FLAG", msg, checks),
                "checks": checks,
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
                "comment": format_review_comment(
                    validated["overall_status"],
                    validated["summary"],
                    validated["checks"],
                    ai_comment=str(validated.get("comment") or ""),
                ),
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
                "comment": format_review_comment("FLAG", err_msg),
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
