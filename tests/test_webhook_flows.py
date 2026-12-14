"""FastAPI endpoint & HMAC webhook flow tests using golden fixtures."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from fastapi.testclient import TestClient

from app.api.dependencies import (
    get_app_settings,
    get_approvalmax_client,
    get_bill_lifecycle_workflow,
    get_fiscal_email_workflow,
)
from app.core.config import Settings
from app.core.sentry import _scrub_sensitive_data, init_sentry
from app.main import create_app
from app.models.database import init_db
from app.models.oauth_tokens import OAuthTokenPayload

FIXTURES_DIR = Path(__file__).resolve().parent / "fixtures"


class TestWebhookAndAuthEndpoints(unittest.TestCase):
    """Test thin HTTP controllers in app/api/ (health, auth, webhooks)."""

    def setUp(self) -> None:
        init_db("sqlite:///:memory:")
        self.am_raw_secret = b"super_secret_approvalmax_signing_key"
        self.am_b64_key = base64.b64encode(self.am_raw_secret).decode("utf-8")
        self.nylas_secret = "nylas_hmac_secret_2026"

        self.test_settings = Settings(
            APP_ENV="test",
            DATABASE_URL="sqlite:///:memory:",
            APPROVALMAX_CLIENT_ID="am_client_123",
            APPROVALMAX_CLIENT_SECRET="am_secret_456",
            APPROVALMAX_REDIRECT_URI="https://educate.example.com/callback",
            APPROVALMAX_WEBHOOK_KEY=self.am_b64_key,
            NYLAS_WEBHOOK_SECRET=self.nylas_secret,
        )

        self.mock_bill_workflow = MagicMock()
        self.mock_email_workflow = MagicMock()
        self.mock_am_client = MagicMock()
        self.mock_am_client.build_authorize_url.return_value = (
            "https://identity.approvalmax.com/connect/authorize?client_id=am_client_123"
        )
        self.mock_am_client.exchange_authorization_code.return_value = OAuthTokenPayload(
            access_token="access_token_abcdef1234567890",
            refresh_token="refresh_token_abcdef1234567890",
            expires_in=3600,
        )

        self.app = create_app(self.test_settings)
        self.app.dependency_overrides[get_app_settings] = lambda: self.test_settings
        self.app.dependency_overrides[get_bill_lifecycle_workflow] = lambda: self.mock_bill_workflow
        self.app.dependency_overrides[get_fiscal_email_workflow] = lambda: self.mock_email_workflow
        self.app.dependency_overrides[get_approvalmax_client] = lambda: self.mock_am_client

        self.client = TestClient(self.app)

    def test_health_endpoints_and_correlation_header(self) -> None:
        for path in ("/", "/health"):
            resp = self.client.get(path)
            self.assertEqual(resp.status_code, 200)
            body = resp.json()
            self.assertEqual(body["status"], "ok")
            self.assertEqual(body["environment"], "test")
            self.assertIn("X-Correlation-ID", resp.headers)

    def test_nylas_challenge_verification(self) -> None:
        token = "challenge_educate_987654321"
        resp = self.client.get(f"/webhook/nylas?challenge={token}")
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.text, token)

        # Universal middleware challenge interception on root path
        root_resp = self.client.get(f"/?Challenge={token}")
        self.assertEqual(root_resp.status_code, 200)
        self.assertEqual(root_resp.text, token)

    def test_nylas_webhook_hmac_verification_and_dispatch(self) -> None:
        raw_bytes = (FIXTURES_DIR / "nylas_message_created_webhook.json").read_bytes()
        valid_sig = hmac.new(
            self.nylas_secret.encode("utf-8"), raw_bytes, hashlib.sha256
        ).hexdigest()

        # Missing signature -> 401
        missing = self.client.post(
            "/webhook/nylas",
            content=raw_bytes,
            headers={"Content-Type": "application/json"},
        )
        self.assertEqual(missing.status_code, 401)

        # Invalid signature -> 401
        bad = self.client.post(
            "/webhook/nylas",
            content=raw_bytes,
            headers={"Content-Type": "application/json", "x-nylas-signature": "bad_sig"},
        )
        self.assertEqual(bad.status_code, 401)
        self.mock_email_workflow.process_webhook.assert_not_called()

        # Valid signature -> 200 + background workflow dispatched
        good = self.client.post(
            "/webhook/nylas",
            content=raw_bytes,
            headers={"Content-Type": "application/json", "x-nylas-signature": valid_sig},
        )
        self.assertEqual(good.status_code, 200)
        self.assertEqual(good.json()["status"], "received")
        self.mock_email_workflow.process_webhook.assert_called_once_with(
            json.loads(raw_bytes.decode("utf-8"))
        )

    def test_approvalmax_webhook_hmac_verification_and_dispatch(self) -> None:
        raw_bytes = (FIXTURES_DIR / "approvalmax_submitted_webhook.json").read_bytes()
        digest = hmac.new(self.am_raw_secret, raw_bytes, hashlib.sha256).digest()
        valid_sig = base64.b64encode(digest).decode("utf-8")

        # Missing header -> 401
        self.assertEqual(
            self.client.post(
                "/webhook/approvalmax",
                content=raw_bytes,
                headers={"Content-Type": "application/json"},
            ).status_code,
            401,
        )

        # Invalid signature -> 401
        self.assertEqual(
            self.client.post(
                "/webhook/approvalmax",
                content=raw_bytes,
                headers={"Content-Type": "application/json", "x-am-signature": "wrong"},
            ).status_code,
            401,
        )

        # Valid Base64 HMAC signature -> 200 + workflow called
        good = self.client.post(
            "/webhook/approvalmax",
            content=raw_bytes,
            headers={"Content-Type": "application/json", "x-am-signature": valid_sig},
        )
        self.assertEqual(good.status_code, 200)
        self.assertEqual(good.json()["status"], "received")
        self.mock_bill_workflow.process_webhook.assert_called_once_with(
            json.loads(raw_bytes.decode("utf-8"))
        )

    def test_oauth_authorize_and_callback_routes(self) -> None:
        redirect_resp = self.client.get("/auth/approvalmax", follow_redirects=False)
        self.assertIn(redirect_resp.status_code, (302, 307))
        self.assertIn("identity.approvalmax.com/connect/authorize", redirect_resp.headers["location"])

        cb_resp = self.client.get("/callback?code=one_time_code_12345")
        self.assertEqual(cb_resp.status_code, 200)
        cb_json = cb_resp.json()
        self.assertEqual(cb_json["status"], "success")
        # Ensure zero token values or token previews ever appear in /callback HTTP responses
        for forbidden_key in (
            "access_token",
            "refresh_token",
            "access_token_preview",
            "refresh_token_preview",
            "INITIAL_ACCESS_TOKEN",
            "INITIAL_REFRESH_TOKEN",
        ):
            self.assertNotIn(forbidden_key, cb_json)
        self.assertNotIn("access_token_abcdef", cb_resp.text)
        self.assertNotIn("refresh_token_abcdef", cb_resp.text)
        self.mock_am_client.exchange_authorization_code.assert_called_once_with("one_time_code_12345")

        denied = self.client.get("/callback?error=access_denied&error_description=User+cancelled")
        self.assertEqual(denied.status_code, 200)
        self.assertEqual(denied.json()["status"], "error")

    @patch("app.core.sentry.sentry_sdk.init")
    def test_sentry_initialization_and_sensitive_data_scrubbing(
        self, mock_sentry_init: MagicMock
    ) -> None:
        # Disabled when SENTRY_DSN is empty
        self.assertFalse(init_sentry(Settings(SENTRY_DSN="")))
        mock_sentry_init.assert_not_called()

        # Enabled when SENTRY_DSN is set
        dsn = "https://public@o12345.ingest.sentry.io/67890"
        self.assertTrue(
            init_sentry(Settings(SENTRY_DSN=dsn, APP_ENV="production", APP_VERSION="2.0.0"))
        )
        mock_sentry_init.assert_called_once()
        init_kwargs = mock_sentry_init.call_args.kwargs
        self.assertEqual(init_kwargs["dsn"], dsn)
        self.assertEqual(init_kwargs["environment"], "production")
        self.assertFalse(init_kwargs["send_default_pii"])

        # Scrub sensitive headers and OAuth code query strings
        raw_event = {
            "request": {
                "headers": {
                    "Authorization": "Bearer super_secret",
                    "x-am-signature": "am_sig_123",
                    "x-nylas-signature": "nylas_sig_456",
                    "Content-Type": "application/json",
                },
                "query_string": "code=secret_oauth_code_999&state=abc",
            }
        }
        scrubbed = _scrub_sensitive_data(raw_event, {})
        headers = scrubbed["request"]["headers"]
        self.assertEqual(headers["Authorization"], "[REDACTED]")
        self.assertEqual(headers["x-am-signature"], "[REDACTED]")
        self.assertEqual(headers["x-nylas-signature"], "[REDACTED]")
        self.assertEqual(headers["Content-Type"], "application/json")
        self.assertEqual(scrubbed["request"]["query_string"], "code=[REDACTED]&state=abc")


if __name__ == "__main__":
    unittest.main()
