
import json
import os
import re
import requests
import time
from datetime import datetime

from googleapiclient.discovery import build
from services.google_drive import authenticate
from services.logger import setup_logger
from services.local_storage import append_to_csv
from services.google_drive import (
    create_or_get_bill_folder,
    upload_attachment_to_drive,
    find_file_in_folder,
    download_file_from_drive,
    update_file_in_drive
)
from services.ai_reviewer import review_bill_with_ai
from services.pdf_utils import merge_attachments_to_pdf, append_pdf

logger = setup_logger("approvalmax")

APPROVALMAX_TOKEN_URL = "https://identity.approvalmax.com/connect/token"
APPROVALMAX_CLIENT_ID = os.getenv("APPROVALMAX_CLIENT_ID")
APPROVALMAX_CLIENT_SECRET = os.getenv("APPROVALMAX_CLIENT_SECRET")
APPROVALMAX_REDIRECT_URI = os.getenv("APPROVALMAX_REDIRECT_URI")

SHEETSON_API_KEY = os.getenv("SHEETSON_API_KEY")
SHEETSON_SPREADSHEET_ID = os.getenv("SHEETSON_SPREADSHEET_ID")
SHEETSON_SHEET_NAME = os.getenv("SHEETSON_SHEET_NAME", "Sheet1")
SHEETSON_PAYMENT_TRACKER_SHEET_NAME = os.getenv("SHEETSON_PAYMENT_TRACKER_SHEET_NAME", "Payment Tracker")
SHEETSON_BASE_URL = "https://api.sheetson.com/v2/sheets"


def get_sheetson_headers() -> dict:
    return {
        "Authorization": f"Bearer {SHEETSON_API_KEY}",
        "X-Spreadsheet-Id": SHEETSON_SPREADSHEET_ID,
        "Content-Type": "application/json",
        "User-Agent": "ExperienceEducate/1.0"
    }


def append_to_sheetson(row_data: dict, max_retries: int = 3) -> bool:
    """Appends a new row to Google Sheets via Sheetson API v2 with automatic retries."""
    url = f"{SHEETSON_BASE_URL}/{SHEETSON_SHEET_NAME}"
    headers = get_sheetson_headers()

    for attempt in range(1, max_retries + 1):
        try:
            resp = requests.post(url, headers=headers, json=row_data, timeout=35)
            data = resp.json() if resp.status_code in [200, 201] else {}
            if resp.status_code in [200, 201] and data.get("type") != "SheetsonError":
                print(f"[Sheetson] SUCCESS: Appended record to Google Sheet (rowIndex: {data.get('rowIndex')}).")
                sort_sheet1_by_date()
                return True
            else:
                error_detail = data.get("name") or data.get("message") or resp.text
                print(f"[Sheetson] WARNING (Attempt {attempt}/{max_retries}): Failed to append [{resp.status_code}]: {error_detail}")
        except Exception as e:
            print(f"[Sheetson] WARNING (Attempt {attempt}/{max_retries}): Request failed: {e}")

        if attempt < max_retries:
            time.sleep(2 * attempt)

    print("[Sheetson] ERROR: All retry attempts to append row to Google Sheet failed.")
    return False


def sort_sheet1_by_date() -> None:
    """Sorts Sheet1 by createdAt descending using Google Sheets API (single atomic call)."""
    spreadsheet_id = os.getenv("GOOGLE_SPREADSHEET_ID")
    if not spreadsheet_id:
        return
    try:
        creds = authenticate()
        service = build('sheets', 'v4', credentials=creds)

        # Get sheet GID and header row in one call
        meta = service.spreadsheets().get(spreadsheetId=spreadsheet_id).execute()
        sheet_gid = None
        for s in meta.get('sheets', []):
            if s['properties']['title'] == SHEETSON_SHEET_NAME:
                sheet_gid = s['properties']['sheetId']
                break
        if sheet_gid is None:
            print(f"[Sheets Sort] Sheet '{SHEETSON_SHEET_NAME}' not found in spreadsheet.")
            return

        header_resp = service.spreadsheets().values().get(
            spreadsheetId=spreadsheet_id,
            range=f"'{SHEETSON_SHEET_NAME}'!1:1"
        ).execute()
        headers = header_resp.get('values', [[]])[0]

        if 'createdAt' not in headers:
            print("[Sheets Sort] 'createdAt' column not found — skipping sort.")
            return

        col_idx = headers.index('createdAt')

        service.spreadsheets().batchUpdate(
            spreadsheetId=spreadsheet_id,
            body={"requests": [{"sortRange": {
                "range": {"sheetId": sheet_gid, "startRowIndex": 1},
                "sortSpecs": [{"dimensionIndex": col_idx, "sortOrder": "DESCENDING"}]
            }}]}
        ).execute()
        print(f"[Sheets Sort] Sheet1 sorted by createdAt descending.")
    except Exception as e:
        print(f"[Sheets Sort] WARNING: Could not sort sheet: {e}")


def update_sheetson_row(request_id: str, updates: dict, max_retries: int = 3) -> bool:
    """Finds matching row by requestId and updates it in Google Sheets via Sheetson API v2 with automatic retries."""
    search_url = f"{SHEETSON_BASE_URL}/{SHEETSON_SHEET_NAME}"
    headers = get_sheetson_headers()
    status_label = updates.get("requestStatus", "Updated")

    for attempt in range(1, max_retries + 1):
        try:
            # 1. Attempt targeted search using where filter
            params = {"where": json.dumps({"requestId": request_id}), "limit": 1}
            resp = requests.get(search_url, headers=headers, params=params, timeout=35)

            results = []
            if resp.status_code == 200:
                data = resp.json()
                if data.get("type") != "SheetsonError":
                    results = data.get("results", [])

            # Fallback: Query first 100 rows if where search is empty
            if not results:
                resp_fallback = requests.get(search_url, headers=headers, params={"limit": 100}, timeout=35)
                if resp_fallback.status_code == 200:
                    data_fallback = resp_fallback.json()
                    if data_fallback.get("type") != "SheetsonError":
                        all_res = data_fallback.get("results", [])
                        results = [r for r in all_res if str(r.get("requestId")) == str(request_id)]

            if results and results[0].get("rowIndex"):
                row_index = results[0]["rowIndex"]
                patch_url = f"{SHEETSON_BASE_URL}/{SHEETSON_SHEET_NAME}/{row_index}"
                patch_resp = requests.patch(patch_url, headers=headers, json=updates, timeout=35)
                patch_data = patch_resp.json() if patch_resp.status_code in [200, 204] else {}
                if patch_resp.status_code in [200, 204] and patch_data.get("type") != "SheetsonError":
                    print(f"[Sheetson] SUCCESS: Sheetson row {row_index} updated to '{status_label}'.")
                    return True
                else:
                    error_detail = patch_data.get("name") or patch_data.get("message") or patch_resp.text
                    print(f"[Sheetson] WARNING (Attempt {attempt}/{max_retries}): Failed to update row [{patch_resp.status_code}]: {error_detail}")
            else:
                print(f"[Sheetson] WARNING (Attempt {attempt}/{max_retries}): No matching row found for requestId {request_id}")

        except Exception as e:
            print(f"[Sheetson] WARNING (Attempt {attempt}/{max_retries}): Error updating Sheetson row: {e}")

        if attempt < max_retries:
            time.sleep(2 * attempt)

    print(f"[Sheetson] ERROR: Failed to update row for requestId {request_id} after {max_retries} attempts.")
    return False


# ==============================================================================
# PAYMENT TRACKER SHEETSON HELPERS & CROSS-REFERENCING
# ==============================================================================

def append_to_payment_tracker(row_data: dict, max_retries: int = 3) -> bool:
    """Appends a new row to the Payment Tracker Google Sheet tab via Sheetson."""
    url = f"{SHEETSON_BASE_URL}/{SHEETSON_PAYMENT_TRACKER_SHEET_NAME}"
    headers = get_sheetson_headers()

    for attempt in range(1, max_retries + 1):
        try:
            resp = requests.post(url, headers=headers, json=row_data, timeout=35)
            data = resp.json() if resp.status_code in [200, 201] else {}
            if resp.status_code in [200, 201] and data.get("type") != "SheetsonError":
                print(f"[Payment Tracker] SUCCESS: Appended record to Payment Tracker (rowIndex: {data.get('rowIndex')}).")
                return True
            else:
                error_detail = data.get("name") or data.get("message") or resp.text
                print(f"[Payment Tracker] WARNING (Attempt {attempt}/{max_retries}): Failed to append [{resp.status_code}]: {error_detail}")
        except Exception as e:
            print(f"[Payment Tracker] WARNING (Attempt {attempt}/{max_retries}): Request failed: {e}")

        if attempt < max_retries:
            time.sleep(2 * attempt)

    print("[Payment Tracker] ERROR: All retry attempts to append to Payment Tracker failed.")
    return False


def find_sheet1_record_by_ura(ura_number: str, max_retries: int = 3) -> dict | None:
    """
    Searches Sheet1 for a record matching uraNumber, fiscalDocumentNumber, or documentName.
    Iterates all pages of Sheet1 to ensure full coverage.
    """
    if not ura_number:
        return None

    clean_ura = str(ura_number).strip().lower()
    search_url = f"{SHEETSON_BASE_URL}/{SHEETSON_SHEET_NAME}"
    headers = get_sheetson_headers()

    for attempt in range(1, max_retries + 1):
        try:
            skip = 0
            limit = 100
            while True:
                resp = requests.get(search_url, headers=headers, params={"limit": limit, "skip": skip}, timeout=35)
                if resp.status_code != 200:
                    break
                data = resp.json()
                results = data.get("results", [])
                if not results or not isinstance(results, list):
                    break

                for row in results:
                    row_ura = str(row.get("uraNumber") or row.get("fiscalDocumentNumber") or "").strip().lower()
                    row_doc = str(row.get("documentName") or "").strip().lower()
                    
                    # Only match against non-empty fields
                    if row_ura and (clean_ura == row_ura or clean_ura in row_ura or row_ura in clean_ura):
                        logger.info(f"Found Sheet1 match by URA '{row_ura}' at rowIndex {row.get('rowIndex')}.")
                        return row
                    if row_doc and (clean_ura == row_doc or clean_ura in row_doc or row_doc in clean_ura):
                        logger.info(f"Found Sheet1 match by documentName '{row_doc}' at rowIndex {row.get('rowIndex')}.")
                        return row

                if not data.get("hasNextPage"):
                    break
                skip += limit

            break
        except Exception as e:
            logger.warning(f"Error querying Sheet1 by URA (Attempt {attempt}/{max_retries}): {e}")
            if attempt < max_retries:
                time.sleep(2 * attempt)

    return None


def find_payment_tracker_by_invoice(invoice_number: str, max_retries: int = 3) -> dict | None:
    """
    Searches Payment Tracker sheet for a record matching invoiceNumber.
    """
    if not invoice_number:
        return None

    clean_inv = str(invoice_number).strip().lower()
    search_url = f"{SHEETSON_BASE_URL}/{SHEETSON_PAYMENT_TRACKER_SHEET_NAME}"
    headers = get_sheetson_headers()

    for attempt in range(1, max_retries + 1):
        try:
            skip = 0
            limit = 100
            while True:
                resp = requests.get(search_url, headers=headers, params={"limit": limit, "skip": skip}, timeout=35)
                if resp.status_code != 200:
                    break
                data = resp.json()
                results = data.get("results", [])
                if not results or not isinstance(results, list):
                    break

                for row in results:
                    r_inv = str(row.get("invoiceNumber") or "").strip().lower()
                    if r_inv and (clean_inv == r_inv or clean_inv in r_inv or r_inv in clean_inv):
                        logger.info(f"Found Payment Tracker record for invoice '{invoice_number}' at rowIndex {row.get('rowIndex')}.")
                        return row

                if not data.get("hasNextPage"):
                    break
                skip += limit

            break
        except Exception as e:
            logger.warning(f"Error searching Payment Tracker (Attempt {attempt}/{max_retries}): {e}")
            if attempt < max_retries:
                time.sleep(2 * attempt)

    return None


def update_payment_tracker_row(row_index: int, updates: dict, max_retries: int = 3) -> bool:
    """
    Updates a specific row in the Payment Tracker sheet.
    If row is not found or fails, automatically falls back to appending.
    """
    patch_url = f"{SHEETSON_BASE_URL}/{SHEETSON_PAYMENT_TRACKER_SHEET_NAME}/{row_index}"
    headers = get_sheetson_headers()

    for attempt in range(1, max_retries + 1):
        try:
            resp = requests.patch(patch_url, headers=headers, json=updates, timeout=35)
            data = resp.json() if resp.status_code == 200 else {}
            if resp.status_code in [200, 204] and data.get("type") != "SheetsonError":
                print(f"[Payment Tracker] SUCCESS: Row {row_index} updated with {list(updates.keys())}.")
                return True
            else:
                error_detail = data.get("name") or data.get("message") or resp.text
                print(f"[Payment Tracker] WARNING (Attempt {attempt}/{max_retries}): Update failed: {error_detail}")
                if "NotFound" in str(error_detail) or "RowNotFound" in str(error_detail):
                    print(f"[Payment Tracker] Row {row_index} not found on Sheetson. Falling back to appending new record...")
                    return append_to_payment_tracker(updates)
        except Exception as e:
            print(f"[Payment Tracker] WARNING (Attempt {attempt}/{max_retries}): Error updating row: {e}")

        if attempt < max_retries:
            time.sleep(2 * attempt)

    print(f"[Payment Tracker] ERROR: Failed to update row {row_index} after {max_retries} attempts. Appending as fallback...")
    return append_to_payment_tracker(updates)





# In-memory token-cache
TOKEN_CACHE = {
    "access_token": os.getenv("INITIAL_ACCESS_TOKEN"),
    "expires_at": 0,
    "refresh_token": os.getenv("INITIAL_REFRESH_TOKEN"),
}


def update_token_cache(access_token, refresh_token):
    TOKEN_CACHE["access_token"] = access_token
    if refresh_token:
        TOKEN_CACHE["refresh_token"] = refresh_token
    TOKEN_CACHE["expires_at"] = time.time() + 3600


def get_access_token() -> str:
    """
    Return Valid Bearer Token and Automatically uses the Refresh Token if Access Token is Expired.
    """
    current_time = time.time()

    if TOKEN_CACHE["access_token"] and current_time < TOKEN_CACHE["expires_at"] - 60:
        return TOKEN_CACHE["access_token"]

    client_id = os.getenv("APPROVALMAX_CLIENT_ID") or APPROVALMAX_CLIENT_ID
    client_secret = os.getenv("APPROVALMAX_CLIENT_SECRET") or APPROVALMAX_CLIENT_SECRET
    refresh_token = TOKEN_CACHE.get("refresh_token") or os.getenv("INITIAL_REFRESH_TOKEN")

    if not refresh_token:
        if TOKEN_CACHE.get("access_token"):
            return TOKEN_CACHE["access_token"]
        raise RuntimeError("No ApprovalMax refresh token available. Please visit /auth/approvalmax to authorize.")

    payload = {
        "grant_type": "refresh_token",
        "refresh_token": refresh_token,
        "client_id": client_id,
        "client_secret": client_secret,
    }
    headers = {"Content-Type": "application/x-www-form-urlencoded"}
    response = requests.post(APPROVALMAX_TOKEN_URL, data=payload, headers=headers, timeout=10)
    if response.status_code == 200:
        data = response.json()
        TOKEN_CACHE["access_token"] = data["access_token"]
        TOKEN_CACHE["expires_at"] = time.time() + data.get("expires_in", 3600)

        try:
            env_path = os.path.join(os.path.dirname(os.path.dirname(__file__)), ".env")
            from dotenv import set_key
            set_key(env_path, "INITIAL_ACCESS_TOKEN", data["access_token"])
        except Exception:
            pass

        if "refresh_token" in data:
            TOKEN_CACHE["refresh_token"] = data["refresh_token"]
            try:
                set_key(env_path, "INITIAL_REFRESH_TOKEN", data["refresh_token"])
            except Exception:
                pass

        return TOKEN_CACHE["access_token"]
    else:
        # If refresh failed but an access token is in cache, fallback to it
        if TOKEN_CACHE.get("access_token"):
            logger.warning(f"Refresh failed [{response.status_code}], attempting fallback with cached access token.")
            return TOKEN_CACHE["access_token"]
        raise RuntimeError(f"ApprovalMax Token refresh failed [{response.status_code}]: {response.text}. Please visit /auth/approvalmax to re-authorize.")


def sanitize_name(name: str) -> str:
    """Removes invalid characters for directories and filenames."""
    if not name:
        return ""
    clean = re.sub(r'[\\/*?:"<>|]', "", str(name)).strip()
    return clean


def clean_html(raw_html):
    """Strip HTML tags from text fields."""
    if not raw_html:
        return ""
    cleantext = re.sub(r'<.*?>', '', str(raw_html))
    return cleantext.strip()


def format_date(date_str):
    """Format ISO 8601 date strings to readable timestamps."""
    if not date_str:
        return ""
    try:
        if "T" in str(date_str):
            dt = str(date_str).split(".")[0].replace("T", " ")
            return dt
    except Exception:
        pass
    return str(date_str)


def summarize_events(events_list):
    """Summarize event types sequence."""
    if not events_list or not isinstance(events_list, list):
        return ""
    return " -> ".join([e.get('eventType', 'unknown') for e in events_list if isinstance(e, dict)])


def get_document_endpoint(company_id: str, request_id: str, request_type: str) -> str:
    """Resolve the correct OpenAPI endpoint for QuickBooks, Standalone, and Xero."""
    base = f"https://public-api.approvalmax.com/api/v1/companies/{company_id}"
    if request_type == "QBooksBill":
        return f"{base}/qbooks/bills/{request_id}"
    elif request_type == "QBooksPurchaseOrder":
        return f"{base}/qbooks/purchase-orders/{request_id}"
    elif request_type == "QBooksExpense":
        return f"{base}/qbooks/expenses/{request_id}"
    elif request_type == "StandaloneDocument":
        return f"{base}/standalone/documents/{request_id}"
    elif request_type == "XeroBill":
        return f"{base}/xero/bills/{request_id}"
    elif request_type == "XeroPurchaseOrder":
        return f"{base}/xero/purchase-orders/{request_id}"
    else:
        return f"{base}/standalone/documents/{request_id}"


def get_author_info(company_id: str, request_id: str, request_type: str) -> dict:
    """Extracts author profile details for a request."""
    print(f"[ApprovalMax] Fetching author info for Request: {request_id}")
    author_id = None
    author_name = "Unknown Author"
    try:
        token = get_access_token()
        request_url = get_document_endpoint(company_id, request_id, request_type)

        headers = {
            'Authorization': f'Bearer {token}',
            'User-Agent': 'ExperienceEducate/1.0'
        }
        session = requests.Session()

        response = session.get(request_url, headers=headers, timeout=10)
        if response.status_code == 200:
            data = response.json()
            author_event = data.get("events", [])
            if author_event and isinstance(author_event, list) and len(author_event) > 0:
                author_id = author_event[0].get("authorId")

            if author_id:
                author_url = f"https://public-api.approvalmax.com/api/v1/companies/{company_id}/userProfiles/{author_id}"
                user_resp = session.get(author_url, headers=headers, timeout=10)
                if user_resp.status_code == 200:
                    user_data = user_resp.json()
                    first_name = user_data.get("firstName", "")
                    last_name = user_data.get("lastName", "")
                    author_name = f"{first_name} {last_name}".strip() or "Unknown Author"
                    print(f"[ApprovalMax] Author Identified: {author_name} (ID: {author_id})")
    except Exception as e:
        print(f"[ApprovalMax] Warning: Could not fetch author profile: {e}")

    return {"author_id": author_id, "author_name": author_name}


def download_attachment(company_id: str, request_id: str, attachment_id: str, file_name: str, token: str, dest_dir: str = "downloads") -> str | None:
    """Downloads a single attachment and saves it locally into dest_dir."""
    url = f"https://public-api.approvalmax.com/api/v1/companies/{company_id}/requests/{request_id}/attachments/{attachment_id}"
    headers = {
        'Authorization': f'Bearer {token}',
        'User-Agent': 'ExperienceEducate/1.0'
    }

    try:
        response = requests.get(url, headers=headers, timeout=15)
        if response.status_code == 200:
            os.makedirs(dest_dir, exist_ok=True)
            safe_file_name = sanitize_name(file_name) or "attachment.pdf"
            file_path = os.path.join(dest_dir, f"{attachment_id[:8]}_{safe_file_name}")
            with open(file_path, 'wb') as f:
                f.write(response.content)
            print(f"[ApprovalMax] Downloaded attachment: {file_path}")
            return file_path
        else:
            print(f"[ApprovalMax] Failed to download {file_name} [{response.status_code}]: {response.text}")
            return None
    except Exception as e:
        print(f"[ApprovalMax] Download error for {file_name}: {e}")
        return None


def handle_bill_submitted(company_id: str, request_id: str, request_type: str, timestamp: str, token: str):
    """
    Workflow for a newly submitted bill:
    1. Fetches bill details and creates unique Google Drive folder immediately.
    2. Downloads & merges all attachments into one PDF.
    3. Uploads merged PDF into the folder.
    4. Runs AI Review.
    5. Logs to Sheety.
    """
    details_url = get_document_endpoint(company_id, request_id, request_type)
    headers = {
        'Authorization': f'Bearer {token}',
        'User-Agent': 'ExperienceEducate/1.0'
    }

    details_resp = requests.get(details_url, headers=headers, timeout=15)
    if details_resp.status_code != 200:
        print(f"[ApprovalMax] ERROR: Failed to fetch bill details [{details_resp.status_code}]: {details_resp.text}")
        return

    data = details_resp.json()
    doc_name = str(data.get("documentNumber") or data.get("name") or "Bill")
    friendly_name = str(data.get("friendlyName") or "")
    safe_doc = sanitize_name(doc_name) or "Bill"
    safe_vendor = sanitize_name(friendly_name) or "Vendor"

    # 1. Create Unique & Understandable Google Drive Folder FIRST
    folder_name = f"{safe_doc} - {safe_vendor} - {request_id[:8]}".strip(" -_")
    print(f"[Workflow] Initializing Drive folder: '{folder_name}'")
    folder_id, folder_link = create_or_get_bill_folder(folder_name)

    # 2. Download and merge attachments
    attachments = data.get("attachments", [])
    drive_links = []
    if folder_link:
        drive_links.append(f"Folder: {folder_link}")

    download_dir = os.path.join("downloads", request_id)
    downloaded_files = []

    if attachments:
        print(f"[ApprovalMax] Found {len(attachments)} attachment(s). Downloading...")
        for att in attachments:
            att_id = att.get("attachmentId")
            file_name = att.get("fileName", "unnamed_file.pdf")
            downloaded_path = download_attachment(company_id, request_id, att_id, file_name, token, dest_dir=download_dir)
            if downloaded_path:
                downloaded_files.append(downloaded_path)

        if downloaded_files:
            output_pdf_name = f"{safe_doc}_Combined.pdf"
            output_pdf_path = os.path.join(download_dir, output_pdf_name)

            try:
                print("[PDF Merger] Merging attachments into combined PDF...")
                merged_pdf_path = merge_attachments_to_pdf(downloaded_files, output_pdf_path)

                print(f"[Google Drive] Uploading merged PDF to Drive folder ({folder_name})...")
                file_id, file_link = upload_attachment_to_drive(merged_pdf_path, folder_id, output_pdf_name)
                if file_link:
                    drive_links.append(f"File: {file_link}")
            except Exception as e:
                print(f"[Google Drive] ERROR: Failed to upload merged PDF to Drive: {e}")

    # 3. Fetch Author & AI Review
    author_info = get_author_info(company_id, request_id, request_type)
    author_full_name = author_info["author_name"]
    data["_request_type"] = request_type
    data["_author_full_name"] = author_full_name

    amount_match = False
    ai_decision = "FLAG"
    ai_review_text = "Pending"
    ura_number = ""

    try:
        print("[AI Reviewer] Sending bill and attachments to AI for review...")
        ai_res = review_bill_with_ai(data, attachment_paths=downloaded_files)
        if isinstance(ai_res, dict):
            amount_match = ai_res.get("amount_match", False)
            ai_decision = ai_res.get("overall_status", "FLAG")
            ai_review_text = ai_res.get("summary_formatted", "")
            raw_ext = ai_res.get("raw_result", {}).get("extracted_invoice", {})
            ura_number = str(raw_ext.get("ura_reference") or raw_ext.get("fiscal_document_number") or "").strip()
        else:
            ai_review_text = str(ai_res)

        data["_ai_review"] = ai_review_text
        data["_amount_match"] = amount_match
        data["_ai_decision"] = ai_decision
        data["_ura_number"] = ura_number
        print(f"[AI Reviewer] AI Review Complete: Decision={ai_decision}, AmountMatch={amount_match}, URA='{ura_number}'\n{ai_review_text}")
    except Exception as ai_err:
        print(f"[AI Reviewer] AI Review skipped/error: {ai_err}")
        ai_review_text = f"Error during AI review: {str(ai_err)}"

    # If URA number wasn't extracted from AI, fallback to documentNumber
    if not ura_number:
        ura_number = str(data.get("documentNumber") or data.get("name") or "").strip()

    # Clean up local temporary directory after AI review and drive upload
    try:
        for f in downloaded_files:
            if os.path.exists(f): os.remove(f)
        if 'output_pdf_path' in locals() and os.path.exists(output_pdf_path):
            os.remove(output_pdf_path)
        if os.path.exists(download_dir):
            os.rmdir(download_dir)
        print("[Cleanup] Cleaned up temporary download files.")
    except Exception as clean_err:
        print(f"[Cleanup] Cleanup warning: {clean_err}")

    # 4. Save Record to Google Sheets via Sheetson
    row_data = {
        "requestId": request_id,
        "version": data.get("version"),
        "origin": data.get("origin"),
        "friendlyName": data.get("friendlyName"),
        "currencyCode": data.get("currencyCode"),
        "exchangeRate": data.get("exchangeRate"),
        "createdAt": format_date(data.get("createdAt")),
        "modifiedAt": format_date(data.get("modifiedAt")),
        "decisionDate": format_date(data.get("decisionDate")),
        "requestStatus": data.get("requestStatus", "Submitted"),
        "total": data.get("total"),
        "documentName": data.get("documentNumber", data.get("name")),
        "uraNumber": ura_number,
        "fiscalDocumentNumber": ura_number,
        "events": summarize_events(data.get("events", [])),
        "description": clean_html(data.get("description")),
        "date": format_date(data.get("date")),
        "additionalInformation": clean_html(data.get("additionalInformation")),
        "requestType": request_type,
        "authorFullName": author_full_name,
        "amountMatch": amount_match,
        "aiDecision": ai_decision,
        "aidecision": ai_decision,
        "aiReview": ai_review_text,
        "driveLinks": "\n".join(drive_links)
    }

    # 4. Save Record to Google Sheets via Sheetson
    append_to_sheetson(row_data)

    try:
        append_to_csv("bills_log.csv", row_data)
        print("[Local Storage] SUCCESS: Appended record to bills_log.csv")
    except Exception as csv_err:
        print(f"[Local Storage] CSV append error: {csv_err}")


def handle_bill_approved(company_id: str, request_id: str, request_type: str, timestamp: str, token: str):
    """
    Workflow when a bill is approved:
    1. Fetches updated bill details (decisionDate, events, status).
    2. Updates corresponding row in Google Sheets via Sheetson (requestStatus -> Approved).
    3. Performs two-way synchronization with Payment Tracker sheet.
    """
    print(f"[ApprovalMax] Processing Approved Bill: {request_id}")
    details_url = get_document_endpoint(company_id, request_id, request_type)
    headers = {
        'Authorization': f'Bearer {token}',
        'User-Agent': 'ExperienceEducate/1.0'
    }

    details_resp = requests.get(details_url, headers=headers, timeout=20)
    if details_resp.status_code != 200:
        print(f"[ApprovalMax] ERROR: Failed to fetch bill details [{details_resp.status_code}]: {details_resp.text}")
        return

    data = details_resp.json()
    decision_date = format_date(data.get("decisionDate", datetime.utcnow().isoformat()))
    doc_name = str(data.get("documentNumber") or data.get("name") or "").strip()
    description = clean_html(data.get("description") or "")

    # Two-way sync: Find matching row in Payment Tracker and update finance approval date & details
    try:
        # Check by documentName / invoiceNumber in Payment Tracker
        tracker_match = find_payment_tracker_by_invoice(doc_name)
        if tracker_match and tracker_match.get("rowIndex"):
            row_idx = tracker_match["rowIndex"]
            print(f"[Payment Tracker Sync] Found matching tracker row {row_idx} for invoice '{doc_name}'. Updating approval info.")
            tracker_updates = {
                "dateApprovedByFinance": decision_date
            }
            if description and not tracker_match.get("requestDetails"):
                tracker_updates["requestDetails"] = description
            update_payment_tracker_row(row_idx, tracker_updates)

            # If Payment Tracker has the real FDN / URA number, backfill Sheet1 as well
            real_fdn = tracker_match.get("invoiceNumber")
            if real_fdn and real_fdn != "N/A" and real_fdn != doc_name:
                update_payload["uraNumber"] = real_fdn
                update_payload["fiscalDocumentNumber"] = real_fdn
    except Exception as sync_err:
        print(f"[Payment Tracker Sync] Error during approval two-way sync: {sync_err}")

    # Update Sheetson row matching requestId in Sheet1
    update_sheetson_row(request_id, update_payload)


def handle_bill_rejected(company_id: str, request_id: str, request_type: str, timestamp: str, token: str):
    """
    Workflow when a bill is rejected:
    1. Fetches updated bill details (decisionDate, events, status).
    2. Updates corresponding row in Google Sheets via Sheetson (requestStatus -> Rejected).
    """
    print(f"[ApprovalMax] Processing Rejected Bill: {request_id}")
    details_url = get_document_endpoint(company_id, request_id, request_type)
    headers = {
        'Authorization': f'Bearer {token}',
        'User-Agent': 'ExperienceEducate/1.0'
    }

    decision_date = format_date(timestamp or datetime.utcnow().isoformat())
    events_summary = "Bill Rejected"

    details_resp = requests.get(details_url, headers=headers, timeout=20)
    if details_resp.status_code == 200:
        data = details_resp.json()
        decision_date = format_date(data.get("decisionDate", timestamp or datetime.utcnow().isoformat()))
        events_summary = summarize_events(data.get("events", []))
    else:
        print(f"[ApprovalMax] WARNING: Could not fetch bill details [{details_resp.status_code}], proceeding to update status with webhook timestamp.")

    update_payload = {
        "requestStatus": "Rejected",
        "decisionDate": decision_date,
        "events": events_summary
    }
    update_sheetson_row(request_id, update_payload)


def process_approvalmax_workflow(payload: dict):
    """
    Main webhook entrypoint for ApprovalMax. Handles Submitted, Approved, and Rejected events.
    """
    if not payload:
        return "No payload"

    print(f"[Webhook] Received Webhook Payload: {payload}")
    events = payload.get("Events", [])
    token = get_access_token()

    for event in events:
        event_type = str(event.get("EventType", ""))
        event_sub_type = str(event.get("EventSubType", ""))
        request_type = event.get("RequestType", "StandaloneDocument")
        request_id = event.get("RequestId")
        company_id = event.get("CompanyId")
        timestamp = event.get("TimeStamp", "")

        print(f"[Workflow] Processing Event: '{event_type}' (SubType: '{event_sub_type}') for Request: {request_id}")

        if not request_id or not company_id:
            continue

        try:
            # Flexible event matching for Submission
            is_submitted = (
                "submit" in event_type.lower() or
                "submit" in event_sub_type.lower() or
                "create" in event_type.lower() or
                "new" in event_type.lower() or
                event_type in ["Submitted", "Submitted for approval", "WorkflowStarted"] or
                event_sub_type in ["SubmittedByRequester", "Submitted"]
            )

            # Flexible event matching for Approval
            is_approved = (
                "approv" in event_type.lower() or
                "approv" in event_sub_type.lower() or
                "decid" in event_type.lower() or
                event_type in ["Approved", "Decided", "ApprovalDecisionMade"] or
                event_sub_type in ["Approved", "Decided"]
            )

            # Flexible event matching for Rejection / Cancellation
            is_rejected = (
                "reject" in event_type.lower() or
                "reject" in event_sub_type.lower() or
                "declin" in event_type.lower() or
                "cancel" in event_type.lower() or
                event_type in ["Rejected", "Declined", "Cancelled", "ApprovalRejected"] or
                event_sub_type in ["Rejected", "Declined", "Cancelled"]
            )

            if is_submitted:
                print("[Workflow] Event classified as BILL SUBMITTED.")
                handle_bill_submitted(company_id, request_id, request_type, timestamp, token)
            elif is_approved:
                print("[Workflow] Event classified as BILL APPROVED.")
                handle_bill_approved(company_id, request_id, request_type, timestamp, token)
            elif is_rejected:
                print("[Workflow] Event classified as BILL REJECTED.")
                handle_bill_rejected(company_id, request_id, request_type, timestamp, token)
            else:
                print(f"[Workflow] INFO: Defaulting to bill submission handler for event: {event_type}")
                handle_bill_submitted(company_id, request_id, request_type, timestamp, token)

        except Exception as e:
            print(f"[Workflow] ERROR: Error during workflow processing for request {request_id}: {e}")

    return "Done"

