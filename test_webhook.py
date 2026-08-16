import os
import json
import hmac
import hashlib
import base64
import requests
from dotenv import load_dotenv

load_dotenv()

# Change to the port your FastAPI server is actually running on
LOCAL_WEBHOOK_URL = "https://nondecorous-contradictiously-kennedi.ngrok-free.dev/webhook/approvalmax"

# 1. Grab the secret and Base64 decode it (just like the server does)
WEBHOOK_SECRET_B64 = os.getenv("APPROVALMAX_WEBHOOK_KEY", "")
WEBHOOK_SECRET = base64.b64decode(WEBHOOK_SECRET_B64) if WEBHOOK_SECRET_B64 else b""

# 2. Create a mock payload for "Submitted for approval"
mock_payload = {
    "Events": [
        {
            "EventType": "Submitted for approval",
            "EventSubType": "SubmittedByRequester",
            "RequestType": "XeroBill",
            "RequestId": "12345678-1234-1234-1234-123456789012",
            "CompanyId": "abcdef12-abcd-abcd-abcd-abcdef123456",
            "TimeStamp": "2026-07-29T12:00:00.0000000+00:00"
        }
    ],
    "Entropy": "RandomStringForTesting123"
}

# Convert payload to strict JSON string without extra spaces, then to bytes
raw_payload = json.dumps(mock_payload, separators=(',', ':')).encode('utf-8')

# 3. Calculate the HMAC SHA256 Signature
computed_hash = hmac.new(WEBHOOK_SECRET, raw_payload, hashlib.sha256).digest()
computed_signature = base64.b64encode(computed_hash).decode('utf-8')

# 4. Set headers and send the POST request
headers = {
    "Content-Type": "application/json",
    "x-am-signature": computed_signature
}

print(f"Sending Mock Webhook to {LOCAL_WEBHOOK_URL}...")
try:
    response = requests.post(LOCAL_WEBHOOK_URL, data=raw_payload, headers=headers)
    print(f"Status Code: {response.status_code}")
    print(f"Response Body: {response.text}")
except requests.exceptions.ConnectionError:
    print("❌ Connection Error: Is your FastAPI server running?")
