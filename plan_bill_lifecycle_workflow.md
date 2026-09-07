# Implementation Plan: Bill Lifecycle Automation (Drive Folders, PDF Merging, Audit Trail Integration & Google Sheets Sync)

## Goal Description
Implement an end-to-end automated workflow for bills raised and approved in ApprovalMax (focusing on **QuickBooks Online** and **Standalone Documents**):
1. **Bill Raised (`Submitted` / `SubmittedByRequester`)**:
   - Create a dedicated Google Drive folder with a unique, human-readable name: `[DocumentNumber] - [Supplier] - [ShortRequestId]`.
   - Download all submitted invoice/receipt attachments, convert images (PNG/JPG) to PDF, and merge them into a single PDF: `[DocumentNumber]_Combined.pdf`.
   - Save/upload the merged PDF into the newly created Google Drive folder.
   - Insert the bill details, AI review, and Google Drive links into Google Sheets via Sheety.
2. **Bill Approved (`Approved` / `Decided` / `ApprovalDecisionMade`)**:
   - Locate the bill's existing Google Drive folder and its current PDF file.
   - Download the official native ApprovalMax **Audit Report PDF**.
   - Append the Audit Report pages to the end of the existing PDF.
   - Update/replace the PDF in Google Drive in place.
   - Update the existing Google Sheets row via Sheety (`requestStatus = "Approved"`, `decisionDate`, updated events log).

---

## User Review Required

> [!IMPORTANT]
> - **Folder Naming Format**:
>   `{documentNumber or "Bill"} - {friendlyName or "Vendor"} - {requestId[:8]}`
>   *Example*: `INV-2024-001 - Acme Supplies Ltd - f473099f`
> - **PDF File Naming Format**:
>   `{documentNumber or "Bill"}_Combined.pdf`
> - **Audit Trail Merging**:
>   When approved, the official ApprovalMax Audit Report is appended to the end of `{documentNumber}_Combined.pdf`, creating a single, complete compliance document.
> - **Google Sheet Synchronization**:
>   - *On Submission*: Creates a new row via Sheety.
>   - *On Approval*: Searches and updates the existing row matching `requestId`.

---

## Architecture & Lifecycle Flow

```mermaid
sequenceDiagram
    autonumber
    actor Requester
    participant AM as ApprovalMax
    participant API as FastAPI Webhook Server
    participant AI as AI Reviewer (OpenAI)
    participant PDF as PDF Merger (pypdf + Pillow)
    participant Drive as Google Drive API
    participant Sheet as Google Sheets (Sheety)

    %% PHASE 1: SUBMISSION
    Note over Requester,Sheet: PHASE 1: Bill Raised / Submitted
    Requester->>AM: Submits Bill with Attachments
    AM->>API: Webhook (EventType: Submitted)
    API->>AM: Fetch Bill Details & Attachments
    API->>AI: Review Bill with AI
    API->>Drive: Create Dedicated Bill Folder ("INV-101 - Acme - ab12cd34")
    Drive-->>API: Folder ID & Folder Link
    API->>AM: Download all Attachments (PDFs & Images)
    API->>PDF: Merge into "INV-101_Combined.pdf"
    PDF-->>API: Merged PDF file
    API->>Drive: Upload Merged PDF to Bill Folder
    Drive-->>API: File ID & Web Link
    API->>Sheet: Insert New Row (Bill Details + AI Review + Folder & File Links)

    %% PHASE 2: APPROVAL
    Note over Requester,Sheet: PHASE 2: Bill Approved
    AM->>API: Webhook (EventType: Approved)
    API->>AM: Fetch Approved Bill Details & Native Audit Report
    API->>Drive: Locate Bill Folder & Download existing "INV-101_Combined.pdf"
    API->>AM: Download Native Audit Report PDF
    API->>PDF: Append Audit Report to end of "INV-101_Combined.pdf"
    PDF-->>API: Updated Combined PDF
    API->>Drive: Update File in Google Drive (In-Place)
    API->>Sheet: Update Existing Row (Status: Approved, Decision Date, Links)
```

---

## Proposed File Changes

### 1. Requirements & Dependencies
#### [MODIFY] [requirements.txt](file:///C:/Users/HP/PycharmProjects/ExperienceEducate/requirements.txt)
Add `pypdf` and `pillow` for PDF manipulation and image-to-PDF conversion:
```text
requests~=2.34.2
fastapi~=0.141.0
python-dotenv~=1.0.1
google-api-python-client
google-auth~=2.56.3
pypdf~=4.2.0
pillow~=10.3.0
```

---

### 2. PDF Utility Module (`services/pdf_utils.py`)
#### [NEW] [services/pdf_utils.py](file:///C:/Users/HP/PycharmProjects/ExperienceEducate/services/pdf_utils.py)
A clean, modular service to handle all PDF creation and merging operations:
- `merge_attachments_to_pdf(file_paths: list[str], output_pdf_path: str) -> str`:
  - Iterates through downloaded attachments.
  - If a file is a PDF, appends all pages via `pypdf.PdfWriter`.
  - If a file is an image (`.png`, `.jpg`, `.jpeg`, `.webp`, `.tiff`), converts to RGB, saves as PDF pages in memory, and appends to the PDF writer.
- `append_pdf(base_pdf_path: str, append_pdf_path: str, output_pdf_path: str) -> str`:
  - Appends the ApprovalMax native Audit Report to the end of the existing combined PDF.

---

### 3. Google Drive Service (`services/google_drive.py`)
#### [MODIFY] [services/google_drive.py](file:///C:/Users/HP/PycharmProjects/ExperienceEducate/services/google_drive.py)
Enhance Google Drive integration with folder creation, file uploading, searching, and in-place updating:
- `create_or_get_bill_folder(folder_name: str, parent_folder_id: str = None) -> tuple[str, str]`:
  - Checks if a folder with `folder_name` already exists in `GOOGLE_DRIVE_FOLDER_ID`.
  - If not, creates the folder and returns `(folder_id, folder_view_link)`.
- `upload_file_to_folder(file_path: str, file_name: str, folder_id: str) -> tuple[str, str]`:
  - Uploads a new PDF file directly into the bill's folder and returns `(file_id, web_view_link)`.
- `find_file_in_folder(folder_id: str, file_name: str = None) -> dict`:
  - Finds the existing combined PDF inside the bill folder.
- `download_file_from_drive(file_id: str, destination_path: str) -> str`:
  - Downloads the existing PDF from Drive to append the audit trail.
- `update_file_in_drive(file_id: str, new_file_path: str) -> tuple[str, str]`:
  - Updates the existing Google Drive file content in place (retaining the file ID/link).

---

### 4. ApprovalMax Workflow Engine (`services/approvalmax.py`)
#### [MODIFY] [services/approvalmax.py](file:///C:/Users/HP/PycharmProjects/ExperienceEducate/services/approvalmax.py)
Update `process_approvalmax_workflow(payload)` to handle the two lifecycle events:

#### A. Event: `Submitted` / `SubmittedByRequester`
1. Extract document details via OpenAPI endpoints for QuickBooks (`qbooks/bills`, `qbooks/purchase-orders`, `qbooks/expenses`) or Standalone (`standalone/documents`).
2. Fetch author profile and run AI review (`review_bill_with_ai`).
3. Construct unique folder name:
   ```python
   folder_name = sanitize_name(f"{doc_name} - {friendly_name} - {request_id[:8]}")
   folder_id, folder_link = create_or_get_bill_folder(folder_name)
   ```
4. Download all attachments for the bill into `downloads/{request_id}/`.
5. Merge all attachments into `downloads/{request_id}/{doc_name}_Combined.pdf`.
6. Upload merged PDF into `folder_id` in Google Drive -> get `file_id, file_link`.
7. Prepare `driveLinks`: `f"Folder: {folder_link}\nFile: {file_link}"`.
8. POST row to Sheety (`https://api.sheety.co/...`).

#### B. Event: `Approved` / `Decided` / `ApprovalDecisionMade`
1. Extract updated document details and identify the native Audit Report attachment (e.g. filename containing `Audit`, `AuditReport`, or last attachment generated).
2. Locate the bill's folder in Google Drive by folder name or search.
3. Download the current `{doc_name}_Combined.pdf` from Drive.
4. Download the native Audit Report attachment from ApprovalMax.
5. Append the Audit Report to the end of `{doc_name}_Combined.pdf`.
6. Update the existing file in Google Drive via `update_file_in_drive`.
7. Locate the existing row in Google Sheets via Sheety using `requestId` and send a `PUT` request to update:
   - `requestStatus`: `"Approved"`
   - `decisionDate`: `format_date(data.get("decisionDate"))`
   - `events`: updated events summary
   - `driveLinks`: updated/verified links

---

## Verification Plan

### Automated Verification Tests
1. **Dependency Installation**:
   ```powershell
   .venv\Scripts\pip install -r requirements.txt
   ```
2. **PDF Merger Unit Test**:
   - Create a test script in `tests/test_pdf_workflow.py`.
   - Test merging multiple PDFs and PNG/JPG images into a single valid PDF.
   - Test appending an audit report to the end of an existing PDF.
3. **Google Drive Integration Test**:
   - Test creating a subfolder under `GOOGLE_DRIVE_FOLDER_ID`.
   - Test uploading a PDF to that subfolder.
   - Test downloading, appending, and in-place updating of the file in Drive.
4. **Sheety Synchronization Test**:
   - Test row creation and row update by `requestId`.

### Manual End-to-End Verification
1. Run `python test_webhook.py` simulating a `Submitted` bill event.
   - Check that a new Drive folder `[DocumentNumber] - [Supplier] - [RequestId]` is created.
   - Check that all attachments are combined into one PDF inside the folder.
   - Check that Sheety has the new row with status and Drive links.
2. Run `python test_webhook.py` simulating an `Approved` event for the same bill.
   - Check that the existing PDF in Drive now has the Audit Report at the end.
   - Check that the Sheety row status updates to `Approved`.
