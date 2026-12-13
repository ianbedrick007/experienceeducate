"""Multimodal URA fiscal invoice extractor with deterministic regex fallback."""

from __future__ import annotations

import re
from typing import Any

from app.core.config import Settings, get_settings
from app.core.logging import get_logger
from app.core.pdf import extract_text_from_pdf
from app.integrations.openrouter import OpenRouterClient
from app.models.invoices import ExtractedInvoiceSchema

logger = get_logger("compliance.extractor")

INVOICE_EXTRACTOR_SYSTEM_PROMPT = """You are an expert financial document and tax invoice data extraction assistant.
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


def extract_invoice_via_regex(
    pdf_path: str,
    email_body: str = "",
    email_date: str = "",
) -> ExtractedInvoiceSchema:
    """Deterministic regex fallback over email body and extracted PDF text."""
    pdf_text = extract_text_from_pdf(pdf_path)
    combined_text = f"{email_body}\n\n{pdf_text}"

    fdn = ""
    fdn_match = re.search(
        r"(?:Fiscal\s*Document\s*(?:No|Number|#)|URA\s*(?:No|Number|Ref|#)|FDN)\s*[:.\-]?\s*([A-Za-z0-9\-_/]+)",
        combined_text,
        re.IGNORECASE,
    )
    if fdn_match:
        fdn = fdn_match.group(1).strip()

    trade_name = ""
    trade_match = re.search(
        r"(?:Trade\s*Name|Vendor|Supplier|Payee)\s*[:.\-]?\s*([^\n\r]+)",
        combined_text,
        re.IGNORECASE,
    )
    if trade_match:
        trade_name = trade_match.group(1).strip()

    gross_amount = 0.0
    amt_match = re.search(
        r"(?:Gross\s*Amount|Total\s*Gross|Total\s*Amount|Gross)\s*[:.\-]?\s*(?:UGX|USD|KES|\$)?\s*([0-9,]+(?:\.[0-9]{2})?)",
        combined_text,
        re.IGNORECASE,
    )
    if amt_match:
        try:
            gross_amount = float(amt_match.group(1).replace(",", ""))
        except ValueError:
            gross_amount = 0.0

    return ExtractedInvoiceSchema(
        fiscal_document_number=fdn,
        trade_name=trade_name,
        gross_amount=gross_amount,
        invoice_date=email_date or "",
        confidence_notes="Extracted with deterministic regex fallback",
    )


class FiscalInvoiceExtractor:
    """Extracts structured URA fiscal document fields from PDF attachments."""

    def __init__(
        self,
        settings: Settings | None = None,
        openrouter_client: OpenRouterClient | None = None,
    ) -> None:
        self.settings = settings or get_settings()
        self.openrouter = openrouter_client or OpenRouterClient(self.settings)

    def extract(
        self,
        pdf_path: str,
        email_body: str = "",
        email_date: str = "",
    ) -> dict[str, Any]:
        """Extract fiscal invoice metadata via OpenRouter with regex fallback."""
        if not self.openrouter.is_configured:
            logger.warning("OPENROUTER_API_KEY not set; using deterministic regex fallback.")
            return extract_invoice_via_regex(pdf_path, email_body, email_date).model_dump()

        user_prompt = (
            f"Email Context / Snippet:\n{email_body or 'N/A'}\n\n"
            f"Email Date: {email_date or 'N/A'}\n\n"
            "Please read the attached PDF invoice/receipt document and extract the "
            "fiscal document number, trade name, gross amount, and invoice date."
        )
        try:
            parsed = self.openrouter.complete_json(
                system_prompt=INVOICE_EXTRACTOR_SYSTEM_PROMPT,
                user_prompt=user_prompt,
                attachment_paths=[pdf_path] if pdf_path else [],
                temperature=0.0,
            )
            gross_val = parsed.get("gross_amount") or 0.0
            if isinstance(gross_val, str):
                gross_val = float(re.sub(r"[^\d.-]", "", gross_val.replace(",", "")) or 0.0)

            schema = ExtractedInvoiceSchema(
                fiscal_document_number=str(parsed.get("fiscal_document_number") or "").strip(),
                trade_name=str(parsed.get("trade_name") or "").strip(),
                gross_amount=float(gross_val),
                invoice_date=str(parsed.get("invoice_date") or email_date or "").strip(),
                confidence_notes=str(parsed.get("confidence_notes") or "").strip(),
            )
            return schema.model_dump()
        except Exception as exc:
            logger.error(
                f"Multimodal invoice extraction failed ({exc}); falling back to regex.",
                exc_info=True,
            )
            return extract_invoice_via_regex(pdf_path, email_body, email_date).model_dump()


def extract_invoice_data_with_ai(
    pdf_path: str,
    email_body: str = "",
    email_date: str = "",
) -> dict[str, Any]:
    """Convenience entrypoint using default settings."""
    return FiscalInvoiceExtractor().extract(
        pdf_path=pdf_path,
        email_body=email_body,
        email_date=email_date,
    )
