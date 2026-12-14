# """Simple, header-aware Google Sheets API v4 client for Bill Reviews and Payment Tracker."""
#
# from __future__ import annotations
#
# import time
# from typing import Any, Callable, TypeVar
#
# from googleapiclient.discovery import build
#
# from app.core.config import Settings, get_settings
# from app.core.logging import get_logger
# from app.integrations.google_drive import get_google_credentials
#
# logger = get_logger("integrations.google_sheets")
#
# T = TypeVar("T")
#
#
# def _column_letter(col_index: int) -> str:
#     """Convert a 0-based column index to a Sheets column letter (0 -> 'A', 26 -> 'AA')."""
#     letters = ""
#     number = col_index + 1
#     while number > 0:
#         number, remainder = divmod(number - 1, 26)
#         letters = chr(65 + remainder) + letters
#     return letters
#
#
# def _clean_cell_value(value: Any) -> Any:
#     """Convert None to empty string while keeping numbers, booleans, and strings intact."""
#     if value is None:
#         return ""
#     if isinstance(value, (str, int, float, bool)):
#         return value
#     return str(value)
#
#
# class GoogleSheetsClient:
#     """Native Google Sheets API v4 client for the Bill Reviews and Payment Tracker tabs."""
#
#     def __init__(self, settings: Settings | None = None) -> None:
#         self.settings = settings or get_settings()
#
#     @property
#     def spreadsheet_id(self) -> str:
#         return (
#             self.settings.GOOGLE_SPREADSHEET_ID
#             or self.settings.SHEETSON_SPREADSHEET_ID
#             or ""
#         ).strip()
#
#     @property
#     def bills_sheet_name(self) -> str:
#         return (
#             self.settings.GOOGLE_BILLS_SHEET_NAME
#             or self.settings.SHEETSON_SHEET_NAME
#             or "Bill Reviews"
#         )
#
#     @property
#     def payment_tracker_sheet_name(self) -> str:
#         return (
#             self.settings.GOOGLE_PAYMENT_TRACKER_SHEET_NAME
#             or self.settings.SHEETSON_PAYMENT_TRACKER_SHEET_NAME
#             or "Payment Tracker"
#         )
#
#     def _service(self):
#         """Build an authenticated Google Sheets v4 service instance."""
#         creds = get_google_credentials(self.settings)
#         return build("sheets", "v4", credentials=creds)
#
#     def _run_with_retries(
#         self,
#         action: str,
#         operation: Callable[[], T],
#         max_retries: int = 3,
#     ) -> T | None:
#         """Run a Sheets API operation with simple linear backoff on transient errors."""
#         if not self.spreadsheet_id:
#             logger.error(f"Cannot {action}: GOOGLE_SPREADSHEET_ID is not configured.")
#             return None
#
#         for attempt in range(1, max_retries + 1):
#             try:
#                 return operation()
#             except Exception as exc:
#                 logger.warning(f"Google Sheets {action} failed ({attempt}/{max_retries}): {exc}")
#                 if attempt < max_retries:
#                     time.sleep(2 * attempt)
#
#         logger.error(f"Google Sheets {action} failed after {max_retries} attempts.")
#         return None
#
#     # ------------------------------------------------------------------
#     # Core Reusable Sheet Helpers (Read, Insert at Row 2, Partial Update)
#     # ------------------------------------------------------------------
#
#     def _get_sheet_info(self, service, sheet_name: str) -> tuple[int, int]:
#         """Return (sheetId, rowCount) for a tab by its title."""
#         meta = service.spreadsheets().get(spreadsheetId=self.spreadsheet_id).execute()
#         for sheet in meta.get("sheets", []):
#             props = sheet.get("properties", {})
#             if props.get("title") == sheet_name:
#                 sheet_id = int(props["sheetId"])
#                 row_count = int(props.get("gridProperties", {}).get("rowCount", 1000))
#                 return sheet_id, row_count
#         raise ValueError(f"Tab '{sheet_name}' not found in spreadsheet.")
#
#     def _get_headers(self, service, sheet_name: str) -> list[str]:
#         """Read Row 1 column headers for a tab."""
#         resp = (
#             service.spreadsheets()
#             .values()
#             .get(spreadsheetId=self.spreadsheet_id, range=f"'{sheet_name}'!1:1")
#             .execute()
#         )
#         rows = resp.get("values", [])
#         return [str(h).strip() for h in rows[0]] if rows else []
#
#     def _read_all_rows(self, service, sheet_name: str) -> list[dict[str, Any]]:
#         """
#         Read all rows in a tab in a single API call.
#         Returns a list of dicts keyed by Row 1 headers, each with a 1-based 'rowIndex'.
#         """
#         resp = (
#             service.spreadsheets()
#             .values()
#             .get(spreadsheetId=self.spreadsheet_id, range=f"'{sheet_name}'")
#             .execute()
#         )
#         values = resp.get("values", [])
#         if len(values) < 2:
#             return []
#
#         headers = [str(h).strip() for h in values[0]]
#         records: list[dict[str, Any]] = []
#         for row_number, raw_row in enumerate(values[1:], start=2):
#             if not any(str(cell).strip() for cell in raw_row):
#                 continue
#             record: dict[str, Any] = {"rowIndex": row_number}
#             for col_idx, header in enumerate(headers):
#                 if not header:
#                     continue
#                 record[header] = raw_row[col_idx] if col_idx < len(raw_row) else ""
#             records.append(record)
#         return records
#
#     def _insert_row_at_top(self, service, sheet_name: str, row_data: dict[str, Any]) -> int:
#         """
#         Insert a blank Row 2 (right below Row 1 headers), pushing existing data rows
#         down by 1, and write row_data into Row 2.
#         """
#         headers = self._get_headers(service, sheet_name)
#         if not headers:
#             headers = list(row_data.keys())
#             service.spreadsheets().values().update(
#                 spreadsheetId=self.spreadsheet_id,
#                 range=f"'{sheet_name}'!A1",
#                 valueInputOption="RAW",
#                 body={"values": [headers]},
#             ).execute()
#
#         sheet_id, row_count = self._get_sheet_info(service, sheet_name)
#
#         # 1. Insert 1 blank row at 0-based index 1 (Row 2), shifting old Row 2 -> Row 3
#         service.spreadsheets().batchUpdate(
#             spreadsheetId=self.spreadsheet_id,
#             body={
#                 "requests": [
#                     {
#                         "insertDimension": {
#                             "range": {
#                                 "sheetId": sheet_id,
#                                 "dimension": "ROWS",
#                                 "startIndex": 1,
#                                 "endIndex": 2,
#                             },
#                             # Inherit cell formatting from Row 2 (data) instead of Row 1 (headers)
#                             "inheritFromBefore": row_count <= 1,
#                         }
#                     }
#                 ]
#             },
#         ).execute()
#
#         # 2. Align dict values to Row 1 headers (None skips untouched columns) and fill Row 2
#         aligned_row = [
#             _clean_cell_value(row_data[h]) if h in row_data else None
#             for h in headers
#         ]
#         service.spreadsheets().values().update(
#             spreadsheetId=self.spreadsheet_id,
#             range=f"'{sheet_name}'!A2",
#             valueInputOption="RAW",
#             body={"values": [aligned_row]},
#         ).execute()
#
#         return 2
#
#     def _patch_row_cells(
#         self,
#         service,
#         sheet_name: str,
#         row_index: int,
#         updates: dict[str, Any],
#     ) -> bool:
#         """Update only the specified columns in row_index without overwriting other cells."""
#         headers = self._get_headers(service, sheet_name)
#         if not headers:
#             return False
#
#         cell_updates = []
#         for col_idx, header in enumerate(headers):
#             if header and header in updates:
#                 col_letter = _column_letter(col_idx)
#                 cell_updates.append(
#                     {
#                         "range": f"'{sheet_name}'!{col_letter}{row_index}",
#                         "values": [[_clean_cell_value(updates[header])]],
#                     }
#                 )
#
#         if not cell_updates:
#             logger.warning(f"No matching columns in '{sheet_name}' for keys {list(updates.keys())}.")
#             return False
#
#         service.spreadsheets().values().batchUpdate(
#             spreadsheetId=self.spreadsheet_id,
#             body={"valueInputOption": "RAW", "data": cell_updates},
#         ).execute()
#         return True
#
#     # ------------------------------------------------------------------
#     # Bill Reviews (ApprovalMax Bills Ledger) Operations
#     # ------------------------------------------------------------------
#
#     def append_bill_row(
#         self,
#         row_data: dict[str, Any],
#         max_retries: int = 3,
#         sort_after: bool = False,
#     ) -> int | None:
#         """Insert a new bill record at Row 2 of Bill Reviews. Returns rowIndex (2)."""
#         def _op() -> int:
#             service = self._service()
#             row_idx = self._insert_row_at_top(service, self.bills_sheet_name, row_data)
#             logger.info(f"Inserted bill row at top of '{self.bills_sheet_name}' (rowIndex={row_idx}).")
#             return row_idx
#
#         row_idx = self._run_with_retries(
#             f"insert row into '{self.bills_sheet_name}'",
#             _op,
#             max_retries=max_retries,
#         )
#         if row_idx is not None and sort_after:
#             self.sort_bills_sheet_by_date()
#         return row_idx
#
#     def update_bill_row_by_request_id(
#         self,
#         request_id: str,
#         updates: dict[str, Any],
#         max_retries: int = 3,
#     ) -> bool:
#         """Find a Bill Reviews row by requestId and update only the specified columns."""
#         target_id = str(request_id or "").strip()
#         if not target_id:
#             return False
#
#         def _op() -> bool:
#             service = self._service()
#             rows = self._read_all_rows(service, self.bills_sheet_name)
#             match = next(
#                 (r for r in rows if str(r.get("requestId") or "").strip() == target_id),
#                 None,
#             )
#             if not match:
#                 logger.warning(f"No '{self.bills_sheet_name}' row found for requestId={target_id}.")
#                 return False
#
#             row_index = int(match["rowIndex"])
#             updated = self._patch_row_cells(service, self.bills_sheet_name, row_index, updates)
#             if updated:
#                 logger.info(
#                     f"Updated '{self.bills_sheet_name}' row {row_index} for requestId={target_id}."
#                 )
#             return updated
#
#         result = self._run_with_retries(
#             f"update '{self.bills_sheet_name}' for requestId={target_id}",
#             _op,
#             max_retries=max_retries,
#         )
#         return bool(result)
#
#     def find_bill_by_ura_or_doc(
#         self,
#         identifier: str,
#         max_retries: int = 3,
#     ) -> dict[str, Any] | None:
#         """Search Bill Reviews for a row matching uraNumber, fiscalDocumentNumber, or documentName."""
#         clean_id = (identifier or "").strip().lower()
#         if not clean_id:
#             return None
#
#         def _op() -> dict[str, Any] | None:
#             service = self._service()
#             for row in self._read_all_rows(service, self.bills_sheet_name):
#                 row_ura = str(
#                     row.get("uraNumber") or row.get("fiscalDocumentNumber") or ""
#                 ).strip().lower()
#                 row_doc = str(row.get("documentName") or "").strip().lower()
#
#                 if row_ura and (clean_id == row_ura or clean_id in row_ura or row_ura in clean_id):
#                     return row
#                 if row_doc and (clean_id == row_doc or clean_id in row_doc or row_doc in clean_id):
#                     return row
#             return None
#
#         return self._run_with_retries(
#             f"search '{self.bills_sheet_name}' by URA/doc '{identifier}'",
#             _op,
#             max_retries=max_retries,
#         )
#
#     def sort_bills_sheet_by_date(self, date_column: str = "createdAt") -> bool:
#         """Sort Bill Reviews newest-first by date_column via Google Sheets API v4."""
#         if not self.spreadsheet_id:
#             return False
#
#         try:
#             service = self._service()
#             sheet_gid, _ = self._get_sheet_info(service, self.bills_sheet_name)
#             headers = self._get_headers(service, self.bills_sheet_name)
#             if date_column not in headers:
#                 return False
#
#             col_idx = headers.index(date_column)
#             service.spreadsheets().batchUpdate(
#                 spreadsheetId=self.spreadsheet_id,
#                 body={
#                     "requests": [
#                         {
#                             "sortRange": {
#                                 "range": {"sheetId": sheet_gid, "startRowIndex": 1},
#                                 "sortSpecs": [
#                                     {"dimensionIndex": col_idx, "sortOrder": "DESCENDING"}
#                                 ],
#                             }
#                         }
#                     ]
#                 },
#             ).execute()
#             logger.info(f"Sorted '{self.bills_sheet_name}' by '{date_column}' descending.")
#             return True
#         except Exception as exc:
#             logger.debug(f"Could not sort Google Sheet '{self.bills_sheet_name}': {exc}")
#             return False
#
#     # ------------------------------------------------------------------
#     # Payment Tracker Operations
#     # ------------------------------------------------------------------
#
#     def append_payment_tracker_row(
#         self,
#         row_data: dict[str, Any],
#         max_retries: int = 3,
#     ) -> int | None:
#         """Insert a new record at Row 2 of the Payment Tracker tab. Returns rowIndex (2)."""
#         def _op() -> int:
#             service = self._service()
#             row_idx = self._insert_row_at_top(service, self.payment_tracker_sheet_name, row_data)
#             logger.info(f"Inserted Payment Tracker row at top (rowIndex={row_idx}).")
#             return row_idx
#
#         return self._run_with_retries(
#             f"insert row into '{self.payment_tracker_sheet_name}'",
#             _op,
#             max_retries=max_retries,
#         )
#
#     def find_payment_tracker_by_invoice(
#         self,
#         invoice_number: str,
#         max_retries: int = 3,
#     ) -> dict[str, Any] | None:
#         """Search Payment Tracker for an existing row matching invoiceNumber."""
#         clean_inv = (invoice_number or "").strip().lower()
#         if not clean_inv:
#             return None
#
#         def _op() -> dict[str, Any] | None:
#             service = self._service()
#             for row in self._read_all_rows(service, self.payment_tracker_sheet_name):
#                 row_inv = str(row.get("invoiceNumber") or "").strip().lower()
#                 if row_inv and (clean_inv == row_inv or clean_inv in row_inv or row_inv in clean_inv):
#                     return row
#             return None
#
#         return self._run_with_retries(
#             f"search '{self.payment_tracker_sheet_name}' for '{invoice_number}'",
#             _op,
#             max_retries=max_retries,
#         )
#
#     def update_payment_tracker_row(
#         self,
#         row_index: int,
#         updates: dict[str, Any],
#         max_retries: int = 3,
#         fallback_append: bool = True,
#     ) -> bool:
#         """Update specific cells of an existing Payment Tracker row, falling back to Row 2 insert if missing."""
#         def _op() -> bool:
#             service = self._service()
#             row_resp = (
#                 service.spreadsheets()
#                 .values()
#                 .get(
#                     spreadsheetId=self.spreadsheet_id,
#                     range=f"'{self.payment_tracker_sheet_name}'!{row_index}:{row_index}",
#                 )
#                 .execute()
#             )
#             existing_cells = row_resp.get("values", [])
#             if not existing_cells or not any(str(c).strip() for c in existing_cells[0]):
#                 raise LookupError(f"Row {row_index} does not exist in '{self.payment_tracker_sheet_name}'.")
#
#             updated = self._patch_row_cells(
#                 service,
#                 self.payment_tracker_sheet_name,
#                 row_index,
#                 updates,
#             )
#             if updated:
#                 logger.info(f"Updated Payment Tracker row {row_index}.")
#             return updated
#
#         result = self._run_with_retries(
#             f"update '{self.payment_tracker_sheet_name}' row {row_index}",
#             _op,
#             max_retries=max_retries,
#         )
#         if result:
#             return True
#         if fallback_append:
#             return self.append_payment_tracker_row(updates, max_retries=max_retries) is not None
#         return False
#

"""Google Sheets API v4 client for bill and payment-tracker operations."""

from __future__ import annotations

import time
from typing import Any, Callable, TypeVar

from googleapiclient.discovery import build

from app.core.config import Settings, get_settings
from app.core.logging import get_logger
from app.integrations.google_drive import get_google_credentials

logger = get_logger("integrations.google_sheets")

T = TypeVar("T")


def column_letter(column_index: int) -> str:
    """Convert a zero-based column index to an Excel-style column letter."""
    result = ""

    while column_index >= 0:
        column_index, remainder = divmod(column_index, 26)
        result = chr(65 + remainder) + result
        column_index -= 1

    return result


def clean_cell_value(value: Any) -> Any:
    """Convert unsupported values for clean, raw Sheets writes."""
    if value is None:
        return ""
    if isinstance(value, (str, int, float, bool)):
        return value
    return str(value)


class GoogleSheetsClient:
    """Header-aware client for the bill and payment-tracker sheets."""

    def __init__(self, settings: Settings | None = None) -> None:
        self.settings = settings or get_settings()

    @property
    def spreadsheet_id(self) -> str:
        return (
            self.settings.GOOGLE_SPREADSHEET_ID
            or self.settings.SHEETSON_SPREADSHEET_ID
            or ""
        ).strip()

    @property
    def bills_sheet_name(self) -> str:
        return (
            self.settings.GOOGLE_BILLS_SHEET_NAME
            or self.settings.SHEETSON_SHEET_NAME
            or "Bill Reviews"
        )

    @property
    def payment_tracker_sheet_name(self) -> str:
        return (
            self.settings.GOOGLE_PAYMENT_TRACKER_SHEET_NAME
            or self.settings.SHEETSON_PAYMENT_TRACKER_SHEET_NAME
            or "Payment Tracker"
        )

    def _service(self):
        credentials = get_google_credentials(self.settings)
        return build("sheets", "v4", credentials=credentials)

    def _run_with_retries(
        self,
        action: str,
        operation: Callable[[], T],
        max_retries: int = 3,
    ) -> T | None:
        if not self.spreadsheet_id:
            logger.error(f"Cannot {action}: GOOGLE_SPREADSHEET_ID is not configured.")
            return None

        for attempt in range(1, max_retries + 1):
            try:
                return operation()
            except Exception as exc:
                logger.warning(
                    f"Google Sheets {action} failed "
                    f"({attempt}/{max_retries}): {exc}"
                )
                if attempt < max_retries:
                    time.sleep(2 * attempt)

        logger.error(
            f"Google Sheets {action} failed after {max_retries} attempts."
        )
        return None

    def _get_sheet_info(
        self,
        service: Any,
        sheet_name: str,
    ) -> tuple[int, int]:
        """Return the tab ID and configured row count."""
        metadata = (
            service.spreadsheets()
            .get(spreadsheetId=self.spreadsheet_id)
            .execute()
        )

        for sheet in metadata.get("sheets", []):
            properties = sheet.get("properties", {})
            if properties.get("title") == sheet_name:
                sheet_id = int(properties["sheetId"])
                row_count = int(
                    properties.get("gridProperties", {}).get("rowCount", 1000)
                )
                return sheet_id, row_count

        raise ValueError(f"Tab '{sheet_name}' not found in spreadsheet.")

    def _get_headers(self, service: Any, sheet_name: str) -> list[str]:
        response = (
            service.spreadsheets()
            .values()
            .get(
                spreadsheetId=self.spreadsheet_id,
                range=f"'{sheet_name}'!1:1",
            )
            .execute()
        )
        rows = response.get("values", [])

        if not rows:
            return []

        return [str(header).strip() for header in rows[0]]

    def _read_all_rows(
        self,
        service: Any,
        sheet_name: str,
    ) -> list[dict[str, Any]]:
        """Read rows as dictionaries keyed by the first-row headers."""
        response = (
            service.spreadsheets()
            .values()
            .get(
                spreadsheetId=self.spreadsheet_id,
                range=f"'{sheet_name}'",
            )
            .execute()
        )
        values = response.get("values", [])

        if len(values) < 2:
            return []

        headers = [str(header).strip() for header in values[0]]
        records: list[dict[str, Any]] = []

        for row_number, raw_row in enumerate(values[1:], start=2):
            if not any(str(cell).strip() for cell in raw_row):
                continue

            record: dict[str, Any] = {"rowIndex": row_number}

            for column_index, header in enumerate(headers):
                if header:
                    record[header] = (
                        raw_row[column_index]
                        if column_index < len(raw_row)
                        else ""
                    )

            records.append(record)

        return records

    def _insert_row_at_top(
        self,
        service: Any,
        sheet_name: str,
        row_data: dict[str, Any],
    ) -> int:
        """Insert row 2, shift existing rows down, and write the supplied values."""
        headers = self._get_headers(service, sheet_name)

        if not headers:
            headers = list(row_data.keys())
            (
                service.spreadsheets()
                .values()
                .update(
                    spreadsheetId=self.spreadsheet_id,
                    range=f"'{sheet_name}'!A1",
                    valueInputOption="RAW",
                    body={"values": [headers]},
                )
                .execute()
            )

        sheet_id, row_count = self._get_sheet_info(service, sheet_name)

        (
            service.spreadsheets()
            .batchUpdate(
                spreadsheetId=self.spreadsheet_id,
                body={
                    "requests": [
                        {
                            "insertDimension": {
                                "range": {
                                    "sheetId": sheet_id,
                                    "dimension": "ROWS",
                                    "startIndex": 1,
                                    "endIndex": 2,
                                },
                                "inheritFromBefore": row_count <= 1,
                            }
                        }
                    ]
                },
            )
            .execute()
        )

        aligned_row = [
            clean_cell_value(row_data[header])
            if header in row_data
            else None
            for header in headers
        ]

        (
            service.spreadsheets()
            .values()
            .update(
                spreadsheetId=self.spreadsheet_id,
                range=f"'{sheet_name}'!A2",
                valueInputOption="RAW",
                body={"values": [aligned_row]},
            )
            .execute()
        )

        return 2

    def _patch_row_cells(
        self,
        service: Any,
        sheet_name: str,
        row_index: int,
        updates: dict[str, Any],
    ) -> bool:
        """Update only matching header columns in a row."""
        headers = self._get_headers(service, sheet_name)
        if not headers:
            return False

        cell_updates = []

        for column_index, header in enumerate(headers):
            if header and header in updates:
                cell_updates.append(
                    {
                        "range": (
                            f"'{sheet_name}'!"
                            f"{column_letter(column_index)}{row_index}"
                        ),
                        "values": [[clean_cell_value(updates[header])]],
                    }
                )

        if not cell_updates:
            logger.warning(
                f"No matching columns in '{sheet_name}' "
                f"for keys {list(updates.keys())}."
            )
            return False

        (
            service.spreadsheets()
            .values()
            .batchUpdate(
                spreadsheetId=self.spreadsheet_id,
                body={
                    "valueInputOption": "RAW",
                    "data": cell_updates,
                },
            )
            .execute()
        )

        return True

    def append_bill_row(
        self,
        row_data: dict[str, Any],
        max_retries: int = 3,
        sort_after: bool = False,
    ) -> int | None:
        """Insert a bill record at row 2 of Bill Reviews."""

        def operation() -> int:
            service = self._service()
            row_index = self._insert_row_at_top(
                service,
                self.bills_sheet_name,
                row_data,
            )
            logger.info(
                f"Inserted bill row at top of '{self.bills_sheet_name}' "
                f"(rowIndex={row_index})."
            )
            return row_index

        row_index = self._run_with_retries(
            f"insert row into '{self.bills_sheet_name}'",
            operation,
            max_retries=max_retries,
        )

        if row_index is not None and sort_after:
            self.sort_bills_sheet_by_date()

        return row_index

    def update_bill_row_by_request_id(
        self,
        request_id: str,
        updates: dict[str, Any],
        max_retries: int = 3,
    ) -> bool:
        """Update the Bill Reviews row matching a request ID."""
        target_id = str(request_id or "").strip()
        if not target_id:
            return False

        def operation() -> bool:
            service = self._service()
            rows = self._read_all_rows(service, self.bills_sheet_name)
            match = next(
                (
                    row
                    for row in rows
                    if str(row.get("requestId") or "").strip() == target_id
                ),
                None,
            )

            if not match:
                logger.warning(
                    f"No '{self.bills_sheet_name}' row found "
                    f"for requestId={target_id}."
                )
                return False

            row_index = int(match["rowIndex"])
            updated = self._patch_row_cells(
                service,
                self.bills_sheet_name,
                row_index,
                updates,
            )

            if updated:
                logger.info(
                    f"Updated '{self.bills_sheet_name}' row {row_index} "
                    f"for requestId={target_id}."
                )

            return updated

        result = self._run_with_retries(
            f"update '{self.bills_sheet_name}' "
            f"for requestId={target_id}",
            operation,
            max_retries=max_retries,
        )

        return bool(result)

    def find_bill_by_ura_or_doc(
        self,
        identifier: str,
        max_retries: int = 3,
    ) -> dict[str, Any] | None:
        """Find a bill by URA number, fiscal document number, or document name."""
        clean_id = (identifier or "").strip().lower()
        if not clean_id:
            return None

        def operation() -> dict[str, Any] | None:
            service = self._service()

            for row in self._read_all_rows(service, self.bills_sheet_name):
                row_ura = str(
                    row.get("uraNumber")
                    or row.get("fiscalDocumentNumber")
                    or ""
                ).strip().lower()
                row_doc = str(
                    row.get("documentName") or ""
                ).strip().lower()

                if row_ura and (
                    clean_id == row_ura
                    or clean_id in row_ura
                    or row_ura in clean_id
                ):
                    return row

                if row_doc and (
                    clean_id == row_doc
                    or clean_id in row_doc
                    or row_doc in clean_id
                ):
                    return row

            return None

        return self._run_with_retries(
            f"search '{self.bills_sheet_name}' "
            f"by URA/doc '{identifier}'",
            operation,
            max_retries=max_retries,
        )

    def sort_bills_sheet_by_date(
        self,
        date_column: str = "createdAt",
    ) -> bool:
        """Sort Bill Reviews newest-first using the Sheets API."""
        if not self.spreadsheet_id:
            return False

        try:
            service = self._service()
            sheet_id, _ = self._get_sheet_info(
                service,
                self.bills_sheet_name,
            )
            headers = self._get_headers(service, self.bills_sheet_name)

            if date_column not in headers:
                return False

            column_index = headers.index(date_column)

            (
                service.spreadsheets()
                .batchUpdate(
                    spreadsheetId=self.spreadsheet_id,
                    body={
                        "requests": [
                            {
                                "sortRange": {
                                    "range": {
                                        "sheetId": sheet_id,
                                        "startRowIndex": 1,
                                    },
                                    "sortSpecs": [
                                        {
                                            "dimensionIndex": column_index,
                                            "sortOrder": "DESCENDING",
                                        }
                                    ],
                                }
                            }
                        ]
                    },
                )
                .execute()
            )

            logger.info(
                f"Sorted '{self.bills_sheet_name}' "
                f"by '{date_column}' descending."
            )
            return True

        except Exception as exc:
            logger.debug(
                f"Could not sort Google Sheet "
                f"'{self.bills_sheet_name}': {exc}"
            )
            return False

    def append_payment_tracker_row(
        self,
        row_data: dict[str, Any],
        max_retries: int = 3,
    ) -> int | None:
        """Insert a payment-tracker record at row 2."""

        def operation() -> int:
            service = self._service()
            row_index = self._insert_row_at_top(
                service,
                self.payment_tracker_sheet_name,
                row_data,
            )
            logger.info(
                f"Inserted Payment Tracker row at top "
                f"(rowIndex={row_index})."
            )
            return row_index

        return self._run_with_retries(
            f"insert row into '{self.payment_tracker_sheet_name}'",
            operation,
            max_retries=max_retries,
        )

    def find_payment_tracker_by_invoice(
        self,
        invoice_number: str,
        max_retries: int = 3,
    ) -> dict[str, Any] | None:
        """Find a payment-tracker row matching an invoice number."""
        clean_invoice = (invoice_number or "").strip().lower()
        if not clean_invoice:
            return None

        def operation() -> dict[str, Any] | None:
            service = self._service()

            for row in self._read_all_rows(
                service,
                self.payment_tracker_sheet_name,
            ):
                row_invoice = str(
                    row.get("invoiceNumber") or ""
                ).strip().lower()

                if row_invoice and (
                    clean_invoice == row_invoice
                    or clean_invoice in row_invoice
                    or row_invoice in clean_invoice
                ):
                    return row

            return None

        return self._run_with_retries(
            f"search '{self.payment_tracker_sheet_name}' "
            f"for '{invoice_number}'",
            operation,
            max_retries=max_retries,
        )

    def update_payment_tracker_row(
        self,
        row_index: int,
        updates: dict[str, Any],
        max_retries: int = 3,
        fallback_append: bool = True,
    ) -> bool:
        """Update a payment-tracker row, appending a new row if it is missing."""

        def operation() -> bool:
            service = self._service()
            row_response = (
                service.spreadsheets()
                .values()
                .get(
                    spreadsheetId=self.spreadsheet_id,
                    range=(
                        f"'{self.payment_tracker_sheet_name}'!"
                        f"{row_index}:{row_index}"
                    ),
                )
                .execute()
            )
            existing_cells = row_response.get("values", [])

            if (
                not existing_cells
                or not any(
                    str(cell).strip()
                    for cell in existing_cells[0]
                )
            ):
                raise LookupError(
                    f"Row {row_index} does not exist "
                    f"in '{self.payment_tracker_sheet_name}'."
                )

            updated = self._patch_row_cells(
                service,
                self.payment_tracker_sheet_name,
                row_index,
                updates,
            )

            if updated:
                logger.info(
                    f"Updated Payment Tracker row {row_index}."
                )

            return updated

        result = self._run_with_retries(
            f"update '{self.payment_tracker_sheet_name}' "
            f"row {row_index}",
            operation,
            max_retries=max_retries,
        )

        if result:
            return True

        if fallback_append:
            return (
                self.append_payment_tracker_row(
                    updates,
                    max_retries=max_retries,
                )
                is not None
            )

        return False
