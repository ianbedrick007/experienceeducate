import os
import re
import sys
import time
import subprocess
import threading
import requests
from dotenv import load_dotenv, set_key

load_dotenv(override=True)

NYLAS_API_KEY = os.getenv("NYLAS_API_KEY")
NYLAS_API_URI = os.getenv("NYLAS_API_URI", "https://api.us.nylas.com")


def update_nylas_webhook(public_url: str):
    """
    Synchronize and configure the Nylas webhook endpoint with the Nylas API.

    Queries the Nylas API for existing webhooks using configured API credentials.
    If a webhook is already registered, its callback destination is modified to
    point to the designated path on the provided host. If no webhook exists, a new
    webhook registration is created for tracking message creation events. When
    successful, the corresponding webhook secret is saved to the environment file.

    :param public_url: The base public URL to which the webhook path will be
        appended.
    :return: None.
    """
    webhook_url = public_url.rstrip("/") + "/webhook/nylas"
    headers = {
        "Authorization": f"Bearer {NYLAS_API_KEY}",
        "Content-Type": "application/json"
    }

    # Fetch existing webhooks
    list_url = f"{NYLAS_API_URI}/v3/webhooks"
    try:
        resp = requests.get(list_url, headers=headers, timeout=10)
        hooks = resp.json().get("data", []) if resp.status_code == 200 else []
    except Exception:
        hooks = []

    if hooks:
        webhook_id = hooks[0]["id"]
        url = f"{NYLAS_API_URI}/v3/webhooks/{webhook_id}"
        payload = {
            "webhook_url": webhook_url,
            "trigger_types": ["message.created"],
            "description": "Fiscal Document Email Webhook"
        }
        r = requests.put(url, json=payload, headers=headers, timeout=15)
        if r.status_code == 200:
            data = r.json().get("data", {})
            secret = data.get("webhook_secret")
            if secret:
                set_key(".env", "NYLAS_WEBHOOK_SECRET", secret)
            print(f"\n[Nylas Auto-Sync] SUCCESS: Webhook updated to {webhook_url} (Status: {data.get('status')})")
        else:
            print(f"\n[Nylas Auto-Sync] Update failed [{r.status_code}]: {r.text}")
    else:
        url = f"{NYLAS_API_URI}/v3/webhooks"
        payload = {
            "webhook_url": webhook_url,
            "trigger_types": ["message.created"],
            "description": "Fiscal Document Email Webhook"
        }
        r = requests.post(url, json=payload, headers=headers, timeout=15)
        if r.status_code == 200:
            data = r.json().get("data", {})
            secret = data.get("webhook_secret")
            if secret:
                set_key(".env", "NYLAS_WEBHOOK_SECRET", secret)
            print(f"\n[Nylas Auto-Sync] SUCCESS: Created webhook with URL {webhook_url} (Status: {data.get('status')})")
        else:
            print(f"\n[Nylas Auto-Sync] Creation failed [{r.status_code}]: {r.text}")


def main():
    """
    Launch and orchestrate the local webhook server and public tunnel.

    Execute the primary lifecycle for the webhook system by initializing the
    FastAPI server in a background subprocess, provisioning an external ingress
    endpoint using Cloudflare Tunnel, and synchronizing the acquired public URL
    with the Nylas webhook service. Manage output streaming via background
    threads and sustain execution until interrupted, ensuring clean termination
    of managed child processes upon exit.

    :return: None.
    :rtype: None
    :raises OSError: If the server executable or Cloudflare binary cannot be
        located or executed.
    """
    print("=" * 70)
    print("🚀 STARTING EXPERIENCE EDUCATE WEBHOOK SYSTEM")
    print("=" * 70)

    # 1. Start FastAPI server in a background process
    python_exe = sys.executable
    print("\n[1/3] Starting FastAPI server on port 8000...")
    server_proc = subprocess.Popen(
        [python_exe, "main.py"],
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        bufsize=1
    )

    def stream_server_output():
        for line in server_proc.stdout:
            sys.stdout.write(f"[Server] {line}")

    threading.Thread(target=stream_server_output, daemon=True).start()
    time.sleep(2)

    # 2. Start Cloudflare Tunnel
    print("\n[2/3] Launching Cloudflare Tunnel...")
    cloudflared_exe = os.path.join(os.path.dirname(__file__), "cloudflared.exe")
    if not os.path.exists(cloudflared_exe):
        cloudflared_exe = "cloudflared.exe"

    tunnel_proc = subprocess.Popen(
        [cloudflared_exe, "tunnel", "--url", "http://127.0.0.1:8000"],
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        bufsize=1
    )

    found_url = None
    url_pattern = re.compile(r"https://[a-zA-Z0-9-]+\.trycloudflare\.com")

    for line in tunnel_proc.stdout:
        match = url_pattern.search(line)
        if match:
            found_url = match.group(0)
            print(f"\n[2/3] Cloudflare Tunnel established: {found_url}")
            break

    if not found_url:
        print("[Error] Could not find tunnel URL from cloudflared.")
        return

    # 3. Auto-sync URL with Nylas
    print(f"\n[3/3] Automatically syncing new URL with Nylas...")
    time.sleep(2)
    update_nylas_webhook(found_url)

    print("\n" + "=" * 70)
    print("🎉 SYSTEM FULLY OPERATIONAL & READY TO RECEIVE EMAILS!")
    print(f"👉 Live Webhook: {found_url}/webhook/nylas")
    print("Press Ctrl+C to shut down cleanly.")
    print("=" * 70 + "\n")

    def stream_tunnel_output():
        for line in tunnel_proc.stdout:
            if "error" in line.lower():
                sys.stdout.write(f"[Tunnel] {line}")

    threading.Thread(target=stream_tunnel_output, daemon=True).start()

    try:
        while True:
            time.sleep(1)
    except KeyboardInterrupt:
        print("\nShutting down server and tunnel cleanly...")
        tunnel_proc.terminate()
        server_proc.terminate()
        print("Goodbye!")


if __name__ == "__main__":
    main()
