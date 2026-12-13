"""Local development launcher: starts FastAPI (uvicorn), Cloudflare Quick Tunnel, and Nylas webhook sync."""

from __future__ import annotations

import argparse
import os
import re
import subprocess
import sys
import threading
import time
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from app.core.config import get_settings  # noqa: E402
from app.integrations.nylas import NylasClient  # noqa: E402

_TUNNEL_URL_PATTERN = re.compile(r"https://[a-zA-Z0-9-]+\.trycloudflare\.com")


def _resolve_cloudflared_binary() -> str:
    root_binary = PROJECT_ROOT / ("cloudflared.exe" if os.name == "nt" else "cloudflared")
    if root_binary.exists():
        return str(root_binary)
    return "cloudflared.exe" if os.name == "nt" else "cloudflared"


def run_local(
    host: str = "0.0.0.0",
    port: int = 8000,
    enable_tunnel: bool = True,
    sync_nylas: bool = True,
    reload_server: bool = True,
) -> None:
    """Start uvicorn server and optional Cloudflare Tunnel + Nylas webhook auto-registration."""
    settings = get_settings()
    print("=" * 72)
    print(f"STARTING {settings.APP_NAME.upper()} (v{settings.APP_VERSION})")
    print("=" * 72)

    uvicorn_cmd = [
        sys.executable,
        "-m",
        "uvicorn",
        "app.main:app",
        "--host",
        host,
        "--port",
        str(port),
    ]
    if reload_server:
        uvicorn_cmd.extend(
            [
                "--reload",
                "--reload-exclude",
                ".env",
                "--reload-exclude",
                "downloads/*",
                "--reload-exclude",
                "logs/*",
                "--reload-exclude",
                "*.csv",
                "--reload-exclude",
                "*.db",
            ]
        )

    print(f"\n[1/3] Starting FastAPI server on http://{host}:{port} ...")
    server_proc = subprocess.Popen(
        uvicorn_cmd,
        cwd=str(PROJECT_ROOT),
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        bufsize=1,
    )

    def _stream_server() -> None:
        assert server_proc.stdout is not None
        for line in server_proc.stdout:
            sys.stdout.write(f"[Server] {line}")

    threading.Thread(target=_stream_server, daemon=True).start()
    time.sleep(2)

    tunnel_proc: subprocess.Popen[str] | None = None
    if enable_tunnel:
        print("\n[2/3] Launching Cloudflare Quick Tunnel ...")
        cloudflared_bin = _resolve_cloudflared_binary()
        tunnel_proc = subprocess.Popen(
            [cloudflared_bin, "tunnel", "--url", f"http://127.0.0.1:{port}"],
            cwd=str(PROJECT_ROOT),
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            bufsize=1,
        )

        found_url: str | None = None
        assert tunnel_proc.stdout is not None
        for line in tunnel_proc.stdout:
            match = _TUNNEL_URL_PATTERN.search(line)
            if match:
                found_url = match.group(0)
                print(f"[2/3] Cloudflare Tunnel established: {found_url}")
                break

        if not found_url:
            print("[Error] Could not obtain public URL from cloudflared output.")
            tunnel_proc.terminate()
            server_proc.terminate()
            return

        if sync_nylas and settings.NYLAS_API_KEY:
            print("\n[3/3] Synchronizing public webhook URL with Nylas ...")
            time.sleep(2)
            try:
                data = NylasClient(settings).upsert_webhook(found_url)
                print(
                    f"[Nylas Auto-Sync] Webhook active at {found_url}/webhook/nylas "
                    f"(status={data.get('status')})"
                )
            except Exception as exc:
                print(f"[Nylas Auto-Sync] Warning: {exc}")

        def _stream_tunnel() -> None:
            assert tunnel_proc is not None and tunnel_proc.stdout is not None
            for line in tunnel_proc.stdout:
                if "error" in line.lower():
                    sys.stdout.write(f"[Tunnel] {line}")

        threading.Thread(target=_stream_tunnel, daemon=True).start()

        print("\n" + "=" * 72)
        print("SYSTEM OPERATIONAL")
        print(f"  Health Check       : http://127.0.0.1:{port}/health")
        print(f"  Nylas Webhook      : {found_url}/webhook/nylas")
        print(f"  ApprovalMax Webhook: {found_url}/webhook/approvalmax")
        print("Press Ctrl+C to shut down cleanly.")
        print("=" * 72 + "\n")

    try:
        while server_proc.poll() is None:
            time.sleep(1)
    except KeyboardInterrupt:
        print("\nShutting down processes cleanly...")
    finally:
        if tunnel_proc is not None and tunnel_proc.poll() is None:
            tunnel_proc.terminate()
        if server_proc.poll() is None:
            server_proc.terminate()


def main() -> None:
    parser = argparse.ArgumentParser(description="Run FastAPI server + Cloudflare tunnel locally.")
    parser.add_argument("--host", default="0.0.0.0", help="Bind host (default: 0.0.0.0)")
    parser.add_argument("--port", type=int, default=8000, help="Bind port (default: 8000)")
    parser.add_argument("--no-tunnel", action="store_true", help="Skip launching cloudflared tunnel")
    parser.add_argument("--no-nylas-sync", action="store_true", help="Skip updating Nylas webhook URL")
    parser.add_argument("--no-reload", action="store_true", help="Disable uvicorn auto-reload")
    args = parser.parse_args()

    run_local(
        host=args.host,
        port=args.port,
        enable_tunnel=not args.no_tunnel,
        sync_nylas=not args.no_nylas_sync,
        reload_server=not args.no_reload,
    )


if __name__ == "__main__":
    main()
