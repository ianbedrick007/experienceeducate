import os
import hmac
import hashlib
import re
from pathlib import Path
from nylas import Client
import requests

from services.logger import setup_logger

logger = setup_logger("nylas_service")

NYLAS_API_KEY = os.getenv("NYLAS_API_KEY", "")
NYLAS_API_URI = os.getenv("NYLAS_API_URI", "https://api.us.nylas.com")
NYLAS_WEBHOOK_SECRET = os.getenv("NYLAS_WEBHOOK_SECRET", "")


def get_nylas_client() -> Client | None:
    """Initializes and returns the Nylas v3 SDK client."""
    api_key = os.getenv("NYLAS_API_KEY") or NYLAS_API_KEY
    api_uri = os.getenv("NYLAS_API_URI") or NYLAS_API_URI
    if not api_key:
        logger.warning("NYLAS_API_KEY is not configured.")
        return None
    return Client(api_key=api_key, api_uri=api_uri)


def verify_nylas_signature(raw_body: bytes, signature_header: str, secret: str = None) -> bool:
    """
    Verifies the HMAC SHA-256 signature sent in Nylas webhook requests.
    Nylas transmits the signature in the 'x-nylas-signature' header.
    """
    webhook_secret = secret or os.getenv("NYLAS_WEBHOOK_SECRET") or NYLAS_WEBHOOK_SECRET
    if not webhook_secret:
        logger.warning("NYLAS_WEBHOOK_SECRET is not configured. Skipping signature verification.")
        return True

    if not signature_header:
        logger.error("Missing x-nylas-signature header in webhook request.")
        return False

    try:
        # Calculate HMAC SHA256 hex digest
        computed_hash = hmac.new(
            webhook_secret.encode('utf-8'),
            raw_body,
            hashlib.sha256
        ).hexdigest()

        is_valid = hmac.compare_digest(computed_hash.lower(), signature_header.strip().lower())
        if not is_valid:
            logger.error(f"Signature mismatch! Computed: '{computed_hash[:10]}...' vs Header: '{signature_header[:10]}...'")
        else:
            logger.info("Nylas HMAC signature verified successfully.")
        return is_valid
    except Exception as e:
        logger.error(f"Signature verification exception: {e}", exc_info=True)
        return False


def get_message_details(grant_id: str, message_id: str) -> dict | None:
    """
    Retrieves full message details (subject, body, snippet, date, sender, attachments) from Nylas v3.
    """
    api_key = os.getenv("NYLAS_API_KEY") or NYLAS_API_KEY
    api_uri = os.getenv("NYLAS_API_URI") or NYLAS_API_URI

    if not api_key or not grant_id or not message_id:
        logger.warning(f"Missing credentials or message parameters (grant_id: {grant_id}, message_id: {message_id})")
        return None

    try:
        client = get_nylas_client()
        if client:
            logger.info(f"Fetching message details via Nylas SDK for message: {message_id} (grant: {grant_id})...")
            res = client.messages.find(identifier=grant_id, message_id=message_id)
            msg_obj = res.data if hasattr(res, 'data') else res
            
            # Extract attributes from message object or dict
            subject = getattr(msg_obj, "subject", "") or ""
            body = getattr(msg_obj, "body", "") or ""
            snippet = getattr(msg_obj, "snippet", "") or ""
            date_ts = getattr(msg_obj, "date", None)
            from_list = getattr(msg_obj, "from_", []) or []
            attachments = getattr(msg_obj, "attachments", []) or []

            # Format attachments list
            formatted_attachments = []
            for att in attachments:
                if isinstance(att, dict):
                    formatted_attachments.append(att)
                else:
                    formatted_attachments.append({
                        "id": getattr(att, "id", ""),
                        "filename": getattr(att, "filename", "attachment.pdf"),
                        "content_type": getattr(att, "content_type", "application/pdf"),
                        "size": getattr(att, "size", 0)
                    })

            sender_email = ""
            if from_list:
                sender_obj = from_list[0]
                if isinstance(sender_obj, dict):
                    sender_email = sender_obj.get("email", "")
                else:
                    sender_email = getattr(sender_obj, "email", "")

            logger.info(f"Retrieved message details: Subject='{subject}', Attachments={len(formatted_attachments)}")
            return {
                "id": message_id,
                "grant_id": grant_id,
                "subject": subject,
                "body": body,
                "snippet": snippet,
                "date_timestamp": date_ts,
                "sender_email": sender_email,
                "attachments": formatted_attachments
            }

    except Exception as e:
        logger.warning(f"SDK fetch message failed: {e}. Trying direct HTTP fallback...")

    # Direct REST fallback
    try:
        url = f"{api_uri}/v3/grants/{grant_id}/messages/{message_id}"
        headers = {
            "Authorization": f"Bearer {api_key}",
            "Accept": "application/json"
        }
        resp = requests.get(url, headers=headers, timeout=15)
        if resp.status_code == 200:
            data = resp.json().get("data", {})
            logger.info(f"Retrieved message details via direct REST for {message_id}.")
            return {
                "id": message_id,
                "grant_id": grant_id,
                "subject": data.get("subject", ""),
                "body": data.get("body", ""),
                "snippet": data.get("snippet", ""),
                "date_timestamp": data.get("date"),
                "sender_email": data.get("from", [{}])[0].get("email", "") if data.get("from") else "",
                "attachments": data.get("attachments", [])
            }
        else:
            logger.error(f"Direct REST fetch failed [{resp.status_code}]: {resp.text}")
            return None
    except Exception as http_err:
        logger.error(f"Direct REST error: {http_err}", exc_info=True)
        return None


def download_attachment_from_nylas(grant_id: str, attachment_id: str, message_id: str = None, filename: str = "attachment.pdf", dest_dir: str = "downloads") -> str | None:
    """
    Downloads an email attachment from Nylas v3 and saves it to dest_dir.
    """
    api_key = os.getenv("NYLAS_API_KEY") or NYLAS_API_KEY
    api_uri = os.getenv("NYLAS_API_URI") or NYLAS_API_URI

    if not api_key or not grant_id or not attachment_id:
        logger.warning(f"Missing parameters for attachment download: grant_id={grant_id}, attachment_id={attachment_id}")
        return None

    os.makedirs(dest_dir, exist_ok=True)
    clean_filename = re.sub(r'[\\/*?:"<>|]', "", filename).strip() or "attachment.pdf"
    target_path = os.path.join(dest_dir, f"{attachment_id[:8]}_{clean_filename}")

    # Try SDK download_bytes
    try:
        client = get_nylas_client()
        if client:
            logger.info(f"Downloading attachment {attachment_id} ({filename}) via Nylas SDK...")
            query_params = {"message_id": message_id} if message_id else {}
            content_bytes = client.attachments.download_bytes(
                identifier=grant_id,
                attachment_id=attachment_id,
                query_params=query_params
            )
            if content_bytes:
                with open(target_path, "wb") as f:
                    f.write(content_bytes)
                logger.info(f"Downloaded attachment via SDK: {target_path} ({len(content_bytes)} bytes)")
                return target_path
    except Exception as sdk_err:
        logger.warning(f"SDK download attachment failed: {sdk_err}. Trying direct HTTP endpoint...")

    # Direct REST fallback
    try:
        url = f"{api_uri}/v3/grants/{grant_id}/attachments/{attachment_id}/download"
        params = {"message_id": message_id} if message_id else {}
        headers = {
            "Authorization": f"Bearer {api_key}"
        }
        resp = requests.get(url, headers=headers, params=params, timeout=30)
        if resp.status_code == 200:
            with open(target_path, "wb") as f:
                f.write(resp.content)
            logger.info(f"Downloaded attachment via direct REST: {target_path} ({len(resp.content)} bytes)")
            return target_path
        else:
            logger.error(f"Failed to download attachment [{resp.status_code}]: {resp.text}")
            return None
    except Exception as e:
        logger.error(f"Direct download exception: {e}", exc_info=True)
        return None
