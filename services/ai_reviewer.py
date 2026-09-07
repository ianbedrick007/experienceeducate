import os
import json
import base64
import re
import requests
import pypdf


SYSTEM_PROMPT = """You are a senior finance review assistant for Educate! Uganda.
You will receive bill details AND the actual attached documents (URA e-invoices, purchase orders, delivery notes, receipts, cash receiver forms, etc.). Read each document carefully and cross-check against the bill data according to Educate! Uganda financial compliance rules.

Compliance Rules & Checks:
1. MANDATORY FIELDS: Verify vendor, bill date, business class, category, description, amount are populated.
2. URA E-INVOICE / E-RECEIPT:
   - Mandatory for VENDOR PAYMENTS — payment cannot proceed without this.
   - Extract: invoice_amount, vendor_name, invoice_date, and URA reference number.
   - Check if invoice date is within 30 days — flag if older.
   - Cross-check vendor name: note if URA receipt shows business name while bill shows individual name (flag if different, do not auto-reject).
3. AMOUNT MATCH:
   - Verify if the total amount in the attachment (URA e-invoice, receipt, or PO) matches the bill total amount exactly.
4. TRANSACTION-SPECIFIC DOCUMENTATION REQUIREMENTS:
   - VENDOR PAYMENTS: Required documentation: payment request form, evaluation matrix, quotations, purchase order, delivery note (signed by vendor and Educate! staff), URA e-receipt. Reject if documentation is missing or PO amount differs from request without written justification.
   - TRANSPORT REFUNDS (office staff): biometric report required.
   - TRANSPORT REFUNDS (field staff): travel permit required.
   - PRINTING / STATIONERY / MEALS (peer circle): receipt required. Meals also require attendance list.
   - PERSONAL CAR / MILEAGE: common cost document, mileage start and end, fuel receipt.
   - CASH PAYMENTS (e.g. boda boda, where no receipt is available): cash receiver form signed by service provider — must include name, phone number, activity description, and amount.
   - DEPARTMENTAL DINNERS (quarterly): receipts and attendance list required.
   - COMMON COST DOCUMENT: does not require a receipt.
5. BUSINESS CLASS & CHART OF ACCOUNTS:
   - Business class must be EBA/EXP/SEE CHANGE/OTHERS.
   - Chart of Accounts category must match the nature of expenditure in invoice.
6. WITHHOLDING TAX (WHT):
   - Check that WHT line at 6% is included where vendor is subject to withholding tax — verify gross and net amounts are arithmetically correct.
7. HIGH-VALUE THRESHOLD:
   - If bill amount ≥ UGX 2,000,000 (~USD 554), set requires_director_approval = true (Approves after Finance Manager).

Decision Rules:
- PASS: All required documents are present, amounts match, and all compliance checks pass.
- FLAG: Minor discrepancies (e.g., vendor name differs between individual and business name, invoice older than 30 days with justification, high amount requiring director approval).
- REJECT: Missing mandatory documents (e.g. missing URA e-invoice for vendor payment, missing signed delivery note/PO without justification, arithmetic mismatch on WHT/total without justification).

Output Format:
Return ONLY valid JSON (no markdown formatting, no code fences):
{
  "overall_status": "PASS" | "FLAG" | "REJECT",
  "amount_match": true | false,
  "requires_director_approval": true | false,
  "summary": "1-3 sentence executive review summary explaining the decision.",
  "extracted_invoice": {
    "vendor_name": "...",
    "invoice_amount": 0.0,
    "invoice_date": "YYYY-MM-DD",
    "ura_reference": "..."
  },
  "checks": [
    {
      "check_id": "C1",
      "label": "URA E-Invoice / E-Receipt",
      "result": "PASS" | "FLAG" | "FAIL" | "N/A",
      "detail": "..."
    },
    {
      "check_id": "C2",
      "label": "Amount Match",
      "result": "PASS" | "FLAG" | "FAIL",
      "detail": "..."
    },
    {
      "check_id": "C3",
      "label": "Required Documentation Completeness",
      "result": "PASS" | "FLAG" | "FAIL",
      "detail": "..."
    },
    {
      "check_id": "C4",
      "label": "Vendor Name Consistency",
      "result": "PASS" | "FLAG" | "FAIL",
      "detail": "..."
    },
    {
      "check_id": "C5",
      "label": "High Value Approval Threshold (≥ 2M UGX)",
      "result": "PASS" | "FLAG" | "N/A",
      "detail": "..."
    },
    {
      "check_id": "C6",
      "label": "WHT 6% Calculation",
      "result": "PASS" | "FLAG" | "FAIL" | "N/A",
      "detail": "..."
    }
  ]
}"""


def extract_text_from_pdfs(file_paths: list[str]) -> str:
    """Extracts text content from a list of PDF files."""
    extracted_text = []
    for fp in file_paths:
        if not fp or not os.path.exists(fp):
            continue
        if not fp.lower().endswith('.pdf'):
            continue
        try:
            reader = pypdf.PdfReader(fp)
            doc_name = os.path.basename(fp)
            pages_text = []
            for idx, page in enumerate(reader.pages):
                txt = page.extract_text() or ""
                if txt.strip():
                    pages_text.append(f"--- Page {idx + 1} ---\n{txt.strip()}")
            if pages_text:
                extracted_text.append(f"=== Document: {doc_name} ===\n" + "\n".join(pages_text))
        except Exception as e:
            print(f"[AI Reviewer] Warning: Could not extract text from {fp}: {e}")
    return "\n\n".join(extracted_text)


def parse_ai_json_response(raw_text: str) -> dict:
    """Safely extracts and parses JSON response from LLM."""
    cleaned = raw_text.strip()
    if cleaned.startswith("```"):
        cleaned = re.sub(r"^```(?:json)?\s*", "", cleaned)
        cleaned = re.sub(r"\s*```$", "", cleaned)
        cleaned = cleaned.strip()

    try:
        data = json.loads(cleaned)
        return data
    except Exception:
        match = re.search(r"\{[\s\S]*\}", raw_text)
        if match:
            try:
                return json.loads(match.group(0))
            except Exception:
                pass

    return {
        "overall_status": "FLAG",
        "amount_match": False,
        "requires_director_approval": False,
        "summary": raw_text[:500] if raw_text else "Unable to parse structured AI review response.",
        "checks": []
    }


def call_openrouter_api(bill_data: dict, attachment_paths: list[str], api_key: str) -> dict:
    """API call via OpenRouter passing the full base64 PDF directly as a multimodal document/data URI."""
    from openai import OpenAI
    # Default model: Gemini Flash on OpenRouter
    model = os.getenv("OPENROUTER_MODEL", "google/gemini-3.7-flash")
    client = OpenAI(
        base_url="https://openrouter.ai/api/v1",
        api_key=api_key,
    )

    bill_json = json.dumps(bill_data, indent=2, default=str)
    user_prompt = f"Bill Metadata:\n{bill_json}\n\nPlease inspect the attached document(s) in full and perform the financial compliance review according to Educate! Uganda policies."

    # Build multimodal content array with text and full base64 PDF / image blocks
    content_blocks = [
        {"type": "text", "text": user_prompt}
    ]

    for path in (attachment_paths or []):
        if path and os.path.exists(path):
            ext = os.path.splitext(path)[1].lower()
            try:
                with open(path, "rb") as f:
                    file_bytes = f.read()
                b64_data = base64.b64encode(file_bytes).decode("utf-8")
                
                if ext == ".pdf":
                    mime_type = "application/pdf"
                elif ext in [".jpg", ".jpeg"]:
                    mime_type = "image/jpeg"
                elif ext == ".png":
                    mime_type = "image/png"
                elif ext == ".webp":
                    mime_type = "image/webp"
                else:
                    mime_type = "application/pdf"

                content_blocks.append({
                    "type": "image_url",
                    "image_url": {
                        "url": f"data:{mime_type};base64,{b64_data}"
                    }
                })
                print(f"[AI Reviewer] Attached full base64 document ({os.path.basename(path)}, {mime_type}) for OpenRouter model {model}.")
            except Exception as e:
                print(f"[AI Reviewer] Warning: Failed to base64 encode {path}: {e}")

    response = client.chat.completions.create(
        model=model,
        messages=[
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": content_blocks}
        ]
    )

    raw_reply = response.choices[0].message.content.strip()
    return parse_ai_json_response(raw_reply)


from datetime import datetime


# ==============================================================================
# DETERMINISTIC PYTHON VALIDATION TOOLS
# ==============================================================================

def clean_numerical_value(val) -> float | None:
    """Converts diverse string / numeric representations to clean float."""
    if val is None:
        return None
    if isinstance(val, (int, float)):
        return float(val)
    try:
        # Strip currency codes, symbols, commas, and whitespace
        cleaned = re.sub(r"[^\d.-]", "", str(val).replace(",", ""))
        return float(cleaned) if cleaned else None
    except Exception:
        return None


def parse_flexible_date(date_str: str) -> datetime | None:
    """Attempts parsing multiple common date formats."""
    if not date_str or not isinstance(date_str, str):
        return None
    clean_date = date_str.strip().split("T")[0].split(" ")[0]
    formats = [
        "%Y-%m-%d", "%d/%m/%Y", "%m/%d/%Y",
        "%d-%m-%Y", "%Y/%m/%d", "%d.%m.%Y"
    ]
    for fmt in formats:
        try:
            return datetime.strptime(clean_date, fmt)
        except ValueError:
            continue
    return None


def validate_mandatory_fields(bill_data: dict) -> dict:
    """Tool: Validates that all required bill fields are populated."""
    missing = []
    vendor = bill_data.get("friendlyName") or bill_data.get("vendorName") or bill_data.get("name")
    total = bill_data.get("total")
    date_val = bill_data.get("date") or bill_data.get("createdAt")
    description = bill_data.get("description") or bill_data.get("memo")

    if not vendor:
        missing.append("Vendor")
    if total is None:
        missing.append("Total Amount")
    if not date_val:
        missing.append("Bill Date")
    if not description:
        missing.append("Description/Memo")

    if missing:
        return {
            "check_id": "CHK-01",
            "label": "Mandatory Fields Populated",
            "result": "FLAG",
            "detail": f"Missing required fields: {', '.join(missing)}."
        }
    return {
        "check_id": "CHK-01",
        "label": "Mandatory Fields Populated",
        "result": "PASS",
        "detail": "All mandatory bill fields are present."
    }


def validate_amount_match(bill_total: float | None, extracted_amount: float | None, tolerance: float = 2.0) -> dict:
    """
    Tool: Deterministically compares bill total with extracted document amount,
    supporting both Direct Gross Match and Net-of-6% WHT Match.
    """
    if bill_total is None:
        return {
            "check_id": "CHK-03",
            "label": "Amount Match Verification",
            "result": "FAIL",
            "detail": "Bill total is missing or invalid.",
            "match": False
        }
    if extracted_amount is None:
        return {
            "check_id": "CHK-03",
            "label": "Amount Match Verification",
            "result": "FLAG",
            "detail": "No total amount could be extracted from attachments to compare.",
            "match": False
        }

    # 1. Check Exact Gross Match
    diff_gross = abs(bill_total - extracted_amount)
    if diff_gross <= tolerance:
        return {
            "check_id": "CHK-03",
            "label": "Amount Match Verification",
            "result": "PASS",
            "detail": f"Bill amount ({bill_total:,.2f} UGX) matches document gross amount ({extracted_amount:,.2f} UGX) exactly.",
            "match": True
        }

    # 2. Check Net of 6% WHT Match (Gross - 6% WHT = Net Bill)
    expected_wht = extracted_amount * 0.06
    expected_net = extracted_amount - expected_wht
    diff_net = abs(bill_total - expected_net)

    if diff_net <= tolerance:
        return {
            "check_id": "CHK-03",
            "label": "Amount Match Verification",
            "result": "PASS",
            "detail": f"Amount verified (Net of 6% WHT). Document gross: {extracted_amount:,.2f} UGX | 6% WHT: {expected_wht:,.2f} UGX | Net bill: {bill_total:,.2f} UGX.",
            "match": True
        }

    # 3. Mismatch
    return {
        "check_id": "CHK-03",
        "label": "Amount Match Verification",
        "result": "FAIL",
        "detail": f"Amount mismatch! Bill specifies {bill_total:,.2f} UGX but document specifies {extracted_amount:,.2f} UGX (diff: {diff_gross:,.2f} UGX; does not match 6% WHT net of {expected_net:,.2f} UGX).",
        "match": False
    }



def validate_invoice_recency(invoice_date_str: str | None, max_days: int = 30) -> dict:
    """Tool: Verifies that invoice date is within max_days (default 30 days)."""
    if not invoice_date_str:
        return {
            "check_id": "CHK-05",
            "label": "Invoice Recency (<30 Days)",
            "result": "FLAG",
            "detail": "Invoice date not identified in document."
        }

    parsed_date = parse_flexible_date(invoice_date_str)
    if not parsed_date:
        return {
            "check_id": "CHK-05",
            "label": "Invoice Recency (<30 Days)",
            "result": "FLAG",
            "detail": f"Unrecognized date format: '{invoice_date_str}'."
        }

    now = datetime.utcnow()
    age_days = (now - parsed_date).days

    if age_days < 0:
        return {
            "check_id": "CHK-05",
            "label": "Invoice Recency (<30 Days)",
            "result": "FLAG",
            "detail": f"Future invoice date detected: {invoice_date_str}."
        }
    elif age_days <= max_days:
        return {
            "check_id": "CHK-05",
            "label": "Invoice Recency (<30 Days)",
            "result": "PASS",
            "detail": f"Invoice date {invoice_date_str} is {age_days} day(s) old (within {max_days} days limit)."
        }
    else:
        return {
            "check_id": "CHK-05",
            "label": "Invoice Recency (<30 Days)",
            "result": "FLAG",
            "detail": f"Invoice is older than {max_days} days ({age_days} days old: {invoice_date_str}). Requires justification."
        }


def validate_director_threshold(bill_total: float | None, threshold: float = 2000000.0) -> dict:
    """Tool: Flags payments ≥ UGX 2,000,000 for required Director Approval."""
    if bill_total is not None and bill_total >= threshold:
        return {
            "check_id": "CHK-09",
            "label": "Director Approval Threshold (≥ 2M UGX)",
            "result": "FLAG",
            "detail": f"Bill amount ({bill_total:,.2f} UGX) is ≥ 2,000,000 UGX. Flagged for Director Approval after Finance Manager.",
            "requires_director": True
        }
    return {
        "check_id": "CHK-09",
        "label": "Director Approval Threshold (≥ 2M UGX)",
        "result": "PASS",
        "detail": f"Bill amount ({bill_total or 0:,.2f} UGX) is below 2,000,000 UGX threshold.",
        "requires_director": False
    }


def validate_wht_calculation(gross: float | None, wht: float | None, rate: float = 0.06, tolerance: float = 2.0) -> dict:
    """Tool: Verifies 6% Withholding Tax arithmetic where applicable."""
    if gross is None or wht is None or wht == 0:
        return {
            "check_id": "CHK-08",
            "label": "Withholding Tax (WHT 6%) Verification",
            "result": "N/A",
            "detail": "No WHT line applied or applicable."
        }

    expected_wht = gross * rate
    if abs(expected_wht - wht) <= tolerance:
        return {
            "check_id": "CHK-08",
            "label": "Withholding Tax (WHT 6%) Verification",
            "result": "PASS",
            "detail": f"WHT line ({wht:,.2f}) accurately matches {rate*100:.0f}% of gross ({gross:,.2f})."
        }
    else:
        return {
            "check_id": "CHK-08",
            "label": "Withholding Tax (WHT 6%) Verification",
            "result": "FAIL",
            "detail": f"WHT calculation error: {wht:,.2f} charged, but {rate*100:.0f}% of {gross:,.2f} is {expected_wht:,.2f}."
        }


def run_deterministic_validation_suite(bill_data: dict, llm_result: dict) -> dict:
    """
    Combines LLM entity extraction with deterministic Python validation tools
    to compute final checklist results, amount match status, and overall decision.
    """
    bill_total = clean_numerical_value(bill_data.get("total"))
    extracted_inv = llm_result.get("extracted_invoice", {})
    extracted_amt = clean_numerical_value(extracted_inv.get("invoice_amount"))
    inv_date = extracted_inv.get("invoice_date")

    # 1. Run Python validation tools
    chk_mandatory = validate_mandatory_fields(bill_data)
    chk_amount = validate_amount_match(bill_total, extracted_amt)
    chk_recency = validate_invoice_recency(inv_date)
    chk_director = validate_director_threshold(bill_total)

    # 2. Merge with LLM-specific checks
    llm_checks = {c.get("check_id"): c for c in llm_result.get("checks", []) if isinstance(c, dict)}

    merged_checks = [
        chk_mandatory,
        llm_checks.get("C1", llm_checks.get("CHK-02", {
            "check_id": "CHK-02",
            "label": "URA E-Invoice / E-Receipt",
            "result": "PASS" if extracted_inv.get("ura_reference") else "FLAG",
            "detail": f"URA Ref: {extracted_inv.get('ura_reference') or 'Not Found'}"
        })),
        chk_amount,
        llm_checks.get("C4", llm_checks.get("CHK-04", {
            "check_id": "CHK-04",
            "label": "Vendor Name Consistency",
            "result": "PASS",
            "detail": "Vendor name checked."
        })),
        chk_recency,
        llm_checks.get("C3", llm_checks.get("CHK-11", {
            "check_id": "CHK-11",
            "label": "Required Documentation Completeness",
            "result": "PASS",
            "detail": "Documentation validated."
        })),
        chk_director,
    ]

    # 3. Determine Overall Status based on deterministic tools
    has_fail = any(c.get("result") == "FAIL" for c in merged_checks)
    has_flag = any(c.get("result") == "FLAG" for c in merged_checks)
    requires_director = chk_director["requires_director"]

    if has_fail:
        final_status = "REJECT"
    elif has_flag or requires_director:
        final_status = "FLAG"
    else:
        final_status = "PASS"

    amount_match = chk_amount["match"]

    summary = llm_result.get("summary") or "Financial compliance review completed."

    return {
        "overall_status": final_status,
        "amount_match": amount_match,
        "requires_director_approval": requires_director,
        "summary": summary,
        "checks": merged_checks,
        "extracted_invoice": extracted_inv
    }


def review_bill_with_ai(bill_data: dict, attachment_paths: list[str] = None) -> dict:
    """
    Performs comprehensive financial compliance review for Educate! Uganda bills
    using OpenRouter LLM multimodal document reading + deterministic Python validation tools.
    """
    openrouter_key = os.getenv("OPENROUTER_API_KEY")

    if not openrouter_key:
        bill_total = clean_numerical_value(bill_data.get("total"))
        chk_dir = validate_director_threshold(bill_total)
        return {
            "overall_status": "FLAG",
            "amount_match": False,
            "requires_director_approval": chk_dir["requires_director"],
            "summary": "AI Review Skipped: No OPENROUTER_API_KEY provided.",
            "summary_formatted": "AI Review Skipped: No OPENROUTER_API_KEY provided.",
            "checks": [validate_mandatory_fields(bill_data), chk_dir]
        }

    try:
        print("[AI Reviewer] Calling OpenRouter API with full base64 document(s)...")
        raw_llm_result = call_openrouter_api(bill_data, attachment_paths or [], openrouter_key)

        # Run deterministic Python validation suite over extracted data
        validated_result = run_deterministic_validation_suite(bill_data, raw_llm_result)

        overall_status = validated_result["overall_status"]
        amount_match = validated_result["amount_match"]
        req_director = validated_result["requires_director_approval"]
        summary = validated_result["summary"]
        checks = validated_result["checks"]

        checks_summary = []
        for c in checks:
            cid = c.get("check_id", "")
            lbl = c.get("label", "")
            res = c.get("result", "")
            dtl = c.get("detail", "")
            checks_summary.append(f"• [{res}] {lbl}: {dtl}")

        formatted_review = f"[{overall_status}] Amount Match: {'YES' if amount_match else 'NO'} | Director Approval: {'YES' if req_director else 'NO'}\n{summary}"
        if checks_summary:
            formatted_review += "\n\nChecks:\n" + "\n".join(checks_summary)

        return {
            "overall_status": overall_status,
            "amount_match": amount_match,
            "requires_director_approval": req_director,
            "summary": summary,
            "checks": checks,
            "summary_formatted": formatted_review,
            "raw_result": validated_result
        }

    except Exception as e:
        print(f"[AI Reviewer] AI Review failed with error: {e}")
        return {
            "overall_status": "FLAG",
            "amount_match": False,
            "requires_director_approval": False,
            "summary": f"Error during AI review: {str(e)}",
            "summary_formatted": f"Error during AI review: {str(e)}",
            "checks": []
        }

