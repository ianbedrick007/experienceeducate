import os
import hmac
import hashlib
import json
import unittest
from fastapi.testclient import TestClient

from main import app
from services.nylas_service import verify_nylas_signature


class TestNylasWebhookEndpoints(unittest.TestCase):

    def setUp(self):
        self.client = TestClient(app)
        self.secret = "my_nylas_secret_key"

    def test_nylas_challenge_get(self):
        challenge_token = "challenge_123456789_abcdef"
        response = self.client.get(f"/webhook/nylas?challenge={challenge_token}")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.text, challenge_token)

    def test_nylas_signature_verification(self):
        payload_bytes = b'{"specversion":"1.0","type":"message.created","data":{"object":{"id":"msg_123","grant_id":"grant_456"}}}'
        sig = hmac.new(self.secret.encode("utf-8"), payload_bytes, hashlib.sha256).hexdigest()

        # Valid signature
        self.assertTrue(verify_nylas_signature(payload_bytes, sig, self.secret))

        # Invalid signature
        self.assertFalse(verify_nylas_signature(payload_bytes, "invalid_signature", self.secret))

    def test_nylas_webhook_post_flow(self):
        payload = {
            "specversion": "1.0",
            "type": "message.created",
            "data": {
                "object": {
                    "id": "test_msg_999",
                    "grant_id": "test_grant_888"
                }
            }
        }
        payload_bytes = json.dumps(payload).encode("utf-8")
        sig = hmac.new(self.secret.encode("utf-8"), payload_bytes, hashlib.sha256).hexdigest()

        with unittest.mock.patch.dict(os.environ, {"NYLAS_WEBHOOK_SECRET": self.secret}):
            response = self.client.post(
                "/webhook/nylas",
                content=payload_bytes,
                headers={
                    "Content-Type": "application/json",
                    "x-nylas-signature": sig
                }
            )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["status"], "received")


if __name__ == "__main__":
    unittest.main()
