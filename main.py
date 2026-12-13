import os
import hmac
import hashlib
import base64
import time
import requests
from fastapi import FastAPI, Query, Request, BackgroundTasks, Header, HTTPException, Response
from dotenv import load_dotenv

load_dotenv(override=True)

from services.logger import setup_logger
from services.approvalmax import process_approvalmax_workflow, update_token_cache
from services.nylas_service import verify_nylas_signature
from services.email_workflow import process_nylas_webhook

logger = setup_logger("server")

app = FastAPI(title="Experience Educate Webhook Server")


@app.middleware("http")
async def log_and_handle_all_requests(request: Request, call_next):
    start_time = time.time()
    client_ip = request.client.host if request.client else "unknown"
    logger.info(f"Incoming {request.method} request to {request.url.path} from {client_ip}")

    # Universal challenge interceptor: immediately return 200 OK with plain-text challenge
    challenge = request.query_params.get("challenge") or request.query_params.get("Challenge")
    if challenge:
        logger.info(f"Intercepted Nylas challenge: '{challenge}'. Responding with 200 OK.")
        return Response(content=str(challenge).strip(), media_type="text/plain", status_code=200)

    try:
        response = await call_next(request)
        duration_ms = (time.time() - start_time) * 1000
        logger.info(f"Finished {request.method} {request.url.path} -> Status {response.status_code} ({duration_ms:.2f}ms)")
        return response
    except Exception as exc:
        duration_ms = (time.time() - start_time) * 1000
        logger.error(f"Error handling {request.method} {request.url.path} ({duration_ms:.2f}ms): {exc}", exc_info=True)
        raise exc



@app.get("/health")
@app.get("/")
async def health_check():
    return {"status": "ok", "service": "Experience Educate Webhook Server"}


WEBHOOK_SECRET_B64 = os.getenv("APPROVALMAX_WEBHOOK_KEY", "")
WEBHOOK_SECRET = base64.b64decode(WEBHOOK_SECRET_B64) if WEBHOOK_SECRET_B64 else b""
NYLAS_WEBHOOK_SECRET = os.getenv("NYLAS_WEBHOOK_SECRET", "")


import urllib.parse
from fastapi.responses import RedirectResponse


@app.get("/auth/approvalmax")
async def start_approvalmax_auth():
    """Redirects user to ApprovalMax OAuth authorization page with valid scopes."""
    client_id = os.getenv("APPROVALMAX_CLIENT_ID")
    redirect_uri = os.getenv("APPROVALMAX_REDIRECT_URI")
    scope = os.getenv("APPROVALMAX_SCOPES", "openid https://www.approvalmax.com/scopes/public_api offline_access")

    params = {
        "client_id": client_id,
        "response_type": "code",
        "scope": scope,
        "redirect_uri": redirect_uri
    }
    auth_url = f"https://identity.approvalmax.com/connect/authorize?{urllib.parse.urlencode(params)}"
    return RedirectResponse(url=auth_url)


@app.get("/callback")
async def oauth_callback(
        request: Request,
        code: str = Query(None, description="The 5-minute one-time authorization code"),
        state: str = Query(None, description="The CSRF state parameter passed in auth URL"),
        error: str = Query(None, description="Error code if authorization was denied"),
        error_description: str = Query(None, description="Detailed error description")
):
    logger.info("ApprovalMax OAuth callback received")

    # 1. Check if user denied access or an error occurred
    if error:
        logger.error(f"Authorization Error: {error} - {error_description}")
        return {
            "status": "error",
            "error": error,
            "error_description": error_description
        }

    logger.info(f"Authorization Code: {code[:10]}..., State: {state}")

    # 2. Automatically exchange authorization code for access_token and refresh_token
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

    logger.info("Exchanging authorization code for tokens...")
    token_resp = requests.post(token_url, data=payload, headers=headers)

    if token_resp.status_code == 200:
        tokens = token_resp.json()
        access_token = tokens.get("access_token")
        refresh_token = tokens.get("refresh_token")

        try:
            env_path = os.path.join(os.path.dirname(__file__), ".env")
            from dotenv import set_key
            if access_token:
                set_key(env_path, "INITIAL_ACCESS_TOKEN", access_token)
            if refresh_token:
                set_key(env_path, "INITIAL_REFRESH_TOKEN", refresh_token)
        except Exception:
            pass

        update_token_cache(access_token, refresh_token)
        logger.info("OAuth exchange successful! In-memory token cache updated.")

        return {
            "status": "success",
            "message": "OAuth exchange successful! ApprovalMax is now authorized and connected.",
            "access_token_preview": f"{access_token[:15]}...",
            "refresh_token_preview": f"{refresh_token[:15]}...",
            "INITIAL_ACCESS_TOKEN": access_token,
            "INITIAL_REFRESH_TOKEN": refresh_token
        }
    else:
        logger.error(f"Failed to exchange code for tokens [{token_resp.status_code}]: {token_resp.text}")
        return {
            "status": "error",
            "message": f"Failed to exchange token: {token_resp.text}",
            "status_code": token_resp.status_code
        }


@app.post("/webhook/approvalmax")
async def handle_approvalmax_webhook(
        request: Request,
        background_tasks: BackgroundTasks,
        x_am_signature: str = Header(None)
):
    logger.info("ApprovalMax webhook POST received")
    if not x_am_signature:
        logger.error("Missing x-am-signature header")
        raise HTTPException(status_code=401, detail="Missing signature header")

    webhook_key = os.getenv("APPROVALMAX_WEBHOOK_KEY", "").strip()
    if not webhook_key:
        logger.error("APPROVALMAX_WEBHOOK_KEY environment variable is missing or empty!")
        raise HTTPException(status_code=500, detail="ApprovalMax webhook key not configured on server")

    raw_payload = await request.body()

    # Try Base64-decoded key first
    try:
        decoded_secret = base64.b64decode(webhook_key)
        computed_hash = hmac.new(decoded_secret, raw_payload, hashlib.sha256).digest()
        computed_sig = base64.b64encode(computed_hash).decode('utf-8')
    except Exception:
        computed_sig = None

    # Fallback to plain UTF-8 key if base64 didn't match or failed
    if not computed_sig or not hmac.compare_digest(computed_sig, x_am_signature):
        plain_hash = hmac.new(webhook_key.encode('utf-8'), raw_payload, hashlib.sha256).digest()
        plain_sig = base64.b64encode(plain_hash).decode('utf-8')
        if not hmac.compare_digest(plain_sig, x_am_signature):
            logger.error("Invalid ApprovalMax webhook signature received. Verification failed.")
            raise HTTPException(status_code=401, detail="Invalid signature")

    payload = await request.json()
    logger.info(f"ApprovalMax payload verified: {payload}")
    background_tasks.add_task(process_approvalmax_workflow, payload)

    return {"status": "received", "message": "Processing in background"}


@app.get("/webhook/nylas")
async def nylas_webhook_challenge(
        request: Request,
        challenge: str = Query(None, description="Nylas verification challenge string")
):
    """
    Handles Nylas webhook registration challenge.
    """
    challenge_val = challenge or request.query_params.get("challenge") or request.query_params.get("Challenge")
    logger.info(f"Nylas challenge query received: '{challenge_val}'")
    if challenge_val:
        return Response(content=str(challenge_val).strip(), media_type="text/plain", status_code=200)
    return Response(content="Nylas webhook endpoint active", media_type="text/plain", status_code=200)


@app.post("/webhook/nylas")
async def handle_nylas_webhook(
        request: Request,
        background_tasks: BackgroundTasks,
        x_nylas_signature: str = Header(None)
):
    """
    Receives incoming Nylas webhook events (e.g. message.created),
    verifies HMAC SHA256 signature, and schedules processing in background.
    """
    logger.info("Nylas webhook POST event received")
    raw_payload = await request.body()

    # Verify signature if secret is configured
    secret = os.getenv("NYLAS_WEBHOOK_SECRET") or NYLAS_WEBHOOK_SECRET
    if secret:
        if not x_nylas_signature:
            logger.error("Missing x-nylas-signature header")
            raise HTTPException(status_code=401, detail="Missing signature header")

        if not verify_nylas_signature(raw_payload, x_nylas_signature, secret):
            logger.error("Invalid Nylas webhook signature received.")
            raise HTTPException(status_code=401, detail="Invalid signature")

    payload = await request.json()
    logger.info(f"Nylas Webhook Verified: {payload}")
    background_tasks.add_task(process_nylas_webhook, payload)

    return {"status": "received", "message": "Processing Nylas email event in background"}


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(
        "main:app",
        host="0.0.0.0",
        port=8000,
        reload=True,
        reload_excludes=[".env", "downloads/*", "bills_log.csv", "*.csv", "*.json", "logs/*"]
    )