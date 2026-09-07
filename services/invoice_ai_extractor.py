import os
import json
import base64
import re
from openai import OpenAI
import pypdf

from services.logger import setup_logger

logger = setup_logger("invoice_ai")

INVOICE_AI_SYSTEM_PROMPT = """You are an expert financial document and tax invoice data extraction assistant.
You will receive an attached fiscal receipt, URA e-invoice, or vendor bill PDF.
Your task is to extract the following critical fields accurately:

1. "fiscal_document_number": The Fiscal Document Number, URA Invoice/Receipt Number, or Invoice Number. Look for labels like "Fiscal Document Number", "Fiscal Document No", "URA Receipt No", "URA Ref", "Invoice Number", "Invoice No", "FDN", or "Document Number".
2. "trade_name": The vendor, supplier, or payee trade name. Look for labels like "Trade Name", "Business Name", "Vendor", "Supplier", "Payee", or the issuing entity name at the top.
3. "gross_amount": The total or gross monetary amount as a clean numeric float (e.g. 150000.0). Look for "Gross Amount", "Total Gross", "Total Amount", "Total (UGX/USD)", or "Amount Due".
4. "invoice_date": The date of the invoice or receipt in YYYY-MM-DD format (or standard readable date if year is ambiguous). Look for "Invoice Date", "Date of Issue", "Document Date", or "Date".

Return ONLY a valid, raw JSON object (no markdown code fences, no extra text):
{
  "fiscal_document_number": "string",
  "trade_name": "string",
  "gross_amount": 0.0,
  "invoice_date": "YYYY-MM-DD",
  "confidence_notes": "brief note on any extracted field or ambiguities"
}"""


def extract_text_from_pdf(pdf_path: str) -> str:
    """Extracts fallback text from a PDF file."""
    if not pdf_path or not os.path.exists(pdf_path):
        return ""
    try:
        reader = pypdf.PdfReader(pdf_path)
        extracted = []
        for i, page in enumerate(reader.pages):
            txt = page.extract_text() or ""
            if txt.strip():
                extracted.append(f"--- Page {i + 1} ---\n{txt.strip()}")
        return "\n\n".join(extracted)
    except Exception as e:
        logger.warning(f"PDF text extraction error for {pdf_path}: {e}")
        return ""


def parse_ai_json(raw_text: str) -> dict:
    """Cleans markdown fences and parses raw JSON response."""
    cleaned = raw_text.strip()
    if cleaned.startswith("```"):
        cleaned = re.sub(r"^```(?:json)?\s*", "", cleaned)
        cleaned = re.sub(r"\s*```$", "", cleaned)
        cleaned = cleaned.strip()

    try:
        return json.loads(cleaned)
    except Exception:
        match = re.search(r"\{[\s\S]*\}", cleaned)
        if match:
            try:
                return json.loads(match.group(0))
            except Exception:
                pass
    return {}


def extract_invoice_data_with_ai(pdf_path: str, email_body: str = "", email_date: str = "") -> dict:
    """
    Uses Multimodal AI (via OpenRouter / Gemini Flash) to extract Fiscal Document Number,
    Trade Name (Payee), Gross Amount, and Invoice Date from a PDF file.
    """
    api_key = os.getenv("OPENROUTER_API_KEY")
    model = os.getenv("OPENROUTER_MODEL", "google/gemini-3.7-flash")

    fallback_result = {
        "fiscal_document_number": "",
        "trade_name": "",
        "gross_amount": 0.0,
        "invoice_date": email_date or "",
        "confidence_notes": "Extracted with basic fallback"
    }

    if not api_key:
        logger.warning("OPENROUTER_API_KEY is not set. Using deterministic regex fallback.")
        pdf_text = extract_text_from_pdf(pdf_path)
        combined_text = f"{email_body}\n\n{pdf_text}"

        fdn_match = re.search(r"(?:Fiscal\s*Document\s*(?:No|Number|#)|URA\s*(?:No|Number|#)|FDN)\s*[:.\-]?\s*([A-Za-z0-9\-_/]+)", combined_text, re.IGNORECASE)
        if fdn_match:
            fallback_result["fiscal_document_number"] = fdn_match.group(1).strip()

        trade_match = re.search(r"(?:Trade\s*Name|Vendor|Supplier|Payee)\s*[:.\-]?\s*([^\n\r]+)", combined_text, re.IGNORECASE)
        if trade_match:
            fallback_result["trade_name"] = trade_match.group(1).strip()

        amt_match = re.search(r"(?:Gross\s*Amount|Total\s*Gross|Total\s*Amount|Gross)\s*[:.\-]?\s*(?:UGX|USD|KES|\$)?\s*([0-9,]+(?:\.[0-9]{2})?)", combined_text, re.IGNORECASE)
        if amt_match:
            try:
                fallback_result["gross_amount"] = float(amt_match.group(1).replace(",", ""))
            except Exception:
                pass

        logger.info(f"Regex Fallback Extracted: {fallback_result}")
        return fallback_result

    try:
        client = OpenAI(
            base_url="https://openrouter.ai/api/v1",
            api_key=api_key,
        )

        user_content = [
            {
                "type": "text",
                "text": (
                    f"Email Context / Snippet:\n{email_body or 'N/A'}\n\n"
                    f"Email Date: {email_date or 'N/A'}\n\n"
                    "Please read the attached PDF invoice/receipt document and extract the fiscal document number, trade name, gross amount, and invoice date."
                )
            }
        ]

        # Attach PDF as multimodal base64 block if available
        if pdf_path and os.path.exists(pdf_path):
            with open(pdf_path, "rb") as f:
                pdf_bytes = f.read()
            b64_pdf = base64.b64encode(pdf_bytes).decode("utf-8")
            
            user_content.append({
                "type": "image_url",
                "image_url": {
                    "url": f"data:application/pdf;base64,{b64_pdf}"
                }
            })
            logger.info(f"Attached base64 PDF ({os.path.basename(pdf_path)}, size={len(pdf_bytes)} bytes) for OpenRouter model '{model}'.")

        logger.info(f"Calling OpenRouter API ({model})...")
        response = client.chat.completions.create(
            model=model,
            messages=[
                {"role": "system", "content": INVOICE_AI_SYSTEM_PROMPT},
                {"role": "user", "content": user_content}
            ],
            temperature=0.0
        )

        raw_reply = response.choices[0].message.content.strip()
        logger.info(f"Raw AI response received: {raw_reply[:300]}...")
        parsed = parse_ai_json(raw_reply)

        result = {
            "fiscal_document_number": str(parsed.get("fiscal_document_number") or "").strip(),
            "trade_name": str(parsed.get("trade_name") or "").strip(),
            "gross_amount": float(parsed.get("gross_amount") or 0.0),
            "invoice_date": str(parsed.get("invoice_date") or email_date or "").strip(),
            "confidence_notes": str(parsed.get("confidence_notes") or "").strip()
        }

        # Fallback date if AI returned empty date
        if not result["invoice_date"] and email_date:
            result["invoice_date"] = email_date

        logger.info(f"AI Extraction Successful: FDN='{result['fiscal_document_number']}', Payee='{result['trade_name']}', Amount={result['gross_amount']}, Date='{result['invoice_date']}'")
        return result

    except Exception as e:
        logger.error(f"AI extraction failed with error: {e}. Attempting regex fallback...", exc_info=True)
        # Run text fallback
        pdf_text = extract_text_from_pdf(pdf_path)
        combined_text = f"{email_body}\n\n{pdf_text}"

        fdn_match = re.search(r"(?:Fiscal\s*Document\s*(?:No|Number|#)|URA\s*(?:No|Number|#)|FDN)\s*[:.\-]?\s*([A-Za-z0-9\-_/]+)", combined_text, re.IGNORECASE)
        if fdn_match:
            fallback_result["fiscal_document_number"] = fdn_match.group(1).strip()

        trade_match = re.search(r"(?:Trade\s*Name|Vendor|Supplier|Payee)\s*[:.\-]?\s*([^\n\r]+)", combined_text, re.IGNORECASE)
        if trade_match:
            fallback_result["trade_name"] = trade_match.group(1).strip()

        amt_match = re.search(r"(?:Gross\s*Amount|Total\s*Gross|Total\s*Amount|Gross)\s*[:.\-]?\s*(?:UGX|USD|KES|\$)?\s*([0-9,]+(?:\.[0-9]{2})?)", combined_text, re.IGNORECASE)
        if amt_match:
            try:
                fallback_result["gross_amount"] = float(amt_match.group(1).replace(",", ""))
            except Exception:
                pass

        return fallback_result
