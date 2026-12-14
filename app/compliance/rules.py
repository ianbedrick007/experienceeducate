"""Deterministic financial compliance rules driven entirely by versioned CompliancePolicy YAML."""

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


def _resolve_currency(currency_code: str | None, policy: CompliancePolicy) -> str:
    cleaned = (currency_code or "").strip().upper()
    return cleaned or policy.base_currency


def _resolve_tolerance(
    currency_code: str,
    policy: CompliancePolicy,
    explicit_tolerance: float | None = None,
) -> float:
    if explicit_tolerance is not None:
        return explicit_tolerance
    tol_map = policy.rules.amount_match.tolerances_by_currency
    if currency_code in tol_map:
        return tol_map[currency_code]
    return tol_map.get(policy.base_currency, 2.0)


def validate_mandatory_fields(
    bill_data: dict[str, Any],
    policy: CompliancePolicy | None = None,
) -> dict[str, Any]:
    """Validate required top-level bill metadata fields configured in policy.rules.mandatory_fields."""
    active_policy = policy or load_policy()
    rule = active_policy.rules.mandatory_fields

    if not rule.enabled:
        return {
            "check_id": rule.check_id,
            "label": rule.label,
            "result": "N/A",
            "detail": "Check disabled by policy.",
        }

    missing: list[str] = []
    for spec in rule.required_fields.values():
        found_val: Any = None
        for src_key in spec.source_keys:
            candidate = bill_data.get(src_key)
            if candidate is not None and not (isinstance(candidate, str) and not candidate.strip()):
                found_val = candidate
                break
        if found_val is None:
            missing.append(spec.label)

    if missing:
        return {
            "check_id": rule.check_id,
            "label": rule.label,
            "result": rule.on_violation,
            "detail": f"Missing required fields: {', '.join(missing)}.",
        }
    return {
        "check_id": rule.check_id,
        "label": rule.label,
        "result": "PASS",
        "detail": "All mandatory bill fields are present.",
    }


def validate_amount_match(
    bill_total: float | None,
    extracted_amount: float | None,
    policy: CompliancePolicy | None = None,
    tolerance: float | None = None,
    currency_code: str | None = None,
) -> dict[str, Any]:
    """
    Deterministically compare bill total with extracted invoice amount,
    accepting exact gross match or net-of-WHT match according to policy.rules.amount_match.
    """
    active_policy = policy or load_policy()
    rule = active_policy.rules.amount_match
    wht_rule = active_policy.rules.withholding_tax

    if not rule.enabled:
        return {
            "check_id": rule.check_id,
            "label": rule.label,
            "result": "N/A",
            "detail": "Check disabled by policy.",
            "match": True,
        }

    ccy = _resolve_currency(currency_code, active_policy)
    tol = _resolve_tolerance(ccy, active_policy, tolerance)
    wht_rate = wht_rule.rate

    if bill_total is None:
        return {
            "check_id": rule.check_id,
            "label": rule.label,
            "result": rule.on_missing_bill_total,
            "detail": "Bill total is missing or invalid.",
            "match": False,
        }
    if extracted_amount is None:
        return {
            "check_id": rule.check_id,
            "label": rule.label,
            "result": rule.on_unextracted_invoice_amount,
            "detail": "No total amount could be extracted from attachments to compare.",
            "match": False,
        }

    diff_gross = abs(bill_total - extracted_amount)
    if diff_gross <= tol:
        return {
            "check_id": rule.check_id,
            "label": rule.label,
            "result": "PASS",
            "detail": (
                f"Bill amount ({bill_total:,.2f} {ccy}) matches document gross amount "
                f"({extracted_amount:,.2f} {ccy}) within tolerance."
            ),
            "match": True,
        }

    expected_wht = extracted_amount * wht_rate
    expected_net = extracted_amount - expected_wht
    if rule.allow_net_of_wht and wht_rate > 0:
        diff_net = abs(bill_total - expected_net)
        if diff_net <= tol:
            return {
                "check_id": rule.check_id,
                "label": rule.label,
                "result": "PASS",
                "detail": (
                    f"Amount verified (Net of {wht_rate * 100:.0f}% WHT). "
                    f"Document gross: {extracted_amount:,.2f} {ccy} | "
                    f"WHT: {expected_wht:,.2f} {ccy} | Net bill: {bill_total:,.2f} {ccy}."
                ),
                "match": True,
            }

    wht_clause = (
        f"; does not match {wht_rate * 100:.0f}% WHT net of {expected_net:,.2f} {ccy}"
        if rule.allow_net_of_wht and wht_rate > 0
        else ""
    )
    return {
        "check_id": rule.check_id,
        "label": rule.label,
        "result": rule.on_mismatch,
        "detail": (
            f"Amount mismatch! Bill specifies {bill_total:,.2f} {ccy} but document specifies "
            f"{extracted_amount:,.2f} {ccy} (diff: {diff_gross:,.2f} {ccy}{wht_clause})."
        ),
        "match": False,
    }


def validate_invoice_recency(
    invoice_date_str: str | None,
    policy: CompliancePolicy | None = None,
    max_days: int | None = None,
    reference_date: date | datetime | None = None,
) -> dict[str, Any]:
    """Verify invoice date recency according to policy.rules.invoice_recency."""
    active_policy = policy or load_policy()
    rule = active_policy.rules.invoice_recency
    limit_days = max_days if max_days is not None else rule.max_age_days
    label = f"{rule.label} (<={limit_days} Days)"

    if not rule.enabled:
        return {
            "check_id": rule.check_id,
            "label": label,
            "result": "N/A",
            "detail": "Check disabled by policy.",
        }

    if not invoice_date_str:
        return {
            "check_id": rule.check_id,
            "label": label,
            "result": rule.on_missing_or_unparsed,
            "detail": "Invoice date not identified in document.",
        }

    parsed = parse_flexible_date(invoice_date_str)
    if not parsed:
        return {
            "check_id": rule.check_id,
            "label": label,
            "result": rule.on_missing_or_unparsed,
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
        if rule.allow_future_dates:
            return {
                "check_id": rule.check_id,
                "label": label,
                "result": "PASS",
                "detail": f"Future invoice date {invoice_date_str} permitted by policy.",
            }
        return {
            "check_id": rule.check_id,
            "label": label,
            "result": rule.on_violation,
            "detail": f"Future invoice date detected: {invoice_date_str}.",
        }

    if age_days <= limit_days:
        return {
            "check_id": rule.check_id,
            "label": label,
            "result": "PASS",
            "detail": (
                f"Invoice date {invoice_date_str} is {age_days} day(s) old "
                f"(within {limit_days} days limit)."
            ),
        }

    return {
        "check_id": rule.check_id,
        "label": label,
        "result": rule.on_violation,
        "detail": (
            f"Invoice is older than {limit_days} days ({age_days} days old: {invoice_date_str}). "
            "Requires justification."
        ),
    }


def validate_director_threshold(
    bill_total: float | None,
    policy: CompliancePolicy | None = None,
    threshold: float | None = None,
    currency_code: str | None = None,
    exchange_rate: float | None = None,
) -> dict[str, Any]:
    """
    Evaluate high-value Director Approval threshold across multi-currency maps
    with exchangeRate fallback into base_currency.
    """
    active_policy = policy or load_policy()
    rule = active_policy.rules.director_threshold
    ccy = _resolve_currency(currency_code, active_policy)
    base_ccy = active_policy.base_currency

    if not rule.enabled:
        return {
            "check_id": rule.check_id,
            "label": rule.label,
            "result": "N/A",
            "detail": "Check disabled by policy.",
            "requires_director": False,
        }

    # 1. Direct per-currency threshold match (or explicit override)
    if threshold is not None or ccy in rule.thresholds_by_currency:
        limit = (
            threshold if threshold is not None else rule.thresholds_by_currency[ccy]
        )
        label = f"{rule.label} (>={limit:,.0f} {ccy})"
        if bill_total is not None and bill_total >= limit:
            return {
                "check_id": rule.check_id,
                "label": label,
                "result": rule.on_threshold_met,
                "detail": (
                    f"Bill amount ({bill_total:,.2f} {ccy}) is >= {limit:,.0f} {ccy}. "
                    "Flagged for Director Approval after Finance Manager."
                ),
                "requires_director": True,
            }
        return {
            "check_id": rule.check_id,
            "label": label,
            "result": "PASS",
            "detail": f"Bill amount ({bill_total or 0.0:,.2f} {ccy}) is below {limit:,.0f} {ccy} threshold.",
            "requires_director": False,
        }

    # 2. Fallback: Convert foreign currency to base_currency using exchangeRate
    fx = clean_numerical_value(exchange_rate)
    base_limit = rule.thresholds_by_currency.get(base_ccy)
    if (
        bill_total is not None
        and base_limit is not None
        and fx is not None
        and fx > 0
        and not (ccy != base_ccy and fx == 1.0)
    ):
        converted_total = bill_total * fx
        label = f"{rule.label} (>={base_limit:,.0f} {base_ccy})"
        if converted_total >= base_limit:
            return {
                "check_id": rule.check_id,
                "label": label,
                "result": rule.on_threshold_met,
                "detail": (
                    f"Converted bill amount ({bill_total:,.2f} {ccy} @ {fx:,.4f} = "
                    f"{converted_total:,.2f} {base_ccy}) is >= {base_limit:,.0f} {base_ccy}. "
                    "Flagged for Director Approval after Finance Manager."
                ),
                "requires_director": True,
            }
        return {
            "check_id": rule.check_id,
            "label": label,
            "result": "PASS",
            "detail": (
                f"Converted bill amount ({bill_total:,.2f} {ccy} @ {fx:,.4f} = "
                f"{converted_total:,.2f} {base_ccy}) is below {base_limit:,.0f} {base_ccy} threshold."
            ),
            "requires_director": False,
        }

    # 3. Unknown currency without valid exchangeRate -> flag for manual review
    return {
        "check_id": rule.check_id,
        "label": f"{rule.label} ({ccy})",
        "result": rule.on_unknown_currency,
        "detail": (
            f"No threshold configured for currency '{ccy}' and no valid exchangeRate "
            f"provided to convert into {base_ccy}."
        ),
        "requires_director": False,
    }


def validate_wht_calculation(
    gross: float | None,
    wht: float | None,
    policy: CompliancePolicy | None = None,
    rate: float | None = None,
    tolerance: float | None = None,
    currency_code: str | None = None,
) -> dict[str, Any]:
    """Verify Withholding Tax arithmetic according to policy.rules.withholding_tax."""
    active_policy = policy or load_policy()
    rule = active_policy.rules.withholding_tax
    active_rate = rate if rate is not None else rule.rate
    ccy = _resolve_currency(currency_code, active_policy)
    tol = _resolve_tolerance(ccy, active_policy, tolerance)
    pct = active_rate * 100
    label = f"{rule.label} (WHT {pct:.0f}%)"

    if not rule.enabled:
        return {
            "check_id": rule.check_id,
            "label": label,
            "result": "N/A",
            "detail": "Check disabled by policy.",
        }

    if gross is None or wht is None or wht == 0:
        return {
            "check_id": rule.check_id,
            "label": label,
            "result": "N/A",
            "detail": "No WHT line applied or applicable.",
        }

    expected_wht = gross * active_rate
    if abs(expected_wht - wht) <= tol:
        return {
            "check_id": rule.check_id,
            "label": label,
            "result": "PASS",
            "detail": f"WHT line ({wht:,.2f}) accurately matches {pct:.0f}% of gross ({gross:,.2f}).",
        }
    return {
        "check_id": rule.check_id,
        "label": label,
        "result": rule.on_violation,
        "detail": (
            f"WHT calculation error: {wht:,.2f} charged, "
            f"but {pct:.0f}% of {gross:,.2f} is {expected_wht:,.2f}."
        ),
    }


def validate_business_class(
    business_class: str | None,
    policy: CompliancePolicy | None = None,
) -> dict[str, Any]:
    """Validate business class against policy.rules.business_class.allowed_classes."""
    active_policy = policy or load_policy()
    rule = active_policy.rules.business_class

    if not rule.enabled:
        return {
            "check_id": rule.check_id,
            "label": rule.label,
            "result": "N/A",
            "detail": "Check disabled by policy.",
        }

    allowed = [c.upper() for c in rule.allowed_classes]
    if not business_class or not str(business_class).strip():
        return {
            "check_id": rule.check_id,
            "label": rule.label,
            "result": "N/A",
            "detail": "Business class field not provided on top-level bill metadata.",
        }

    normalized = str(business_class).strip().upper()
    if normalized in allowed:
        return {
            "check_id": rule.check_id,
            "label": rule.label,
            "result": "PASS",
            "detail": f"Business class '{normalized}' is permitted ({', '.join(allowed)}).",
        }
    return {
        "check_id": rule.check_id,
        "label": rule.label,
        "result": rule.on_violation,
        "detail": (
            f"Unrecognized business class '{business_class}'. "
            f"Allowed: {', '.join(rule.allowed_classes)}."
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
    patterns = active_policy.fiscal_email_patterns
    if not patterns:
        return False
    return any(re.search(pattern, text, re.IGNORECASE) for pattern in patterns)


def _resolve_llm_check(
    llm_checks: dict[str, dict[str, Any]],
    *,
    check_id: str,
    llm_check_id: str,
    label: str,
    default_result: str,
    default_detail: str,
    on_violation: str | None = None,
) -> dict[str, Any]:
    """Merge an LLM-reported check with policy severity configuration."""
    found = llm_checks.get(llm_check_id) or llm_checks.get(check_id)
    if not found:
        return {
            "check_id": check_id,
            "label": label,
            "result": default_result,
            "detail": default_detail,
        }
    result = str(found.get("result") or default_result).upper()
    if on_violation and result in ("FLAG", "FAIL"):
        # Allow policy to govern whether qualitative violation is FLAG vs FAIL
        if on_violation == "FLAG" and result == "FAIL":
            result = "FLAG"
        elif on_violation == "FAIL" and result == "FLAG" and llm_check_id == "C3":
            result = "FAIL"
    return {
        "check_id": found.get("check_id") or check_id,
        "label": found.get("label") or label,
        "result": result,
        "detail": str(found.get("detail") or default_detail),
    }


def evaluate_compliance_suite(
    bill_data: dict[str, Any],
    llm_result: dict[str, Any],
    policy: CompliancePolicy | None = None,
    reference_date: date | datetime | None = None,
) -> dict[str, Any]:
    """
    Combine LLM document entity extraction with deterministic YAML-configured policy checks
    to produce the authoritative compliance status (PASS | FLAG | REJECT).
    """
    active_policy = policy or load_policy()
    rules = active_policy.rules

    bill_total = clean_numerical_value(bill_data.get("total"))
    currency_code = bill_data.get("currencyCode") or active_policy.base_currency
    exchange_rate = clean_numerical_value(bill_data.get("exchangeRate"))

    extracted_inv = llm_result.get("extracted_invoice") or {}
    if not isinstance(extracted_inv, dict):
        extracted_inv = {}

    extracted_amt = clean_numerical_value(extracted_inv.get("invoice_amount"))
    inv_date = extracted_inv.get("invoice_date")
    ura_ref = extracted_inv.get("ura_reference") or extracted_inv.get("fiscal_document_number")

    llm_checks = {
        str(c.get("check_id")): c
        for c in (llm_result.get("checks") or [])
        if isinstance(c, dict) and c.get("check_id")
    }

    merged_checks: list[dict[str, Any]] = []

    if rules.mandatory_fields.enabled:
        merged_checks.append(validate_mandatory_fields(bill_data, policy=active_policy))

    if rules.ura_efris.enabled:
        merged_checks.append(
            _resolve_llm_check(
                llm_checks,
                check_id=rules.ura_efris.check_id,
                llm_check_id=rules.ura_efris.llm_check_id,
                label=rules.ura_efris.label,
                default_result="PASS" if ura_ref else rules.ura_efris.on_missing_default,
                default_detail=f"URA Ref: {ura_ref or 'Not Found'}",
            )
        )

    chk_amount = validate_amount_match(
        bill_total,
        extracted_amt,
        policy=active_policy,
        currency_code=currency_code,
    )
    if rules.amount_match.enabled:
        merged_checks.append(chk_amount)

    if rules.vendor_consistency.enabled:
        merged_checks.append(
            _resolve_llm_check(
                llm_checks,
                check_id=rules.vendor_consistency.check_id,
                llm_check_id=rules.vendor_consistency.llm_check_id,
                label=rules.vendor_consistency.label,
                default_result="PASS",
                default_detail="Vendor name checked.",
                on_violation=rules.vendor_consistency.on_violation,
            )
        )

    if rules.invoice_recency.enabled:
        merged_checks.append(
            validate_invoice_recency(
                inv_date, policy=active_policy, reference_date=reference_date
            )
        )

    if rules.documentation_completeness.enabled:
        merged_checks.append(
            _resolve_llm_check(
                llm_checks,
                check_id=rules.documentation_completeness.check_id,
                llm_check_id=rules.documentation_completeness.llm_check_id,
                label=rules.documentation_completeness.label,
                default_result="PASS",
                default_detail="Documentation validated.",
            )
        )

    chk_director = validate_director_threshold(
        bill_total,
        policy=active_policy,
        currency_code=currency_code,
        exchange_rate=exchange_rate,
    )
    if rules.director_threshold.enabled:
        merged_checks.append(chk_director)

    if rules.business_class.enabled:
        business_class_val: Any = None
        for src_key in rules.business_class.source_keys:
            if bill_data.get(src_key):
                business_class_val = bill_data.get(src_key)
                break
        if business_class_val:
            merged_checks.append(
                validate_business_class(str(business_class_val), policy=active_policy)
            )

    has_fail = any(c.get("result") == "FAIL" for c in merged_checks)
    has_flag = any(c.get("result") == "FLAG" for c in merged_checks)
    requires_director = bool(chk_director.get("requires_director", False))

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
        "amount_match": bool(chk_amount.get("match", False)),
        "requires_director_approval": requires_director,
        "summary": summary,
        "comment": llm_result.get("comment") or "",
        "checks": merged_checks,
        "extracted_invoice": extracted_inv,
    }
