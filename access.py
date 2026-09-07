import os
from dotenv import load_dotenv

import requests
import os
from dotenv import load_dotenv

import requests

load_dotenv()

TOKEN_URL = "https://identity.approvalmax.com/connect/token"

# Replace this with the fresh 5-minute code you just got from /callback
AUTHORIZATION_CODE = "4A3D39571DCED873D2BA8631223521737247CD92F1CD8E811F9E179355E4AB6C"

# 1. Payload as form-urlencoded (client_secret_post)
payload = {
    "grant_type": "authorization_code",
    "client_id": os.getenv("APPROVALMAX_CLIENT_ID"),
    "client_secret": os.getenv("APPROVALMAX_CLIENT_SECRET"),
    "code": AUTHORIZATION_CODE,
    "redirect_uri": os.getenv("APPROVALMAX_REDIRECT_URI")
}

headers = {
    "Content-Type": "application/x-www-form-urlencoded",
    "Accept": "application/json"
}

print("Sending token request...")
response = requests.post(TOKEN_URL, data=payload, headers=headers)

print(f"Status Code: {response.status_code}")
print(f"Response: {response.text}")