"""Pure ApprovalMax OAuth2 and Public REST API client."""

from __future__ import annotations

import os
import time
import urllib.parse
from typing import Any

import requests
from dotenv import set_key
from sqlalchemy import select

from app.core.config import Settings, get_settings
from app.core.logging import get_logger
from app.core.text import sanitize_filename
from app.models.database import session_scope
from app.models.oauth_tokens import OAuthTokenPayload, OAuthTokenRecord

logger = get_logger("integrations.approvalmax")

_REQUEST_TYPE_PATHS: dict[str, str] = {
    "QBooksBill": "qbooks/bills",
    "QBooksPurchaseOrder": "qbooks/purchase-orders",
    "QBooksExpense": "qbooks/expenses",
    "StandaloneDocument": "standalone/documents",
    "XeroBill": "xero/bills",
    "XeroPurchaseOrder": "xero/purchase-orders",
}

_TOKEN_CACHE: dict[str, Any] = {
    "access_token": None,
    "refresh_token": None,
    "expires_at": 0.0,
}


def reset_token_cache() -> None:
    """Clear in-memory token cache (primarily for unit tests)."""
    _TOKEN_CACHE["access_token"] = None
    _TOKEN_CACHE["refresh_token"] = None
    _TOKEN_CACHE["expires_at"] = 0.0


def update_token_cache(
    access_token: str,
    refresh_token: str | None = None,
    expires_in: int = 3600,
) -> None:
    """Update the in-memory ApprovalMax OAuth2 token cache."""
    _TOKEN_CACHE["access_token"] = access_token
    if refresh_token:
        _TOKEN_CACHE["refresh_token"] = refresh_token
    _TOKEN_CACHE["expires_at"] = time.time() + max(int(expires_in), 60)


class ApprovalMaxClient:
    """Pure HTTP client for ApprovalMax identity and document endpoints."""

    PROVIDER_NAME = "approvalmax"
    USER_AGENT = "ExperienceEducate/2.0"

    def __init__(self, settings: Settings | None = None) -> None:
        self.settings = settings or get_settings()

    def build_authorize_url(self, state: str | None = None) -> str:
        """Construct the ApprovalMax OAuth2 authorization redirect URL."""
        params: dict[str, str] = {
            "client_id": self.settings.APPROVALMAX_CLIENT_ID,
            "response_type": "code",
            "scope": self.settings.APPROVALMAX_SCOPES,
            "redirect_uri": self.settings.APPROVALMAX_REDIRECT_URI,
        }
        if state:
            params["state"] = state
        return f"{self.settings.APPROVALMAX_AUTHORIZE_URL}?{urllib.parse.urlencode(params)}"

    def _persist_tokens(self, payload: OAuthTokenPayload, persist_env: bool = True) -> None:
        """Save fresh tokens to in-memory cache, SQLAlchemy DB, and optional .env file."""
        update_token_cache(
            access_token=payload.access_token,
            refresh_token=payload.refresh_token,
            expires_in=payload.expires_in,
        )

        # 1. Persist in SQLAlchemy oauth_tokens table if initialized
        try:
            with session_scope() as session:
                stmt = select(OAuthTokenRecord).where(
                    OAuthTokenRecord.provider == self.PROVIDER_NAME
                )
                record = session.scalar(stmt)
                expires_at = time.time() + payload.expires_in
                if record is None:
                    record = OAuthTokenRecord(
                        provider=self.PROVIDER_NAME,
                        access_token=payload.access_token,
                        refresh_token=payload.refresh_token,
                        token_type=payload.token_type,
                        scopes=payload.scope or self.settings.APPROVALMAX_SCOPES,
                        expires_at=expires_at,
                    )
                    session.add(record)
                else:
                    record.access_token = payload.access_token
                    if payload.refresh_token:
                        record.refresh_token = payload.refresh_token
                    record.expires_at = expires_at
        except Exception as db_exc:
            logger.debug(f"Skipping DB token persistence: {db_exc}")

        # 2. Keep .env synchronized when present in local/VM deployments
        if persist_env and self.settings.env_file_path.exists():
            try:
                env_str = str(self.settings.env_file_path)
                set_key(env_str, "INITIAL_ACCESS_TOKEN", payload.access_token)
                if payload.refresh_token:
                    set_key(env_str, "INITIAL_REFRESH_TOKEN", payload.refresh_token)
            except Exception as env_exc:
                logger.debug(f"Could not write refreshed tokens to .env: {env_exc}")

    def _load_persisted_tokens(self) -> tuple[str | None, str | None, float]:
        """Load cached, DB-persisted, or .env initial tokens in priority order."""
        if _TOKEN_CACHE["access_token"] or _TOKEN_CACHE["refresh_token"]:
            return (
                _TOKEN_CACHE["access_token"],
                _TOKEN_CACHE["refresh_token"],
                float(_TOKEN_CACHE["expires_at"] or 0.0),
            )

        try:
            with session_scope() as session:
                stmt = select(OAuthTokenRecord).where(
                    OAuthTokenRecord.provider == self.PROVIDER_NAME
                )
                record = session.scalar(stmt)
                if record and (record.access_token or record.refresh_token):
                    _TOKEN_CACHE["access_token"] = record.access_token
                    _TOKEN_CACHE["refresh_token"] = record.refresh_token
                    _TOKEN_CACHE["expires_at"] = float(record.expires_at or 0.0)
                    return (
                        record.access_token,
                        record.refresh_token,
                        float(record.expires_at or 0.0),
                    )
        except Exception:
            pass

        initial_access = self.settings.INITIAL_ACCESS_TOKEN or None
        initial_refresh = self.settings.INITIAL_REFRESH_TOKEN or None
        return initial_access, initial_refresh, 0.0

    def exchange_authorization_code(
        self,
        code: str,
        persist_env: bool = True,
    ) -> OAuthTokenPayload:
        """Exchange a 5-minute OAuth2 authorization code for access and refresh tokens."""
        form_data = {
            "grant_type": "authorization_code",
            "client_id": self.settings.APPROVALMAX_CLIENT_ID,
            "client_secret": self.settings.APPROVALMAX_CLIENT_SECRET,
            "code": code,
            "redirect_uri": self.settings.APPROVALMAX_REDIRECT_URI,
        }
        headers = {
            "Content-Type": "application/x-www-form-urlencoded",
            "Accept": "application/json",
        }
        response = requests.post(
            self.settings.APPROVALMAX_TOKEN_URL,
            data=form_data,
            headers=headers,
            timeout=15,
        )
        if response.status_code != 200:
            raise RuntimeError(
                f"Failed to exchange code [{response.status_code}]: {response.text}"
            )
        token_payload = OAuthTokenPayload.model_validate(response.json())
        self._persist_tokens(token_payload, persist_env=persist_env)
        logger.info("ApprovalMax OAuth authorization code exchanged successfully.")
        return token_payload

    def get_access_token(self, persist_env: bool = True) -> str:
        """Return a valid Bearer access token, refreshing automatically when expired."""
        now = time.time()
        access_token, refresh_token, expires_at = self._load_persisted_tokens()

        if access_token and now < expires_at - 60:
            return access_token

        if not refresh_token:
            if access_token:
                return access_token
            raise RuntimeError(
                "No ApprovalMax refresh token available. Visit /auth/approvalmax to authorize."
            )

        form_data = {
            "grant_type": "refresh_token",
            "refresh_token": refresh_token,
            "client_id": self.settings.APPROVALMAX_CLIENT_ID,
            "client_secret": self.settings.APPROVALMAX_CLIENT_SECRET,
        }
        headers = {"Content-Type": "application/x-www-form-urlencoded"}
        response = requests.post(
            self.settings.APPROVALMAX_TOKEN_URL,
            data=form_data,
            headers=headers,
            timeout=15,
        )
        if response.status_code == 200:
            data = response.json()
            token_payload = OAuthTokenPayload(
                access_token=data["access_token"],
                refresh_token=data.get("refresh_token") or refresh_token,
                expires_in=int(data.get("expires_in", 3600)),
                token_type=data.get("token_type", "Bearer"),
                scope=data.get("scope"),
            )
            self._persist_tokens(token_payload, persist_env=persist_env)
            return token_payload.access_token

        if access_token:
            logger.warning(
                f"ApprovalMax token refresh failed [{response.status_code}]; falling back to cached access token."
            )
            return access_token

        raise RuntimeError(
            f"ApprovalMax token refresh failed [{response.status_code}]: {response.text}. "
            "Visit /auth/approvalmax to re-authorize."
        )

    def resolve_document_endpoint(
        self,
        company_id: str,
        request_id: str,
        request_type: str,
    ) -> str:
        """Resolve the OpenAPI endpoint path for QuickBooks, Standalone, or Xero documents."""
        path = _REQUEST_TYPE_PATHS.get(request_type, "standalone/documents")
        base = self.settings.APPROVALMAX_API_BASE_URL.rstrip("/")
        return f"{base}/companies/{company_id}/{path}/{request_id}"

    def _auth_headers(self, token: str | None = None) -> dict[str, str]:
        bearer = token or self.get_access_token()
        return {
            "Authorization": f"Bearer {bearer}",
            "User-Agent": self.USER_AGENT,
            "Accept": "application/json",
        }

    def get_request_details(
        self,
        company_id: str,
        request_id: str,
        request_type: str,
        token: str | None = None,
    ) -> dict[str, Any] | None:
        """Fetch full document/bill metadata from ApprovalMax."""
        url = self.resolve_document_endpoint(company_id, request_id, request_type)
        response = requests.get(url, headers=self._auth_headers(token), timeout=20)
        if response.status_code == 200:
            return response.json()
        logger.error(
            f"Failed to fetch ApprovalMax details for {request_id} "
            f"[{response.status_code}]: {response.text}"
        )
        return None

    def get_user_profile(
        self,
        company_id: str,
        user_id: str,
        token: str | None = None,
    ) -> dict[str, Any] | None:
        """Fetch an ApprovalMax user profile by ID."""
        base = self.settings.APPROVALMAX_API_BASE_URL.rstrip("/")
        url = f"{base}/companies/{company_id}/userProfiles/{user_id}"
        response = requests.get(url, headers=self._auth_headers(token), timeout=10)
        if response.status_code == 200:
            return response.json()
        return None

    def get_author_info(
        self,
        company_id: str,
        request_id: str,
        request_type: str,
        bill_data: dict[str, Any] | None = None,
        token: str | None = None,
    ) -> dict[str, str | None]:
        """Resolve requester author_id and full name from bill events and userProfiles."""
        author_id: str | None = None
        author_name = "Unknown Author"

        try:
            bearer = token or self.get_access_token()
            details = bill_data or self.get_request_details(
                company_id, request_id, request_type, token=bearer
            )
            if details:
                events = details.get("events", [])
                if isinstance(events, list) and events and isinstance(events[0], dict):
                    author_id = events[0].get("authorId")

            if author_id:
                profile = self.get_user_profile(company_id, author_id, token=bearer)
                if profile:
                    first = str(profile.get("firstName") or "").strip()
                    last = str(profile.get("lastName") or "").strip()
                    author_name = f"{first} {last}".strip() or "Unknown Author"
        except Exception as exc:
            logger.warning(f"Could not resolve author profile for {request_id}: {exc}")

        return {"author_id": author_id, "author_name": author_name}

    def download_attachment(
        self,
        company_id: str,
        request_id: str,
        attachment_id: str,
        file_name: str,
        dest_dir: str,
        token: str | None = None,
    ) -> str | None:
        """Download a single bill attachment from ApprovalMax to dest_dir."""
        base = self.settings.APPROVALMAX_API_BASE_URL.rstrip("/")
        url = f"{base}/companies/{company_id}/requests/{request_id}/attachments/{attachment_id}"
        headers = {
            "Authorization": f"Bearer {token or self.get_access_token()}",
            "User-Agent": self.USER_AGENT,
        }
        try:
            response = requests.get(url, headers=headers, timeout=20)
            if response.status_code == 200:
                os.makedirs(dest_dir, exist_ok=True)
                safe_name = sanitize_filename(file_name) or "attachment.pdf"
                prefix = (attachment_id or "file")[:8]
                file_path = os.path.join(dest_dir, f"{prefix}_{safe_name}")
                with open(file_path, "wb") as handle:
                    handle.write(response.content)
                logger.info(f"Downloaded ApprovalMax attachment: {file_path}")
                return file_path
            logger.error(
                f"Failed to download attachment '{file_name}' [{response.status_code}]: {response.text}"
            )
        except Exception as exc:
            logger.error(f"Attachment download error for '{file_name}': {exc}")
        return None
