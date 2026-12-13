"""Webhook HMAC signature verification utilities."""

from __future__ import annotations

import base64
import hashlib
import hmac


def verify_approvalmax_signature(
    raw_body: bytes,
    signature_header: str | None,
    webhook_key: str,
) -> bool:
    """
    Verify ApprovalMax 'x-am-signature' HMAC-SHA256 Base64 signature.

    Supports both Base64-encoded webhook keys (standard ApprovalMax format)
    and plain UTF-8 keys as a fallback, using constant-time comparison.
    """
    clean_sig = (signature_header or "").strip()
    clean_key = (webhook_key or "").strip()
    if not clean_sig or not clean_key:
        return False

    # 1. Primary: Base64-decoded secret key
    try:
        decoded_secret = base64.b64decode(clean_key)
        computed_digest = hmac.new(decoded_secret, raw_body, hashlib.sha256).digest()
        computed_sig = base64.b64encode(computed_digest).decode("utf-8")
        if hmac.compare_digest(computed_sig, clean_sig):
            return True
    except Exception:
        pass

    # 2. Fallback: Plain UTF-8 secret key
    plain_digest = hmac.new(clean_key.encode("utf-8"), raw_body, hashlib.sha256).digest()
    plain_sig = base64.b64encode(plain_digest).decode("utf-8")
    return hmac.compare_digest(plain_sig, clean_sig)


def verify_nylas_signature(
    raw_body: bytes,
    signature_header: str | None,
    webhook_secret: str | None = None,
) -> bool:
    """
    Verify Nylas 'x-nylas-signature' HMAC-SHA256 hex signature.

    When webhook_secret is empty/unconfigured, verification returns True
    to allow unauthenticated local testing; when configured, a valid
    constant-time matching signature header is mandatory.
    """
    clean_secret = (webhook_secret or "").strip()
    if not clean_secret:
        return True

    clean_sig = (signature_header or "").strip().lower()
    if not clean_sig:
        return False

    computed_hex = hmac.new(
        clean_secret.encode("utf-8"),
        raw_body,
        hashlib.sha256,
    ).hexdigest().lower()

    return hmac.compare_digest(computed_hex, clean_sig)
