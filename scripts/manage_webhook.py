"""CLI utility to inspect/update Nylas webhooks and send signed local webhook simulations."""

from __future__ import annotations

import argparse
import base64
import hashlib
import hmac
import json
import sys
from pathlib import Path

import requests

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from app.core.config import get_settings  # noqa: E402
from app.integrations.nylas import NylasClient  # noqa: E402


def list_nylas_webhooks(client: NylasClient) -> list[dict]:
    """Print and return all registered Nylas webhooks."""
    hooks = client.list_webhooks()
    print(f"\n--- Registered Nylas Webhooks ({len(hooks)}) ---")
    for hook in hooks:
        print(
            f"  * ID: {hook.get('id')} | Status: {hook.get('status')} | URL: {hook.get('webhook_url')}"
        )
    return hooks


def update_nylas_webhook_url(client: NylasClient, new_url: str) -> None:
    """Create or update the primary Nylas webhook destination URL."""
    list_nylas_webhooks(client)
    print(f"\nUpserting Nylas webhook to: {new_url} ...")
    data = client.upsert_webhook(new_url)
    print(
        f"SUCCESS: Nylas webhook configured -> {data.get('webhook_url', new_url)} "
        f"(status={data.get('status')})"
    )


def simulate_approvalmax_webhook(base_url: str) -> None:
    """Send an HMAC-signed test ApprovalMax webhook POST to base_url."""
    settings = get_settings()
    key_b64 = (settings.APPROVALMAX_WEBHOOK_KEY or "").strip()
    if not key_b64:
        raise RuntimeError("APPROVALMAX_WEBHOOK_KEY is missing in .env")

    try:
        secret_bytes = base64.b64decode(key_b64)
    except Exception:
        secret_bytes = key_b64.encode("utf-8")

    payload = {
        "Events": [
            {
                "EventType": "Submitted for approval",
                "EventSubType": "SubmittedByRequester",
                "RequestType": "QBooksBill",
                "RequestId": "12345678-1234-1234-1234-123456789012",
                "CompanyId": "abcdef12-abcd-abcd-abcd-abcdef123456",
                "TimeStamp": "2026-12-13T12:00:00.0000000+00:00",
            }
        ],
        "Entropy": "LocalCliSimulation",
    }
    raw_bytes = json.dumps(payload, separators=(",", ":")).encode("utf-8")
    digest = hmac.new(secret_bytes, raw_bytes, hashlib.sha256).digest()
    sig = base64.b64encode(digest).decode("utf-8")

    url = f"{base_url.rstrip('/')}/webhook/approvalmax"
    resp = requests.post(
        url,
        data=raw_bytes,
        headers={"Content-Type": "application/json", "x-am-signature": sig},
        timeout=15,
    )
    print(f"POST {url} -> [{resp.status_code}] {resp.text}")


def simulate_nylas_webhook(base_url: str) -> None:
    """Send an HMAC-signed test Nylas message.created webhook POST to base_url."""
    settings = get_settings()
    secret = (settings.NYLAS_WEBHOOK_SECRET or "").strip()
    payload = {
        "specversion": "1.0",
        "type": "message.created",
        "id": "sim-event-001",
        "data": {"object": {"id": "sim_msg_001", "grant_id": "sim_grant_001"}},
    }
    raw_bytes = json.dumps(payload, separators=(",", ":")).encode("utf-8")
    headers = {"Content-Type": "application/json"}
    if secret:
        headers["x-nylas-signature"] = hmac.new(
            secret.encode("utf-8"), raw_bytes, hashlib.sha256
        ).hexdigest()

    url = f"{base_url.rstrip('/')}/webhook/nylas"
    resp = requests.post(url, data=raw_bytes, headers=headers, timeout=15)
    print(f"POST {url} -> [{resp.status_code}] {resp.text}")


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Manage Nylas webhook registrations or send signed local simulations."
    )
    parser.add_argument(
        "url",
        nargs="?",
        help="Optional public base URL (or full /webhook/nylas URL) to register with Nylas.",
    )
    parser.add_argument(
        "--simulate",
        choices=["approvalmax", "nylas"],
        help="Send a signed mock webhook payload to --target.",
    )
    parser.add_argument(
        "--target",
        default="http://127.0.0.1:8000",
        help="Target server base URL for --simulate (default: http://127.0.0.1:8000).",
    )
    args = parser.parse_args()

    if args.simulate == "approvalmax":
        simulate_approvalmax_webhook(args.target)
        return
    if args.simulate == "nylas":
        simulate_nylas_webhook(args.target)
        return

    client = NylasClient(get_settings())
    if args.url:
        update_nylas_webhook_url(client, args.url)
    else:
        list_nylas_webhooks(client)


if __name__ == "__main__":
    main()
