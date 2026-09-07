import os
import sys
import requests
from dotenv import load_dotenv, set_key

load_dotenv(override=True)

NYLAS_API_KEY = os.getenv("NYLAS_API_KEY")
NYLAS_API_URI = os.getenv("NYLAS_API_URI", "https://api.us.nylas.com")


def list_webhooks():
    """Lists all registered Nylas webhooks."""
    url = f"{NYLAS_API_URI}/v3/webhooks"
    headers = {"Authorization": f"Bearer {NYLAS_API_KEY}"}
    r = requests.get(url, headers=headers)
    if r.status_code == 200:
        hooks = r.json().get("data", [])
        print(f"\n--- Registered Nylas Webhooks ({len(hooks)}) ---")
        for h in hooks:
            print(f"• ID: {h.get('id')} | Status: {h.get('status')} | URL: {h.get('webhook_url')}")
        return hooks
    else:
        print(f"Error fetching webhooks [{r.status_code}]: {r.text}")
        return []


def update_webhook_url(new_url: str):
    """Updates existing webhook URL or creates a new one if none exists."""
    new_url = new_url.strip()
    if not new_url.startswith("http://") and not new_url.startswith("https://"):
        new_url = f"https://{new_url}"

    if not new_url.endswith("/webhook/nylas"):
        new_url = new_url.rstrip("/") + "/webhook/nylas"

    hooks = list_webhooks()
    headers = {
        "Authorization": f"Bearer {NYLAS_API_KEY}",
        "Content-Type": "application/json"
    }

    if hooks:
        webhook_id = hooks[0]["id"]
        url = f"{NYLAS_API_URI}/v3/webhooks/{webhook_id}"
        payload = {
            "webhook_url": new_url,
            "trigger_types": ["message.created"],
            "description": "Fiscal Document Email Webhook"
        }
        print(f"\nUpdating webhook {webhook_id} to: {new_url}...")
        r = requests.put(url, json=payload, headers=headers)
        if r.status_code == 200:
            data = r.json().get("data", {})
            secret = data.get("webhook_secret")
            if secret:
                set_key(".env", "NYLAS_WEBHOOK_SECRET", secret)
            print(f"SUCCESS: Webhook updated! Status: {data.get('status')}")
        else:
            print(f"Update failed [{r.status_code}]: {r.text}")
    else:
        url = f"{NYLAS_API_URI}/v3/webhooks"
        payload = {
            "webhook_url": new_url,
            "trigger_types": ["message.created"],
            "description": "Fiscal Document Email Webhook"
        }
        print(f"\nCreating new webhook with URL: {new_url}...")
        r = requests.post(url, json=payload, headers=headers)
        if r.status_code == 200:
            data = r.json().get("data", {})
            secret = data.get("webhook_secret")
            if secret:
                set_key(".env", "NYLAS_WEBHOOK_SECRET", secret)
            print(f"SUCCESS: Webhook created! Status: {data.get('status')}")
        else:
            print(f"Creation failed [{r.status_code}]: {r.text}")


if __name__ == "__main__":
    if len(sys.argv) > 1:
        new_tunnel_url = sys.argv[1]
        update_webhook_url(new_tunnel_url)
    else:
        list_webhooks()
