"""Pure Google Drive API v3 client and shared Google OAuth/Service-Account authentication."""

from __future__ import annotations

import io
import json
import os
from typing import Any

from google.oauth2 import service_account
from google.oauth2.credentials import Credentials
from googleapiclient.discovery import build
from googleapiclient.http import MediaFileUpload, MediaIoBaseDownload

from app.core.config import Settings, get_settings
from app.core.logging import get_logger

logger = get_logger("integrations.google_drive")

GOOGLE_API_SCOPES = [
    "https://www.googleapis.com/auth/drive",
    "https://www.googleapis.com/auth/spreadsheets",
]


def get_google_credentials(settings: Settings | None = None):
    """
    Resolve Google API credentials via OAuth user token.json or Service Account JSON.
    """
    active = settings or get_settings()
    token_candidates = [active.GOOGLE_TOKEN_FILE, "token.json"]
    for token_path in token_candidates:
        if token_path and os.path.exists(token_path):
            return Credentials.from_authorized_user_file(token_path, GOOGLE_API_SCOPES)

    creds_env = (active.GOOGLE_APPLICATION_CREDENTIALS or "credentials.json").strip()
    if creds_env.startswith("{"):
        try:
            creds_info = json.loads(creds_env, strict=False)
        except json.JSONDecodeError as exc:
            raise ValueError(
                f"GOOGLE_APPLICATION_CREDENTIALS looks like inline JSON but failed to parse: {exc}"
            ) from exc
        return service_account.Credentials.from_service_account_info(
            creds_info, scopes=GOOGLE_API_SCOPES
        )

    candidate_path = (
        creds_env
        if os.path.isabs(creds_env) or os.path.exists(creds_env)
        else str(active.project_root / creds_env)
    )
    return service_account.Credentials.from_service_account_file(
        candidate_path, scopes=GOOGLE_API_SCOPES
    )


class GoogleDriveClient:
    """Pure Google Drive API v3 client for bill compliance folders and PDF bundles."""

    def __init__(self, settings: Settings | None = None) -> None:
        self.settings = settings or get_settings()

    def _service(self):
        creds = get_google_credentials(self.settings)
        return build("drive", "v3", credentials=creds)

    def find_folder(
        self,
        folder_name: str,
        parent_folder_id: str | None = None,
    ) -> tuple[str | None, str | None]:
        """Search for an existing folder by name without creating one."""
        parent_id = parent_folder_id or self.settings.GOOGLE_DRIVE_FOLDER_ID or None
        safe_name = folder_name.replace("\\", "\\\\").replace("'", "\\'")
        query_parts = [
            "mimeType = 'application/vnd.google-apps.folder'",
            f"name = '{safe_name}'",
            "trashed = false",
        ]
        if parent_id:
            query_parts.append(f"'{parent_id}' in parents")

        try:
            service = self._service()
            results = (
                service.files()
                .list(
                    q=" and ".join(query_parts),
                    spaces="drive",
                    fields="files(id, name, webViewLink)",
                    pageSize=1,
                    supportsAllDrives=True,
                    includeItemsFromAllDrives=True,
                )
                .execute()
            )
            items = results.get("files", [])
            if items:
                folder_id = items[0]["id"]
                web_link = items[0].get(
                    "webViewLink", f"https://drive.google.com/drive/folders/{folder_id}"
                )
                return folder_id, web_link
        except Exception as exc:
            logger.error(f"Error searching Drive folder '{folder_name}': {exc}")
        return None, None

    def create_or_get_folder(
        self,
        folder_name: str,
        parent_folder_id: str | None = None,
    ) -> tuple[str | None, str | None]:
        """Return (folder_id, webViewLink) for folder_name, creating it if missing."""
        parent_id = parent_folder_id or self.settings.GOOGLE_DRIVE_FOLDER_ID or None
        existing_id, existing_link = self.find_folder(folder_name, parent_folder_id=parent_id)
        if existing_id:
            logger.info(f"Found existing Google Drive folder '{folder_name}' ({existing_id})")
            return existing_id, existing_link

        try:
            service = self._service()
            metadata: dict[str, Any] = {
                "name": folder_name,
                "mimeType": "application/vnd.google-apps.folder",
            }
            if parent_id:
                metadata["parents"] = [parent_id]

            folder = (
                service.files()
                .create(
                    body=metadata,
                    fields="id, webViewLink",
                    supportsAllDrives=True,
                )
                .execute()
            )
            folder_id = folder.get("id")
            web_link = folder.get(
                "webViewLink", f"https://drive.google.com/drive/folders/{folder_id}"
            )
            logger.info(f"Created Google Drive folder '{folder_name}' ({folder_id})")
            return folder_id, web_link
        except Exception as exc:
            logger.error(f"Failed creating Google Drive folder '{folder_name}': {exc}")
            return None, None

    def upload_file(
        self,
        file_path: str,
        folder_id: str | None,
        file_name: str,
    ) -> tuple[str | None, str | None]:
        """Upload a local file into folder_id and return (file_id, webViewLink)."""
        service = self._service()
        metadata: dict[str, Any] = {"name": file_name}
        if folder_id:
            metadata["parents"] = [folder_id]

        media = MediaFileUpload(file_path, resumable=True)
        uploaded = (
            service.files()
            .create(
                body=metadata,
                media_body=media,
                fields="id, webViewLink",
                supportsAllDrives=True,
            )
            .execute()
        )
        file_id = uploaded.get("id")
        file_link = uploaded.get("webViewLink")
        logger.info(f"Uploaded '{file_name}' to Google Drive (file_id={file_id})")
        return file_id, file_link

    def find_file_in_folder(
        self,
        folder_id: str,
        file_name: str | None = None,
    ) -> dict[str, Any] | None:
        """Locate a file inside folder_id by name, preferring PDF documents."""
        service = self._service()
        query_parts = [f"'{folder_id}' in parents", "trashed = false"]
        if file_name:
            safe_name = file_name.replace("\\", "\\\\").replace("'", "\\'")
            query_parts.append(f"name = '{safe_name}'")

        results = (
            service.files()
            .list(
                q=" and ".join(query_parts),
                spaces="drive",
                fields="files(id, name, webViewLink, mimeType)",
                pageSize=10,
                supportsAllDrives=True,
                includeItemsFromAllDrives=True,
            )
            .execute()
        )
        items = results.get("files", [])
        if not items:
            return None
        pdf_items = [
            item
            for item in items
            if item.get("mimeType") == "application/pdf"
            or str(item.get("name", "")).lower().endswith(".pdf")
        ]
        return pdf_items[0] if pdf_items else items[0]

    def download_file(self, file_id: str, destination_path: str) -> str:
        """Download a Google Drive file by ID to destination_path."""
        service = self._service()
        request = service.files().get_media(fileId=file_id, supportsAllDrives=True)
        os.makedirs(os.path.dirname(os.path.abspath(destination_path)), exist_ok=True)

        with io.FileIO(destination_path, "wb") as handle:
            downloader = MediaIoBaseDownload(handle, request)
            done = False
            while not done:
                _, done = downloader.next_chunk()

        logger.info(f"Downloaded Drive file {file_id} -> {destination_path}")
        return destination_path

    def update_file(
        self,
        file_id: str,
        new_file_path: str,
    ) -> tuple[str | None, str | None]:
        """Update an existing Google Drive file in-place, preserving its ID and share link."""
        service = self._service()
        media = MediaFileUpload(new_file_path, resumable=True)
        updated = (
            service.files()
            .update(
                fileId=file_id,
                media_body=media,
                fields="id, webViewLink",
                supportsAllDrives=True,
            )
            .execute()
        )
        logger.info(f"Updated Google Drive file in-place (file_id={file_id})")
        return updated.get("id"), updated.get("webViewLink")
