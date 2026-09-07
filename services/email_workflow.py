import os
import re
import shutil
from datetime import datetime, timezone

from services.logger import setup_logger
from services.nylas_service import (
    get_message_details,
    download_attachment_from_nylas
)
from services.invoice_ai_extractor import extract_invoice_data_with_ai
from services.approvalmax import (
    find_sheet1_record_by_ura,
    find_payment_tracker_by_invoice,
    append_to_payment_tracker,
    update_payment_tracker_row,
    update_sheetson_row,
    clean_html,
    format_date
)

logger = setup_logger("email_workflow")


def has_fiscal_document_number(text: str) -> bool:
    """Checks if 'Fiscal Document Number' or related URA fiscal keywords exist in text."""
    if not text:
        return False
    patterns = [
        r"fiscal\s*document\s*(?:no|number|#)?",
        r"ura\s*(?:e-?invoice|e-?receipt|receipt|ref|number|no|#)",
        r"e-?invoicing\s*system",
        r"electronic\s*fiscal\s*receipt",
        r"fdn"
    ]
    for pattern in patterns:
        if re.search(pattern, text, re.IGNORECASE):
            return True
    return False


def process_nylas_message(grant_id: str, message_id: str):
    """
    Processes an individual incoming email message:
    1. Fetches message metadata and body.
    2. Checks for Fiscal Document Number trigger.
    3. Downloads attachments and extracts fields using Multimodal AI.
    4. Cross-references Sheet1 to retrieve ApprovalMax description & finance approval date.
    5. Saves/updates row in Payment Tracker.
    """
    logger.info(f"Inspecting email message {message_id} (grant: {grant_id})...")
    msg = get_message_details(grant_id, message_id)
    if not msg:
        logger.warning(f"Could not retrieve message details for message_id: {message_id}.")
        return

    subject = msg.get("subject", "")
    body = msg.get("body", "")
    snippet = msg.get("snippet", "")
    date_ts = msg.get("date_timestamp")
    attachments = msg.get("attachments", [])

    logger.info(f"Message details: Subject='{subject}', Sender='{msg.get('sender_email')}', AttachmentsCount={len(attachments)}")

    # Format email received date
    email_date_str = ""
    if date_ts:
        try:
            email_date_str = datetime.fromtimestamp(int(date_ts), timezone.utc).strftime("%Y-%m-%d")
        except Exception:
            email_date_str = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    else:
        email_date_str = datetime.now(timezone.utc).strftime("%Y-%m-%d")

    # Combine text to check for Fiscal Document Number
    combined_content = f"Subject: {subject}\nSnippet: {snippet}\n\n{body}"
    
    # Also check if any attachment name indicates fiscal invoice
    attachment_names = " ".join([a.get("filename", "") for a in attachments if isinstance(a, dict)])
    full_search_text = f"{combined_content}\n{attachment_names}"

    if not has_fiscal_document_number(full_search_text):
        logger.info(f"No 'Fiscal Document Number' or URA keyword found in message {message_id}. Skipping.")
        return

    logger.info(f"MATCH: 'Fiscal Document Number' found in message {message_id}!")
    
    if not attachments:
        logger.warning(f"Message {message_id} contains keyword but has no attachments.")
        return

    dest_dir = os.path.join("downloads", f"email_{message_id[:8]}")
    os.makedirs(dest_dir, exist_ok=True)
    downloaded_paths = []

    try:
        # Download all PDF attachments
        for att in attachments:
            if not isinstance(att, dict):
                continue
            att_id = att.get("id")
            filename = att.get("filename", "invoice.pdf")
            if not att_id:
                continue

            dl_path = download_attachment_from_nylas(
                grant_id=grant_id,
                attachment_id=att_id,
                message_id=message_id,
                filename=filename,
                dest_dir=dest_dir
            )
            if dl_path and os.path.exists(dl_path):
                downloaded_paths.append(dl_path)

        if not downloaded_paths:
            logger.warning(f"No attachments could be downloaded for message {message_id}.")
            return

        # Process downloaded PDFs using AI Invoice Extractor
        for file_path in downloaded_paths:
            logger.info(f"Reading document with Multimodal AI: {file_path}")
            ai_data = extract_invoice_data_with_ai(
                pdf_path=file_path,
                email_body=snippet or subject,
                email_date=email_date_str
            )

            inv_number = ai_data.get("fiscal_document_number", "").strip()
            payee = ai_data.get("trade_name", "").strip()
            amount = ai_data.get("gross_amount", 0.0)
            inv_date = ai_data.get("invoice_date", "").strip() or email_date_str

            logger.info(f"Extracted fields: Invoice#='{inv_number}', Payee='{payee}', Amount={amount}, Date='{inv_date}'")

            # Cross-reference with Sheet1 (ApprovalMax bills)
            request_details = ""
            date_approved = "Pending Approval"

            if inv_number:
                logger.info(f"Searching Sheet1 for matching ApprovalMax bill with URA/Invoice '{inv_number}'...")
                sheet1_match = find_sheet1_record_by_ura(inv_number)
                if sheet1_match:
                    req_id = sheet1_match.get("requestId")
                    logger.info(f"MATCH FOUND in Sheet1: RequestId={req_id}, Status={sheet1_match.get('requestStatus')}")
                    
                    # Update Sheet1's URA Number if it was previously empty or a fallback documentName
                    current_ura = str(sheet1_match.get("uraNumber") or "").strip()
                    if req_id and current_ura != inv_number:
                        logger.info(f"Updating Sheet1 record {req_id} with official URA/FDN '{inv_number}' (was '{current_ura}')...")
                        update_sheetson_row(req_id, {
                            "uraNumber": inv_number,
                            "fiscalDocumentNumber": inv_number
                        })

                    request_details = (
                        clean_html(sheet1_match.get("description")) or
                        clean_html(sheet1_match.get("additionalInformation")) or
                        str(sheet1_match.get("friendlyName") or "").strip() or
                        str(sheet1_match.get("documentName") or "").strip()
                    )
                    status = str(sheet1_match.get("requestStatus") or "")
                    if "approv" in status.lower():
                        date_approved = format_date(sheet1_match.get("decisionDate") or sheet1_match.get("modifiedAt") or "")
                    else:
                        date_approved = f"Pending ({status})" if status else "Pending Approval"
                else:
                    logger.info(f"No matching bill found in Sheet1 for invoice '{inv_number}'. Marking finance approval as Pending.")

            # Prepare Payment Tracker payload
            tracker_row = {
                "date": inv_date,
                "invoiceNumber": inv_number or "N/A",
                "requestDetails": request_details,
                "payee": payee or "N/A",
                "amount": amount,
                "dateApprovedByFinance": date_approved
            }

            # Check if row already exists in Payment Tracker
            existing_tracker = find_payment_tracker_by_invoice(inv_number) if inv_number else None
            if existing_tracker and existing_tracker.get("rowIndex"):
                row_idx = existing_tracker["rowIndex"]
                logger.info(f"Invoice '{inv_number}' already exists at row {row_idx} in Payment Tracker. Updating record...")
                update_payment_tracker_row(row_idx, tracker_row)
            else:
                logger.info(f"Appending new record to Payment Tracker: {tracker_row}")
                append_to_payment_tracker(tracker_row)

    except Exception as e:
        logger.error(f"ERROR processing message {message_id}: {e}", exc_info=True)
    finally:
        # Clean up temporary download directory
        try:
            if os.path.exists(dest_dir):
                shutil.rmtree(dest_dir)
                logger.info(f"Cleaned up temporary directory {dest_dir}.")
        except Exception as clean_err:
            logger.warning(f"Warning cleaning up directory: {clean_err}")


def process_nylas_webhook(payload: dict):
    """
    Main webhook entrypoint for Nylas v3 events.
    Handles 'message.created' events.
    """
    if not payload:
        logger.warning("Received empty webhook payload.")
        return

    logger.info(f"Received Nylas webhook payload: {payload}")

    # Nylas v3 payload structure:
    # { "specversion": "1.0", "type": "message.created", "data": { "object": { "id": "...", "grant_id": "..." } } }
    event_type = payload.get("type", "")
    data = payload.get("data", {})
    obj = data.get("object", {}) if isinstance(data, dict) else {}

    grant_id = obj.get("grant_id") or data.get("grant_id")
    message_id = obj.get("id") or data.get("id")

    if event_type in ["message.created", "message.updated"] or not event_type:
        if grant_id and message_id:
            logger.info(f"Dispatching event '{event_type}' for grant: {grant_id}, message: {message_id}")
            process_nylas_message(grant_id, message_id)
        else:
            # Handle array of events or alternative payload structure
            if isinstance(payload.get("data"), list):
                for item in payload["data"]:
                    g_id = item.get("grant_id")
                    m_id = item.get("id") or item.get("object", {}).get("id")
                    if g_id and m_id:
                        logger.info(f"Dispatching batched event for grant: {g_id}, message: {m_id}")
                        process_nylas_message(g_id, m_id)
    else:
        logger.info(f"Ignored non-message event type: {event_type}")
