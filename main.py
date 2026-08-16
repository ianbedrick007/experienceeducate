import os
import hmac
import hashlib
import base64
from fastapi import FastAPI, Query, Request, BackgroundTasks, Header, HTTPException
import logging
import requests
from dotenv import load_dotenv

load_dotenv(override=True)

from services.approvalmax import process_approvalmax_workflow, update_token_cache

logging.basicConfig(level=logging.INFO)
app = FastAPI()

WEBHOOK_SECRET_B64 = os.getenv("APPROVALMAX_WEBHOOK_KEY", "")
WEBHOOK_SECRET = base64.b64decode(WEBHOOK_SECRET_B64) if WEBHOOK_SECRET_B64 else b""


@app.get("/callback")
async def oauth_callback(
        request: Request,
        code: str = Query(None, description="The 5-minute one-time authorization code"),
        state: str = Query(None, description="The CSRF state parameter passed in auth URL"),
        error: str = Query(None, description="Error code if authorization was denied"),
        error_description: str = Query(None, description="Detailed error description")
):
    print("\n" + "=" * 60)
    print("📥 APPROVALMAX OAUTH CALLBACK RECEIVED")
    print("=" * 60)

    # 1. Check if user denied access or an error occurred
    if error:
        print(f"❌ Authorization Error: {error}")
        print(f"   Description: {error_description}")
        print("=" * 60 + "\n")
        return {
            "status": "error",
            "error": error,
            "error_description": error_description
        }

    # 2. Extract and print parameters
    print(f"✅ Authorization Code : {code}")
    print(f"🔑 State Parameter   : {state}")
    print(f"🌐 Full Request URL  : {request.url}")
    print("=" * 60)

    # 3. Automatically exchange authorization code for access_token and refresh_token
    token_url = "https://identity.approvalmax.com/connect/token"
    payload = {
        "grant_type": "authorization_code",
        "client_id": os.getenv("APPROVALMAX_CLIENT_ID"),
        "client_secret": os.getenv("APPROVALMAX_CLIENT_SECRET"),
        "code": code,
        "redirect_uri": os.getenv("APPROVALMAX_REDIRECT_URI")
    }
    headers = {
        "Content-Type": "application/x-www-form-urlencoded",
        "Accept": "application/json"
    }

    print("🔄 Automatically exchanging authorization code for tokens...")
    token_resp = requests.post(token_url, data=payload, headers=headers)

    if token_resp.status_code == 200:
        tokens = token_resp.json()
        access_token = tokens.get("access_token")
        refresh_token = tokens.get("refresh_token")

        env_path = os.path.join(os.path.dirname(__file__), ".env")
        from dotenv import set_key
        if access_token:
            set_key(env_path, "INITIAL_ACCESS_TOKEN", access_token)
        if refresh_token:
            set_key(env_path, "INITIAL_REFRESH_TOKEN", refresh_token)

        update_token_cache(access_token, refresh_token)

        print("🎉 SUCCESS! Tokens received and stored in .env")
        print(f"   Access Token  : {access_token[:15]}...")
        print(f"   Refresh Token : {refresh_token[:15] if refresh_token else 'None'}...")
        print("=" * 60 + "\n")

        return {
            "status": "success",
            "message": "OAuth exchange successful! Tokens have been automatically saved to .env.",
            "tokens_saved": True
        }
    else:
        print(f"❌ Failed to exchange code for tokens [{token_resp.status_code}]: {token_resp.text}")
        print("=" * 60 + "\n")
        return {
            "status": "error",
            "message": f"Failed to exchange token: {token_resp.text}",
            "status_code": token_resp.status_code
        }


@app.post("/webhook/approvalmax")
async def handle_webhook(
        request: Request,
        background_tasks: BackgroundTasks,
        x_am_signature: str = Header(None)
):
    print("Webhook received")
    if not x_am_signature:
        raise HTTPException(status_code=401, detail="Missing signature header")

    # We need the raw body to compute the HMAC signature correctly
    raw_payload = await request.body()
    print(f"Raw payload: {raw_payload}")
    # Calculate HMAC SHA256
    computed_hash = hmac.new(WEBHOOK_SECRET, raw_payload, hashlib.sha256).digest()
    computed_signature = base64.b64encode(computed_hash).decode('utf-8')

    # Compare signatures securely
    if not hmac.compare_digest(computed_signature, x_am_signature):
        print("Invalid webhook signature received.")
        raise HTTPException(status_code=401, detail="Invalid signature")

    # Proceed with parsing JSON and normal processing
    payload = await request.json()

    print(f"Webhook received: {payload}")
    background_tasks.add_task(process_approvalmax_workflow, payload)

    return {"status": "received", "message": "Processing in background"}
