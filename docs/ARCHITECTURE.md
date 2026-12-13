# Architecture Overview

## 1. Domain-Layered Package Structure

The codebase is organized strictly by domain responsibility, enforcing unidirectional downward dependencies (`api` $\rightarrow$ `workflows` $\rightarrow$ `{compliance, integrations}` $\rightarrow$ `models` $\rightarrow$ `core`):

```text
app/
  main.py           # FastAPI application factory, lifespan DB init, correlation/challenge middleware
  api/              # Thin FastAPI HTTP controllers (webhooks.py, auth.py, health.py, dependencies.py)
  workflows/        # Business orchestration (bill_lifecycle.py, fiscal_email.py, reconciliation.py)
  integrations/     # Pure external API clients (approvalmax.py, nylas.py, google_drive.py, google_sheets.py, openrouter.py)
  compliance/       # Versioned YAML policies (policies/uganda_v1.yaml), deterministic rules, AI reviewer & extractor
  models/           # SQLAlchemy 2.0 ORM models & Pydantic schemas (bills.py, invoices.py, webhook_events.py, oauth_tokens.py)
  core/             # Settings (pydantic-settings), structured logging, Sentry init, HMAC security, PDF/text helpers
scripts/            # Dev & ops CLIs (run_local.py, manage_webhook.py, get_google_token.py, sort_sheet1.gs)
docs/               # PRD.md, ARCHITECTURE.md, RUNBOOK.md
tests/              # Unit & golden-fixture test suites (fixtures/*.json, test_*.py)
```

```mermaid
flowchart TD
    API["app/api (Thin FastAPI Controllers)"]
    WF["app/workflows (Bill Lifecycle, Fiscal Email, Reconciliation)"]
    COMP["app/compliance (Policy Loader, Deterministic Rules, AI Reviewer & Extractor)"]
    INT["app/integrations (ApprovalMax, Nylas, Drive, Sheets, OpenRouter)"]
    MOD["app/models (SQLAlchemy 2.0 ORM & Pydantic v2 Schemas)"]
    CORE["app/core (Settings, Logging, Sentry, Security, PDF)"]

    API --> WF
    API --> INT
    API --> CORE
    WF --> COMP
    WF --> INT
    WF --> MOD
    WF --> CORE
    COMP --> INT
    COMP --> MOD
    COMP --> CORE
    INT --> MOD
    INT --> CORE
    MOD --> CORE
```

---

## 2. Layer Responsibilities & Boundaries

| Layer | Responsibility | Prohibited in Layer |
| :--- | :--- | :--- |
| **`app/api/`** | HTTP routing, header/query extraction, HMAC signature validation gate, enqueuing background tasks, returning typed Pydantic responses. | Direct third-party REST calls, PDF manipulation, SQL queries, compliance calculations. |
| **`app/workflows/`** | Multi-step business processes across Drive, Sheets, Compliance, and Database; temporary file lifecycle cleanup; webhook idempotency tracking; two-way sheet reconciliation. | Raw FastAPI `Request`/`HTTPException` objects, hardcoded compliance thresholds. |
| **`app/compliance/`** | Loading versioned YAML policy specs (`policies/uganda_v1.yaml`), running deterministic arithmetic/date/threshold rules, rendering policy-aligned prompts, parsing multimodal extraction outputs. | Google Drive uploads, Sheetson writes, ApprovalMax/Nylas HTTP calls. |
| **`app/integrations/`** | Pure, stateless or token-managed client wrappers around a single external provider (`ApprovalMaxClient`, `NylasClient`, `GoogleDriveClient`, `GoogleSheetsClient`, `OpenRouterClient`). | Cross-service orchestration (e.g., `ApprovalMaxClient` never calls Drive, Sheets, or OpenRouter). |
| **`app/models/`** | SQLAlchemy 2.0 declarative tables (`bills`, `fiscal_invoices`, `webhook_events`, `oauth_tokens`), DB engine/session management, and Pydantic v2 DTOs / Sheetson row serializers. | External network I/O or business workflow branching. |
| **`app/core/`** | `Settings` (`pydantic-settings`), correlation-ID structured logging (console, rotating file, optional JSON), Sentry SDK setup with header scrubbing, HMAC verifiers, and pure `pypdf`/`Pillow` helpers. | Domain-specific models or external service clients. |

---

## 3. Core Workflow Sequence Diagrams

### 3.1 ApprovalMax Bill Lifecycle (`Submitted` $\rightarrow$ `Approved`)

```mermaid
sequenceDiagram
    autonumber
    participant AM as ApprovalMax
    participant API as app/api/webhooks.py
    participant WF as BillLifecycleWorkflow
    participant Drive as GoogleDriveClient
    participant Rev as ComplianceReviewer
    participant Recon as ReconciliationWorkflow
    participant Sheets as GoogleSheetsClient
    participant DB as SQLAlchemy DB

    AM->>API: POST /webhook/approvalmax (x-am-signature)
    API->>API: verify_approvalmax_signature()
    API-->>AM: 200 OK (Enqueued BackgroundTask)

    API->>WF: process_webhook(payload)
    WF->>DB: Record WebhookEventRecord (idempotency check)
    WF->>AM: get_request_details() + download_attachment()
    WF->>Drive: create_or_get_folder() + upload_file(Combined.pdf)
    WF->>Rev: review_bill(bill_data, attachment_paths)
    Rev-->>WF: PASS / FLAG / REJECT + extracted URA ref
    WF->>Sheets: append_bill_row(Sheet1) + sort_bills_sheet_by_date()
    WF->>DB: Upsert BillRecord + mark webhook processed

    Note over AM,DB: Later: Bill Approved in ApprovalMax
    AM->>API: POST /webhook/approvalmax (EventType: Approved)
    API-->>AM: 200 OK
    API->>WF: handle_bill_approved()
    WF->>AM: get_request_details()
    WF->>Drive: Optional append Audit Report PDF in-place
    WF->>Recon: reconcile_approved_bill_to_tracker()
    Recon->>Sheets: Update Payment Tracker approval date & read official FDN
    WF->>Sheets: update_bill_row_by_request_id(Sheet1)
    WF->>DB: Update BillRecord status = Approved
```

### 3.2 Nylas Fiscal Email Ingestion & Two-Way Reconciliation

```mermaid
sequenceDiagram
    autonumber
    participant Nylas as Nylas v3
    participant API as app/api/webhooks.py
    participant EWF as FiscalEmailWorkflow
    participant Ext as FiscalInvoiceExtractor
    participant Recon as ReconciliationWorkflow
    participant Sheets as GoogleSheetsClient
    participant DB as SQLAlchemy DB

    Nylas->>API: POST /webhook/nylas (x-nylas-signature)
    API->>API: verify_nylas_signature()
    API-->>Nylas: 200 OK (Enqueued BackgroundTask)

    API->>EWF: process_webhook(payload)
    EWF->>DB: Record WebhookEventRecord
    EWF->>Nylas: get_message_details()
    EWF->>EWF: has_fiscal_document_indicator()
    EWF->>Nylas: download_attachment()
    EWF->>Ext: extract(pdf_path) via OpenRouter / Regex fallback
    Ext-->>EWF: ExtractedInvoiceSchema (FDN, Trade Name, Gross Amount, Date)
    EWF->>Recon: reconcile_fiscal_invoice_to_tracker()
    Recon->>Sheets: find_bill_by_ura_or_doc(Sheet1)
    Recon->>Sheets: Backfill official URA FDN on Sheet1 (if matched)
    Recon->>Sheets: Upsert Payment Tracker row
    Recon->>DB: Upsert FiscalInvoiceRecord
```

---

## 4. Persistence & Data Model

```mermaid
erDiagram
    BILLS {
        int id PK
        string request_id UK
        string company_id
        string request_type
        string request_status
        string document_number
        string ura_number
        string vendor_name
        float total_amount
        string ai_decision
        boolean amount_match
        boolean requires_director_approval
        string policy_version
        string drive_folder_id
        string drive_file_id
    }
    FISCAL_INVOICES {
        int id PK
        string fiscal_document_number
        string nylas_message_id
        string trade_name
        float gross_amount
        string invoice_date
        string matched_bill_request_id
        string date_approved_by_finance
    }
    WEBHOOK_EVENTS {
        int id PK
        string source
        string idempotency_key UK
        string event_type
        string entity_id
        string status
        datetime processed_at
    }
    OAUTH_TOKENS {
        int id PK
        string provider UK
        string access_token
        string refresh_token
        float expires_at
    }

    BILLS ||--o{ FISCAL_INVOICES : "reconciles via request_id / ura_number"
```

- **Default Local Store**: SQLite (`educate_finance.db`), configurable via `DATABASE_URL` to PostgreSQL in cloud deployments without code changes.
- **Operational Finance Views**: Synchronized to Google Sheets (`Sheet1` and `Payment Tracker`) via Sheetson v2 + native Google Sheets API v4 sorting.
- **Document Archive**: Consolidated compliance PDFs stored in Google Drive under `GOOGLE_DRIVE_FOLDER_ID`.
