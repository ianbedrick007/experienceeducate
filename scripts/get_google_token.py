"""Interactive OAuth2 token generator for Google Drive and Google Sheets APIs."""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from app.core.config import get_settings  # noqa: E402
from app.integrations.google_drive import GOOGLE_API_SCOPES  # noqa: E402


def generate_google_token(client_secret_path: str, token_output_path: str) -> None:
    """Launch local browser OAuth consent flow and write refreshable user credentials."""
    from google_auth_oauthlib.flow import InstalledAppFlow

    if not os.path.exists(client_secret_path):
        print(f"Error: OAuth client secrets file not found at '{client_secret_path}'.")
        print(
            "Download it from Google Cloud Console -> APIs & Services -> Credentials -> OAuth 2.0 Client IDs."
        )
        sys.exit(1)

    print("Starting Google OAuth2 local browser consent flow...")
    flow = InstalledAppFlow.from_client_secrets_file(client_secret_path, GOOGLE_API_SCOPES)
    creds = flow.run_local_server(port=0)

    os.makedirs(os.path.dirname(os.path.abspath(token_output_path)), exist_ok=True)
    with open(token_output_path, "w", encoding="utf-8") as token_file:
        token_file.write(creds.to_json())

    print(f"Successfully authenticated! Saved refreshable credentials to '{token_output_path}'.")


def main() -> None:
    settings = get_settings()
    parser = argparse.ArgumentParser(
        description="Generate token.json for Google Drive and Google Sheets OAuth2 access."
    )
    parser.add_argument(
        "--client-secret",
        default=settings.GOOGLE_CLIENT_SECRET_FILE,
        help="Path to Google Cloud OAuth client_secret.json",
    )
    parser.add_argument(
        "--token-out",
        default=settings.GOOGLE_TOKEN_FILE,
        help="Output path for generated token.json",
    )
    args = parser.parse_args()
    generate_google_token(args.client_secret, args.token_out)


if __name__ == "__main__":
    main()
