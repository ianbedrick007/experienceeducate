"""Pure Google Sheets client (Sheetson v2 REST CRUD + Google Sheets v4 native sorting)."""

from __future__ import annotations

import json
import time
import urllib.parse
from typing import Any

import requests
from googleapiclient.discovery import build

from app.core.config import Settings, get_settings
from app.core.logging import get_logger
from app.integrations.google_drive import get_google_credentials

logger = get_logger("integrations.google_sheets")


class GoogleSheetsClient:
    """Pure API client for Educate!'s Sheet1 (Bills) and Payment Tracker tabs."""

    USER_AGENT = "ExperienceEducate/2.0"

    def __init__(self, settings: Settings | None = None) -> None:
        self.settings = settings or get_settings()

    @property
    def base_url(self) -> str:
        return (self.settings.SHEETSON_BASE_URL or "https://api.sheetson.com/v2/sheets").rstrip("/")

    @property
    def bills_sheet_name(self) -> str:
        return self.settings.SHEETSON_SHEET_NAME or "Sheet1"

    @property
    def payment_tracker_sheet_name(self) -> str:
        return self.settings.SHEETSON_PAYMENT_TRACKER_SHEET_NAME or "Payment Tracker"

    def _headers(self) -> dict[str, str]:
        return {
            "Authorization": f"Bearer {self.settings.SHEETSON_API_KEY}",
            "X-Spreadsheet-Id": self.settings.SHEETSON_SPREADSHEET_ID,
            "Content-Type": "application/json",
            "User-Agent": self.USER_AGENT,
        }

    # ------------------------------------------------------------------
    # Sheet1 (Bills Ledger) Operations
    # ------------------------------------------------------------------

    def append_bill_row(
        self,
        row_data: dict[str, Any],
        max_retries: int = 3,
        sort_after: bool = True,
    ) -> int | None:
        """Append a bill record to Sheet1 via Sheetson v2. Returns rowIndex on success."""
        url = f"{self.base_url}/{urllib.parse.quote(self.bills_sheet_name)}"
        for attempt in range(1, max_retries + 1):
            try:
                resp = requests.post(url, headers=self._headers(), json=row_data, timeout=35)
                data = resp.json() if resp.status_code in (200, 201) else {}
                if resp.status_code in (200, 201) and data.get("type") != "SheetsonError":
                    row_idx = data.get("rowIndex")
                    logger.info(f"Appended bill row to '{self.bills_sheet_name}' (rowIndex={row_idx}).")
                    if sort_after:
                        self.sort_bills_sheet_by_date()
                    return int(row_idx) if row_idx is not None else 1
                detail = data.get("name") or data.get("message") or resp.text
                logger.warning(
                    f"Sheetson append warning ({attempt}/{max_retries}) [{resp.status_code}]: {detail}"
                )
            except Exception as exc:
                logger.warning(f"Sheetson append error ({attempt}/{max_retries}): {exc}")

            if attempt < max_retries:
                time.sleep(2 * attempt)

        logger.error(f"Failed appending bill row to '{self.bills_sheet_name}' after {max_retries} attempts.")
        return None

    def update_bill_row_by_request_id(
        self,
        request_id: str,
        updates: dict[str, Any],
        max_retries: int = 3,
    ) -> bool:
        """Find a Sheet1 row by requestId and PATCH it with updates."""
        sheet_url = f"{self.base_url}/{urllib.parse.quote(self.bills_sheet_name)}"
        headers = self._headers()

        for attempt in range(1, max_retries + 1):
            try:
                params = {"where": json.dumps({"requestId": request_id}), "limit": 1}
                resp = requests.get(sheet_url, headers=headers, params=params, timeout=35)
                results: list[dict[str, Any]] = []
                if resp.status_code == 200:
                    data = resp.json()
                    if data.get("type") != "SheetsonError":
                        results = data.get("results", [])

                if not results:
                    fallback = requests.get(
                        sheet_url, headers=headers, params={"limit": 100}, timeout=35
                    )
                    if fallback.status_code == 200:
                        fb_data = fallback.json()
                        if fb_data.get("type") != "SheetsonError":
                            results = [
                                r
                                for r in fb_data.get("results", [])
                                if str(r.get("requestId")) == str(request_id)
                            ]

                if results and results[0].get("rowIndex"):
                    row_index = results[0]["rowIndex"]
                    patch_url = f"{sheet_url}/{row_index}"
                    patch_resp = requests.patch(
                        patch_url, headers=headers, json=updates, timeout=35
                    )
                    patch_data = (
                        patch_resp.json()
                        if patch_resp.status_code == 200 and patch_resp.text
                        else {}
                    )
                    if patch_resp.status_code in (200, 204) and patch_data.get("type") != "SheetsonError":
                        logger.info(
                            f"Updated '{self.bills_sheet_name}' row {row_index} for requestId={request_id}."
                        )
                        return True
                    detail = patch_data.get("name") or patch_data.get("message") or patch_resp.text
                    logger.warning(
                        f"Sheetson PATCH failed ({attempt}/{max_retries}) [{patch_resp.status_code}]: {detail}"
                    )
                else:
                    logger.warning(
                        f"No '{self.bills_sheet_name}' row found for requestId={request_id} ({attempt}/{max_retries})"
                    )
            except Exception as exc:
                logger.warning(f"Error updating '{self.bills_sheet_name}' ({attempt}/{max_retries}): {exc}")

            if attempt < max_retries:
                time.sleep(2 * attempt)

        logger.error(f"Failed updating '{self.bills_sheet_name}' for requestId={request_id}.")
        return False

    def find_bill_by_ura_or_doc(
        self,
        identifier: str,
        max_retries: int = 3,
    ) -> dict[str, Any] | None:
        """Paginate Sheet1 to find a bill matching uraNumber, fiscalDocumentNumber, or documentName."""
        clean_id = (identifier or "").strip().lower()
        if not clean_id:
            return None

        sheet_url = f"{self.base_url}/{urllib.parse.quote(self.bills_sheet_name)}"
        headers = self._headers()

        for attempt in range(1, max_retries + 1):
            try:
                skip = 0
                limit = 100
                while True:
                    resp = requests.get(
                        sheet_url,
                        headers=headers,
                        params={"limit": limit, "skip": skip},
                        timeout=35,
                    )
                    if resp.status_code != 200:
                        break
                    data = resp.json()
                    results = data.get("results", [])
                    if not results or not isinstance(results, list):
                        break

                    for row in results:
                        row_ura = str(
                            row.get("uraNumber") or row.get("fiscalDocumentNumber") or ""
                        ).strip().lower()
                        row_doc = str(row.get("documentName") or "").strip().lower()

                        if row_ura and (
                            clean_id == row_ura or clean_id in row_ura or row_ura in clean_id
                        ):
                            return row
                        if row_doc and (
                            clean_id == row_doc or clean_id in row_doc or row_doc in clean_id
                        ):
                            return row

                    if not data.get("hasNextPage"):
                        break
                    skip += limit
                break
            except Exception as exc:
                logger.warning(f"Error searching '{self.bills_sheet_name}' by URA ({attempt}/{max_retries}): {exc}")
                if attempt < max_retries:
                    time.sleep(2 * attempt)

        return None

    def sort_bills_sheet_by_date(self, date_column: str = "createdAt") -> bool:
        """Sort Sheet1 descending by date_column via native Google Sheets API v4."""
        spreadsheet_id = (
            self.settings.GOOGLE_SPREADSHEET_ID or self.settings.SHEETSON_SPREADSHEET_ID
        )
        if not spreadsheet_id:
            return False

        try:
            creds = get_google_credentials(self.settings)
            service = build("sheets", "v4", credentials=creds)

            meta = service.spreadsheets().get(spreadsheetId=spreadsheet_id).execute()
            sheet_gid: int | None = None
            for sheet in meta.get("sheets", []):
                if sheet.get("properties", {}).get("title") == self.bills_sheet_name:
                    sheet_gid = sheet["properties"]["sheetId"]
                    break
            if sheet_gid is None:
                logger.warning(f"Sheet '{self.bills_sheet_name}' not found for sorting.")
                return False

            header_resp = (
                service.spreadsheets()
                .values()
                .get(spreadsheetId=spreadsheet_id, range=f"'{self.bills_sheet_name}'!1:1")
                .execute()
            )
            headers = header_resp.get("values", [[]])[0]
            if date_column not in headers:
                return False

            col_idx = headers.index(date_column)
            service.spreadsheets().batchUpdate(
                spreadsheetId=spreadsheet_id,
                body={
                    "requests": [
                        {
                            "sortRange": {
                                "range": {"sheetId": sheet_gid, "startRowIndex": 1},
                                "sortSpecs": [
                                    {"dimensionIndex": col_idx, "sortOrder": "DESCENDING"}
                                ],
                            }
                        }
                    ]
                },
            ).execute()
            logger.info(f"Sorted '{self.bills_sheet_name}' by '{date_column}' descending.")
            return True
        except Exception as exc:
            logger.debug(f"Could not sort Google Sheet '{self.bills_sheet_name}': {exc}")
            return False

    # ------------------------------------------------------------------
    # Payment Tracker Operations
    # ------------------------------------------------------------------

    def append_payment_tracker_row(
        self,
        row_data: dict[str, Any],
        max_retries: int = 3,
    ) -> int | None:
        """Append a record to the Payment Tracker tab via Sheetson v2."""
        url = f"{self.base_url}/{urllib.parse.quote(self.payment_tracker_sheet_name)}"
        for attempt in range(1, max_retries + 1):
            try:
                resp = requests.post(url, headers=self._headers(), json=row_data, timeout=35)
                data = resp.json() if resp.status_code in (200, 201) else {}
                if resp.status_code in (200, 201) and data.get("type") != "SheetsonError":
                    row_idx = data.get("rowIndex")
                    logger.info(f"Appended Payment Tracker row (rowIndex={row_idx}).")
                    return int(row_idx) if row_idx is not None else 1
                detail = data.get("name") or data.get("message") or resp.text
                logger.warning(
                    f"Payment Tracker append warning ({attempt}/{max_retries}) [{resp.status_code}]: {detail}"
                )
            except Exception as exc:
                logger.warning(f"Payment Tracker append error ({attempt}/{max_retries}): {exc}")

            if attempt < max_retries:
                time.sleep(2 * attempt)

        logger.error("Failed appending row to Payment Tracker.")
        return None

    def find_payment_tracker_by_invoice(
        self,
        invoice_number: str,
        max_retries: int = 3,
    ) -> dict[str, Any] | None:
        """Paginate Payment Tracker to locate an existing row matching invoiceNumber."""
        clean_inv = (invoice_number or "").strip().lower()
        if not clean_inv:
            return None

        url = f"{self.base_url}/{urllib.parse.quote(self.payment_tracker_sheet_name)}"
        headers = self._headers()

        for attempt in range(1, max_retries + 1):
            try:
                skip = 0
                limit = 100
                while True:
                    resp = requests.get(
                        url,
                        headers=headers,
                        params={"limit": limit, "skip": skip},
                        timeout=35,
                    )
                    if resp.status_code != 200:
                        break
                    data = resp.json()
                    results = data.get("results", [])
                    if not results or not isinstance(results, list):
                        break

                    for row in results:
                        row_inv = str(row.get("invoiceNumber") or "").strip().lower()
                        if row_inv and (
                            clean_inv == row_inv or clean_inv in row_inv or row_inv in clean_inv
                        ):
                            return row

                    if not data.get("hasNextPage"):
                        break
                    skip += limit
                break
            except Exception as exc:
                logger.warning(f"Error searching Payment Tracker ({attempt}/{max_retries}): {exc}")
                if attempt < max_retries:
                    time.sleep(2 * attempt)

        return None

    def update_payment_tracker_row(
        self,
        row_index: int,
        updates: dict[str, Any],
        max_retries: int = 3,
        fallback_append: bool = True,
    ) -> bool:
        """Update an existing Payment Tracker row by rowIndex, falling back to append if missing."""
        url = f"{self.base_url}/{urllib.parse.quote(self.payment_tracker_sheet_name)}/{row_index}"
        headers = self._headers()

        for attempt in range(1, max_retries + 1):
            try:
                resp = requests.patch(url, headers=headers, json=updates, timeout=35)
                data = resp.json() if resp.status_code == 200 and resp.text else {}
                if resp.status_code in (200, 204) and data.get("type") != "SheetsonError":
                    logger.info(f"Updated Payment Tracker row {row_index}.")
                    return True
                detail = str(data.get("name") or data.get("message") or resp.text)
                logger.warning(f"Payment Tracker update warning ({attempt}/{max_retries}): {detail}")
                if fallback_append and ("NotFound" in detail or "RowNotFound" in detail):
                    return self.append_payment_tracker_row(updates) is not None
            except Exception as exc:
                logger.warning(f"Payment Tracker update error ({attempt}/{max_retries}): {exc}")

            if attempt < max_retries:
                time.sleep(2 * attempt)

        if fallback_append:
            return self.append_payment_tracker_row(updates) is not None
        return False
