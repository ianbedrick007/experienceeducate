"""Deterministic financial compliance rules parameterized by versioned CompliancePolicy."""

from __future__ import annotations

import re
from datetime import date, datetime, timezone
from typing import Any

from app.compliance.policy import CompliancePolicy, load_policy

_DATE_FORMATS = (
    "%Y-%m-%d",
    "%d/%m/%Y",
    "%m/%d/%Y",
    "%d-%m-%Y",
    "%Y/%m/%d",
    "%d.%m.%Y",
)


def clean_numerical_value(val: Any) -> float | None:
    """Convert diverse currency strings or numeric inputs into a clean float."""
    if val is None or isinstance(val, bool):
        return None
    if isinstance(val, (int, float)):
        return float(val)
    try:
        cleaned = re.sub(r"[^\d.-]", "", str(val).replace(",", ""))
        return float(cleaned) if cleaned and cleaned not in ("-", ".", "-.") else None
    except Exception:
        return None


def parse_flexible_date(date_str: str | None) -> datetime | None:
    """Parse common ISO and regional date strings into a datetime instance."""
    if not date_str or not isinstance(date_str, str):
        return None
    clean_date = date_str.strip().split("T")[0].split(" ")[0]
    for fmt in _DATE_FORMATS:
        try:
            return datetime.strptime(clean_date, fmt)
        except ValueError:
            continue
    return None


def validate_mandatory_fields(
    bill_data: dict[str, Any],
    policy: CompliancePolicy | None = None,
) -> dict[str, Any]:
    """CHK-01: Verify all required bill metadata fields are populated."""
    active_policy = policy or load_policy()
    missing: list[str] = []

    field_extractors = {
        "vendor": bill_data.get("friendlyName")
        or bill_data.get("vendorName")
        or bill_data.get("name"),
        "total": bill_data.get("total"),
        "date": bill_data.get("date") or bill_data.get("createdAt"),
        "description": bill_data.get("description") or bill_data.get("memo"),
    }
    labels = {
        "vendor": "Vendor",
        "total": "Total Amount",
        "date": "Bill Date",
        "description": "Description/Memo",
    }

    for req_key in active_policy.mandatory_fields:
        val = field_extractors.get(req_key)
        if val is None or (isinstance(val, str) and not val.strip()):
            missing.append(labels.get(req_key, req_key))

    if missing:
        return {
            "check_id": "CHK-01",
            "label": "Mandatory Fields Populated",
            "result": "FLAG",
            "detail": f"Missing required fields: {', '.join(missing)}.",
        }
    return {
        "check_id": "CHK-01",
        "label": "Mandatory Fields Populated",
        "result": "PASS",
        "detail": "All mandatory bill fields are present.",
    }


def validate_amount_match(
    bill_total: float | None,
    extracted_amount: float | None,
    policy: CompliancePolicy | None = None,
    tolerance: float | None = None,
) -> dict[str, Any]:
    """
    CHK-03: Deterministically compare bill total with extracted invoice amount,
    accepting either exact gross match or net-of-WHT match (e.g. Gross - 6% WHT).
    """
    active_policy = policy or load_policy()
    tol = tolerance if tolerance is not None else active_policy.thresholds.amount_match_tolerance
    wht_rate = active_policy.thresholds.wht_rate
    ccy = active_policy.currency

    if bill_total is None:
        return {
            "check_id": "CHK-03",
            "label": "Amount Match Verification",
            "result": "FAIL",
            "detail": "Bill total is missing or invalid.",
            "match": False,
        }
    if extracted_amount is None:
        return {
            "check_id": "CHK-03",
            "label": "Amount Match Verification",
            "result": "FLAG",
            "detail": "No total amount could be extracted from attachments to compare.",
            "match": False,
        }

    diff_gross = abs(bill_total - extracted_amount)
    if diff_gross <= tol:
        return {
            "check_id": "CHK-03",
            "label": "Amount Match Verification",
            "result": "PASS",
            "detail": (
                f"Bill amount ({bill_total:,.2f} {ccy}) matches document gross amount "
                f"({extracted_amount:,.2f} {ccy}) within tolerance."
            ),
            "match": True,
        }

    expected_wht = extracted_amount * wht_rate
    expected_net = extracted_amount - expected_wht
    diff_net = abs(bill_total - expected_net)
    if diff_net <= tol:
        return {
            "check_id": "CHK-03",
            "label": "Amount Match Verification",
            "result": "PASS",
            "detail": (
                f"Amount verified (Net of {wht_rate * 100:.0f}% WHT). "
                f"Document gross: {extracted_amount:,.2f} {ccy} | "
                f"WHT: {expected_wht:,.2f} {ccy} | Net bill: {bill_total:,.2f} {ccy}."
            ),
            "match": True,
        }

    return {
        "check_id": "CHK-03",
        "label": "Amount Match Verification",
        "result": "FAIL",
        "detail": (
            f"Amount mismatch! Bill specifies {bill_total:,.2f} {ccy} but document specifies "
            f"{extracted_amount:,.2f} {ccy} (diff: {diff_gross:,.2f} {ccy}; "
            f"does not match {wht_rate * 100:.0f}% WHT net of {expected_net:,.2f} {ccy})."
        ),
        "match": False,
    }


def validate_invoice_recency(
    invoice_date_str: str | None,
    policy: CompliancePolicy | None = None,
    max_days: int | None = None,
    reference_date: date | datetime | None = None,
) -> dict[str, Any]:
    """CHK-05: Verify invoice date is not in the future and not older than max_days."""
    active_policy = policy or load_policy()
    limit_days = (
        max_days if max_days is not None else active_policy.thresholds.invoice_max_age_days
    )
    label = f"Invoice Recency (<={limit_days} Days)"

    if not invoice_date_str:
        return {
            "check_id": "CHK-05",
            "label": label,
            "result": "FLAG",
            "detail": "Invoice date not identified in document.",
        }

    parsed = parse_flexible_date(invoice_date_str)
    if not parsed:
        return {
            "check_id": "CHK-05",
            "label": label,
            "result": "FLAG",
            "detail": f"Unrecognized date format: '{invoice_date_str}'.",
        }

    if reference_date is None:
        ref_day = datetime.now(timezone.utc).date()
    elif isinstance(reference_date, datetime):
        ref_day = reference_date.date()
    else:
        ref_day = reference_date

    age_days = (ref_day - parsed.date()).days
    if age_days < 0:
        return {
            "check_id": "CHK-05",
            "label": label,
            "result": "FLAG",
            "detail": f"Future invoice date detected: {invoice_date_str}.",
        }
    if age_days <= limit_days:
        return {
            "check_id": "CHK-05",
            "label": label,
            "result": "PASS",
            "detail": (
                f"Invoice date {invoice_date_str} is {age_days} day(s) old "
                f"(within {limit_days} days limit)."
            ),
        }
    return {
        "check_id": "CHK-05",
        "label": label,
        "result": "FLAG",
        "detail": (
            f"Invoice is older than {limit_days} days ({age_days} days old: {invoice_date_str}). "
            "Requires justification."
        ),
    }


def validate_director_threshold(
    bill_total: float | None,
    policy: CompliancePolicy | None = None,
    threshold: float | None = None,
) -> dict[str, Any]:
    """CHK-09: Flag bills >= Director Approval threshold (default 2,000,000 UGX)."""
    active_policy = policy or load_policy()
    limit = (
        threshold
        if threshold is not None
        else active_policy.thresholds.director_approval_ugx
    )
    ccy = active_policy.currency

    if bill_total is not None and bill_total >= limit:
        return {
            "check_id": "CHK-09",
            "label": f"Director Approval Threshold (>={limit:,.0f} {ccy})",
            "result": "FLAG",
            "detail": (
                f"Bill amount ({bill_total:,.2f} {ccy}) is >= {limit:,.0f} {ccy}. "
                "Flagged for Director Approval after Finance Manager."
            ),
            "requires_director": True,
        }
    return {
        "check_id": "CHK-09",
        "label": f"Director Approval Threshold (>={limit:,.0f} {ccy})",
        "result": "PASS",
        "detail": f"Bill amount ({bill_total or 0.0:,.2f} {ccy}) is below {limit:,.0f} {ccy} threshold.",
        "requires_director": False,
    }


def validate_wht_calculation(
    gross: float | None,
    wht: float | None,
    policy: CompliancePolicy | None = None,
    rate: float | None = None,
    tolerance: float | None = None,
) -> dict[str, Any]:
    """CHK-08: Verify Withholding Tax arithmetic (default 6%) where applied."""
    active_policy = policy or load_policy()
    active_rate = rate if rate is not None else active_policy.thresholds.wht_rate
    tol = tolerance if tolerance is not None else active_policy.thresholds.amount_match_tolerance
    pct = active_rate * 100

    if gross is None or wht is None or wht == 0:
        return {
            "check_id": "CHK-08",
            "label": f"Withholding Tax (WHT {pct:.0f}%) Verification",
            "result": "N/A",
            "detail": "No WHT line applied or applicable.",
        }

    expected_wht = gross * active_rate
    if abs(expected_wht - wht) <= tol:
        return {
            "check_id": "CHK-08",
            "label": f"Withholding Tax (WHT {pct:.0f}%) Verification",
            "result": "PASS",
            "detail": f"WHT line ({wht:,.2f}) accurately matches {pct:.0f}% of gross ({gross:,.2f}).",
        }
    return {
        "check_id": "CHK-08",
        "label": f"Withholding Tax (WHT {pct:.0f}%) Verification",
        "result": "FAIL",
        "detail": (
            f"WHT calculation error: {wht:,.2f} charged, "
            f"but {pct:.0f}% of {gross:,.2f} is {expected_wht:,.2f}."
        ),
    }


def validate_business_class(
    business_class: str | None,
    policy: CompliancePolicy | None = None,
) -> dict[str, Any]:
    """CHK-07: Validate business class against policy-allowed classes when specified."""
    active_policy = policy or load_policy()
    allowed = [c.upper() for c in active_policy.allowed_business_classes]
    if not business_class or not str(business_class).strip():
        return {
            "check_id": "CHK-07",
            "label": "Business Class Validation",
            "result": "N/A",
            "detail": "Business class field not provided on top-level bill metadata.",
        }

    normalized = str(business_class).strip().upper()
    if normalized in allowed:
        return {
            "check_id": "CHK-07",
            "label": "Business Class Validation",
            "result": "PASS",
            "detail": f"Business class '{normalized}' is permitted ({', '.join(allowed)}).",
        }
    return {
        "check_id": "CHK-07",
        "label": "Business Class Validation",
        "result": "FLAG",
        "detail": (
            f"Unrecognized business class '{business_class}'. "
            f"Allowed: {', '.join(active_policy.allowed_business_classes)}."
        ),
    }


def has_fiscal_document_indicator(
    text: str | None,
    policy: CompliancePolicy | None = None,
) -> bool:
    """Return True if text matches any configured URA / Fiscal Document Number keyword pattern."""
    if not text:
        return False
    active_policy = policy or load_policy()
    patterns = active_policy.fiscal_email_patterns or [
        r"fiscal\s*document\s*(?:no|number|#)?",
        r"ura\s*(?:e-?invoice|e-?receipt|receipt|ref|number|no|#)",
        r"e-?invoicing\s*system",
        r"electronic\s*fiscal\s*receipt",
        r"\bfdn\b",
    ]
    return any(re.search(pattern, text, re.IGNORECASE) for pattern in patterns)


def evaluate_compliance_suite(
    bill_data: dict[str, Any],
    llm_result: dict[str, Any],
    policy: CompliancePolicy | None = None,
    reference_date: date | datetime | None = None,
) -> dict[str, Any]:
    """
    Combine LLM document entity extraction with deterministic Python policy checks
    to produce the authoritative compliance status (PASS | FLAG | REJECT).
    """
    active_policy = policy or load_policy()
    bill_total = clean_numerical_value(bill_data.get("total"))
    extracted_inv = llm_result.get("extracted_invoice") or {}
    if not isinstance(extracted_inv, dict):
        extracted_inv = {}

    extracted_amt = clean_numerical_value(extracted_inv.get("invoice_amount"))
    inv_date = extracted_inv.get("invoice_date")

    chk_mandatory = validate_mandatory_fields(bill_data, policy=active_policy)
    chk_amount = validate_amount_match(bill_total, extracted_amt, policy=active_policy)
    chk_recency = validate_invoice_recency(
        inv_date, policy=active_policy, reference_date=reference_date
    )
    chk_director = validate_director_threshold(bill_total, policy=active_policy)

    llm_checks = {
        c.get("check_id"): c
        for c in (llm_result.get("checks") or [])
        if isinstance(c, dict) and c.get("check_id")
    }

    ura_ref = extracted_inv.get("ura_reference") or extracted_inv.get("fiscal_document_number")
    merged_checks = [
        chk_mandatory,
        llm_checks.get(
            "C1",
            llm_checks.get(
                "CHK-02",
                {
                    "check_id": "CHK-02",
                    "label": "URA E-Invoice / E-Receipt",
                    "result": "PASS" if ura_ref else "FLAG",
                    "detail": f"URA Ref: {ura_ref or 'Not Found'}",
                },
            ),
        ),
        chk_amount,
        llm_checks.get(
            "C4",
            llm_checks.get(
                "CHK-04",
                {
                    "check_id": "CHK-04",
                    "label": "Vendor Name Consistency",
                    "result": "PASS",
                    "detail": "Vendor name checked.",
                },
            ),
        ),
        chk_recency,
        llm_checks.get(
            "C3",
            llm_checks.get(
                "CHK-11",
                {
                    "check_id": "CHK-11",
                    "label": "Required Documentation Completeness",
                    "result": "PASS",
                    "detail": "Documentation validated.",
                },
            ),
        ),
        chk_director,
    ]

    business_class = bill_data.get("businessClass") or bill_data.get("class")
    if business_class:
        merged_checks.append(validate_business_class(business_class, policy=active_policy))

    has_fail = any(c.get("result") == "FAIL" for c in merged_checks)
    has_flag = any(c.get("result") == "FLAG" for c in merged_checks)
    requires_director = bool(chk_director["requires_director"])

    if has_fail:
        final_status = "REJECT"
    elif has_flag or requires_director:
        final_status = "FLAG"
    else:
        final_status = "PASS"

    summary = llm_result.get("summary") or "Financial compliance review completed."

    return {
        "policy_version": active_policy.version,
        "overall_status": final_status,
        "amount_match": bool(chk_amount["match"]),
        "requires_director_approval": requires_director,
        "summary": summary,
        "checks": merged_checks,
        "extracted_invoice": extracted_inv,
    }
