"""Pure OpenRouter multimodal LLM client for PDF/image analysis and structured JSON extraction."""

from __future__ import annotations

import base64
import json
import os
import re
from typing import Any

from openai import OpenAI

from app.core.config import Settings, get_settings
from app.core.logging import get_logger

logger = get_logger("integrations.openrouter")

_MIME_BY_EXTENSION: dict[str, str] = {
    ".pdf": "application/pdf",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".png": "image/png",
    ".webp": "image/webp",
}


def parse_json_object(raw_text: str) -> dict[str, Any]:
    """Strip optional markdown code fences and parse a JSON object from LLM output."""
    if not raw_text:
        return {}
    cleaned = raw_text.strip()
    if cleaned.startswith("```"):
        cleaned = re.sub(r"^```(?:json)?\s*", "", cleaned)
        cleaned = re.sub(r"\s*```$", "", cleaned).strip()

    try:
        parsed = json.loads(cleaned)
        return parsed if isinstance(parsed, dict) else {}
    except Exception:
        match = re.search(r"\{[\s\S]*\}", raw_text)
        if match:
            try:
                parsed = json.loads(match.group(0))
                return parsed if isinstance(parsed, dict) else {}
            except Exception:
                pass
    return {}


def encode_file_as_data_uri(file_path: str) -> tuple[str, str] | None:
    """Read a PDF or image file and return (mime_type, data_uri)."""
    if not file_path or not os.path.exists(file_path):
        return None
    ext = os.path.splitext(file_path)[1].lower()
    mime_type = _MIME_BY_EXTENSION.get(ext, "application/pdf")
    with open(file_path, "rb") as handle:
        raw_bytes = handle.read()
    b64_str = base64.b64encode(raw_bytes).decode("utf-8")
    return mime_type, f"data:{mime_type};base64,{b64_str}"


class OpenRouterClient:
    """Pure multimodal client targeting OpenRouter's OpenAI-compatible API."""

    def __init__(self, settings: Settings | None = None) -> None:
        self.settings = settings or get_settings()

    @property
    def is_configured(self) -> bool:
        return bool((self.settings.OPENROUTER_API_KEY or "").strip())

    def complete_json(
        self,
        system_prompt: str,
        user_prompt: str,
        attachment_paths: list[str] | None = None,
        temperature: float = 0.0,
        model: str | None = None,
    ) -> dict[str, Any]:
        """
        Send text + base64 PDF/image attachments to OpenRouter and parse the JSON object reply.
        """
        if not self.is_configured:
            raise RuntimeError("OPENROUTER_API_KEY is not configured.")

        active_model = model or self.settings.OPENROUTER_MODEL or "google/gemini-3.7-flash"
        client = OpenAI(
            base_url=self.settings.OPENROUTER_BASE_URL,
            api_key=self.settings.OPENROUTER_API_KEY,
        )

        content_blocks: list[dict[str, Any]] = [{"type": "text", "text": user_prompt}]
        for path in attachment_paths or []:
            try:
                encoded = encode_file_as_data_uri(path)
                if encoded is not None:
                    mime_type, data_uri = encoded
                    content_blocks.append(
                        {"type": "image_url", "image_url": {"url": data_uri}}
                    )
                    logger.info(
                        f"Attached multimodal document '{os.path.basename(path)}' ({mime_type}) for '{active_model}'."
                    )
            except Exception as exc:
                logger.warning(f"Failed encoding attachment '{path}' for OpenRouter: {exc}")

        response = client.chat.completions.create(
            model=active_model,
            messages=[
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": content_blocks},
            ],
            temperature=temperature,
        )
        raw_reply = (response.choices[0].message.content or "").strip()
        parsed = parse_json_object(raw_reply)
        if not parsed and raw_reply:
            parsed = {"_raw_unparsed_text": raw_reply}
        return parsed
