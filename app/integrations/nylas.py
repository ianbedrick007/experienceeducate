"""Pure Nylas v3 SDK and REST API client for email messages, attachments, and webhooks."""

from __future__ import annotations

import os
from typing import Any

import requests
from dotenv import set_key
from nylas import Client

from app.core.config import Settings, get_settings
from app.core.logging import get_logger
from app.core.text import sanitize_filename

logger = get_logger("integrations.nylas")


class NylasClient:
    """Pure client wrapping Nylas v3 SDK with direct HTTP REST fallback."""

    def __init__(self, settings: Settings | None = None) -> None:
        self.settings = settings or get_settings()

    @property
    def api_key(self) -> str:
        return (self.settings.NYLAS_API_KEY or "").strip()

    @property
    def api_uri(self) -> str:
        return (self.settings.NYLAS_API_URI or "https://api.us.nylas.com").rstrip("/")

    def get_sdk_client(self) -> Client | None:
        """Instantiate the Nylas v3 Python SDK client if NYLAS_API_KEY is configured."""
        if not self.api_key:
            logger.warning("NYLAS_API_KEY is not configured.")
            return None
        return Client(api_key=self.api_key, api_uri=self.api_uri)

    def get_message_details(self, grant_id: str, message_id: str) -> dict[str, Any] | None:
        """Fetch full message metadata, body, sender, and attachments list."""
        if not self.api_key or not grant_id or not message_id:
            logger.warning(
                f"Missing Nylas credentials or identifiers (grant_id={grant_id}, message_id={message_id})"
            )
            return None

        # 1. Primary: Nylas v3 SDK
        try:
            sdk = self.get_sdk_client()
            if sdk is not None:
                res = sdk.messages.find(identifier=grant_id, message_id=message_id)
                msg_obj = res.data if hasattr(res, "data") else res

                subject = getattr(msg_obj, "subject", "") or ""
                body = getattr(msg_obj, "body", "") or ""
                snippet = getattr(msg_obj, "snippet", "") or ""
                date_ts = getattr(msg_obj, "date", None)
                from_list = getattr(msg_obj, "from_", []) or []
                attachments = getattr(msg_obj, "attachments", []) or []

                formatted_attachments: list[dict[str, Any]] = []
                for att in attachments:
                    if isinstance(att, dict):
                        formatted_attachments.append(att)
                    else:
                        formatted_attachments.append(
                            {
                                "id": getattr(att, "id", ""),
                                "filename": getattr(att, "filename", "attachment.pdf"),
                                "content_type": getattr(att, "content_type", "application/pdf"),
                                "size": getattr(att, "size", 0),
                            }
                        )

                sender_email = ""
                if from_list:
                    first_sender = from_list[0]
                    sender_email = (
                        first_sender.get("email", "")
                        if isinstance(first_sender, dict)
                        else getattr(first_sender, "email", "")
                    )

                return {
                    "id": message_id,
                    "grant_id": grant_id,
                    "subject": subject,
                    "body": body,
                    "snippet": snippet,
                    "date_timestamp": date_ts,
                    "sender_email": sender_email,
                    "attachments": formatted_attachments,
                }
        except Exception as sdk_exc:
            logger.warning(f"Nylas SDK message fetch failed ({sdk_exc}); trying REST fallback.")

        # 2. Fallback: Direct Nylas v3 REST API
        try:
            url = f"{self.api_uri}/v3/grants/{grant_id}/messages/{message_id}"
            headers = {
                "Authorization": f"Bearer {self.api_key}",
                "Accept": "application/json",
            }
            resp = requests.get(url, headers=headers, timeout=15)
            if resp.status_code == 200:
                data = resp.json().get("data", {})
                from_list = data.get("from") or []
                sender = from_list[0].get("email", "") if from_list and isinstance(from_list[0], dict) else ""
                return {
                    "id": message_id,
                    "grant_id": grant_id,
                    "subject": data.get("subject", ""),
                    "body": data.get("body", ""),
                    "snippet": data.get("snippet", ""),
                    "date_timestamp": data.get("date"),
                    "sender_email": sender,
                    "attachments": data.get("attachments", []),
                }
            logger.error(f"Nylas REST message fetch failed [{resp.status_code}]: {resp.text}")
        except Exception as rest_exc:
            logger.error(f"Nylas REST message fetch exception: {rest_exc}", exc_info=True)

        return None

    def download_attachment(
        self,
        grant_id: str,
        attachment_id: str,
        message_id: str | None = None,
        filename: str = "attachment.pdf",
        dest_dir: str = "downloads",
    ) -> str | None:
        """Download an email attachment from Nylas v3 into dest_dir."""
        if not self.api_key or not grant_id or not attachment_id:
            logger.warning(
                f"Missing parameters for Nylas attachment download (grant_id={grant_id}, attachment_id={attachment_id})"
            )
            return None

        os.makedirs(dest_dir, exist_ok=True)
        clean_name = sanitize_filename(filename) or "attachment.pdf"
        target_path = os.path.join(dest_dir, f"{attachment_id[:8]}_{clean_name}")

        # 1. Primary: Nylas v3 SDK
        try:
            sdk = self.get_sdk_client()
            if sdk is not None:
                query_params = {"message_id": message_id} if message_id else {}
                content_bytes = sdk.attachments.download_bytes(
                    identifier=grant_id,
                    attachment_id=attachment_id,
                    query_params=query_params,
                )
                if content_bytes:
                    with open(target_path, "wb") as handle:
                        handle.write(content_bytes)
                    logger.info(
                        f"Downloaded Nylas attachment via SDK: {target_path} ({len(content_bytes)} bytes)"
                    )
                    return target_path
        except Exception as sdk_exc:
            logger.warning(f"Nylas SDK attachment download failed ({sdk_exc}); trying REST fallback.")

        # 2. Fallback: Direct Nylas v3 REST API
        try:
            url = f"{self.api_uri}/v3/grants/{grant_id}/attachments/{attachment_id}/download"
            params = {"message_id": message_id} if message_id else {}
            headers = {"Authorization": f"Bearer {self.api_key}"}
            resp = requests.get(url, headers=headers, params=params, timeout=30)
            if resp.status_code == 200:
                with open(target_path, "wb") as handle:
                    handle.write(resp.content)
                logger.info(
                    f"Downloaded Nylas attachment via REST: {target_path} ({len(resp.content)} bytes)"
                )
                return target_path
            logger.error(f"Failed Nylas attachment download [{resp.status_code}]: {resp.text}")
        except Exception as rest_exc:
            logger.error(f"Nylas REST attachment download exception: {rest_exc}", exc_info=True)

        return None

    def list_webhooks(self) -> list[dict[str, Any]]:
        """List all registered Nylas v3 webhooks."""
        url = f"{self.api_uri}/v3/webhooks"
        headers = {"Authorization": f"Bearer {self.api_key}"}
        resp = requests.get(url, headers=headers, timeout=15)
        if resp.status_code == 200:
            return resp.json().get("data", [])
        raise RuntimeError(f"Error fetching Nylas webhooks [{resp.status_code}]: {resp.text}")

    def upsert_webhook(
        self,
        target_url: str,
        trigger_types: list[str] | None = None,
        description: str = "Fiscal Document Email Webhook",
        persist_env: bool = True,
    ) -> dict[str, Any]:
        """Update the primary Nylas webhook destination or create a new webhook subscription."""
        normalized = target_url.strip()
        if not normalized.startswith(("http://", "https://")):
            normalized = f"https://{normalized}"
        if not normalized.endswith("/webhook/nylas"):
            normalized = normalized.rstrip("/") + "/webhook/nylas"

        payload = {
            "webhook_url": normalized,
            "trigger_types": trigger_types or ["message.created"],
            "description": description,
        }
        headers = {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
        }

        try:
            existing = self.list_webhooks()
        except Exception:
            existing = []

        if existing:
            webhook_id = existing[0]["id"]
            resp = requests.put(
                f"{self.api_uri}/v3/webhooks/{webhook_id}",
                json=payload,
                headers=headers,
                timeout=15,
            )
        else:
            resp = requests.post(
                f"{self.api_uri}/v3/webhooks",
                json=payload,
                headers=headers,
                timeout=15,
            )

        if resp.status_code not in (200, 201):
            raise RuntimeError(f"Nylas webhook upsert failed [{resp.status_code}]: {resp.text}")

        data: dict[str, Any] = resp.json().get("data", {})
        secret = data.get("webhook_secret")
        if secret and persist_env and self.settings.env_file_path.exists():
            set_key(str(self.settings.env_file_path), "NYLAS_WEBHOOK_SECRET", secret)
        return data
