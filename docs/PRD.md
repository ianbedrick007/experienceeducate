# Product Requirements Document (PRD): Educate! Finance & Fiscal Compliance Automation

## 1. Overview & Problem Statement

Educate! Uganda processes high volumes of accounts payable bills, staff reimbursements, field expenditure requests, and vendor payments across QuickBooks Online, Standalone ApprovalMax workflows, and Uganda Revenue Authority (URA) EFRIS e-invoicing emails.

Prior to automation, finance officers had to manually:
1. Download multiple scattered bill attachments (quotations, POs, signed delivery notes, URA e-invoices, receipts) and assemble them into audit-ready folders.
2. Cross-check invoice totals against gross amounts and 6% Withholding Tax (WHT) net amounts, check 30-day URA invoice recency, verify UGX 2,000,000 Director approval routing, and check transaction-specific supporting documentation.
3. Monitor incoming vendor emails for URA Fiscal Document Numbers (FDNs), extract receipt details, and manually reconcile them against ApprovalMax bill approvals in the Payment Tracker spreadsheet.

**Experience Educate Webhook Server** automates this end-to-end compliance, document bundling, and two-way reconciliation lifecycle.

---

## 2. Target Users & Personas

| Persona | Role & Goals |
| :--- | :--- |
| **Requester / Field Coordinator** | Submits bills or expense claims in ApprovalMax; needs fast turnaround and clear feedback when mandatory documentation is missing. |
| **Finance Officer** | Reviews `Bill Reviews` (Bills Ledger) and `Payment Tracker`; relies on automated PASS / FLAG / REJECT compliance summaries and consolidated Google Drive PDF bundles. |
| **Finance Manager & Country Director** | Approves validated bills; Country Director reviews flagged high-value expenditures ($\ge$ UGX 2,000,000). |
| **Internal & External Auditors** | Inspects single-file Google Drive compliance bundles (`{DocumentNumber}_Combined.pdf` + appended ApprovalMax Audit Report) and URA EFRIS FDN traceability. |

---

## 3. Core Functional Capabilities

### 3.1 Automated Bill Submission & Document Bundling (`Submitted`)
- **Trigger**: ApprovalMax webhook event (`Submitted`, `Submitted for approval`, `SubmittedByRequester`, `WorkflowStarted`).
- **Google Drive Bundling**:
  - Creates an isolated, human-readable Google Drive subfolder: `{DocumentNumber} - {Vendor} - {ShortRequestId}`.
  - Downloads all PDF and image (`.png`, `.jpg`, `.webp`, `.tiff`) attachments, converts images to RGB PDF pages, merges them into `{DocumentNumber}_Combined.pdf`, and uploads the combined bundle to the bill folder.
- **Hybrid AI + Deterministic Compliance Review**:
  - Multimodal LLM (`OpenRouterClient`) extracts URA invoice entities (`vendor_name`, `invoice_amount`, `invoice_date`, `ura_reference`) and checks document completeness.
  - Deterministic Python rules (`app/compliance/rules.py`) enforce policy thresholds from `uganda_v1.yaml`.
- **Ledger Persistence**:
  - Inserts a complete record (bill metadata, requester profile, compliance status, per-check breakdown, and Google Drive folder/file links) into Google Sheets (`Bill Reviews`), sorts newest-first, persists to SQLAlchemy (`bills`), and writes a local CSV backup if enabled.

### 3.2 Bill Approval, Audit Trail Appending & Rejection (`Approved` / `Rejected`)
- **Trigger**: ApprovalMax decision webhook (`Approved`, `Decided`, `ApprovalDecisionMade`, `Rejected`, `ApprovalRejected`, `Cancelled`).
- **Audit Bundle Completion**: When an approved bill includes an ApprovalMax Audit Report PDF, appends the audit trail pages to the end of the existing `{DocumentNumber}_Combined.pdf` in Google Drive in-place (preserving share URLs).
- **Status Synchronization**: Updates `requestStatus`, `decisionDate`, and `events` on `Bill Reviews` and in the `bills` database table.

### 3.3 URA Fiscal Email Ingestion (`Nylas message.created`)
- **Trigger**: Nylas v3 webhook (`message.created` / `message.updated`).
- **Fiscal Keyword Filtering**: Scans subject, body, snippet, and attachment filenames against versioned policy regex patterns (`Fiscal Document Number`, `URA E-Invoice`, `Electronic Fiscal Receipt`, `FDN`, etc.).
- **Multimodal Extraction & Fallback**: Extracts `fiscal_document_number`, `trade_name`, `gross_amount`, and `invoice_date` via OpenRouter multimodal AI, falling back to deterministic regex over `pypdf` text if OpenRouter is unavailable.

### 3.4 Two-Way Cross-Sheet Reconciliation (`Bill Reviews` $\leftrightarrow$ `Payment Tracker`)
- **Email $\rightarrow$ Bill**: When a URA fiscal email arrives, searches `Bill Reviews` by URA number or document number, backfills the official FDN onto `Bill Reviews` if missing, pulls requester description and finance approval date, and upserts the row in `Payment Tracker`.
- **Approval $\rightarrow$ Tracker**: When a bill is approved in ApprovalMax, locates any matching invoice in `Payment Tracker`, updates `dateApprovedByFinance`, and backfills the official FDN onto `Bill Reviews`.

---

## 4. Educate! Uganda Compliance Policy (`uganda_v1`)

| Check ID | Rule | PASS Criteria | FLAG / FAIL Outcome |
| :--- | :--- | :--- | :--- |
| **CHK-01** | Mandatory Fields | Vendor, Total Amount, Bill Date, and Description present | `FLAG` listing missing fields |
| **CHK-02** | URA E-Invoice / E-Receipt | Valid URA EFRIS reference present (mandatory for vendor payments) | `FLAG` / `FAIL` if missing on vendor payment |
| **CHK-03** | Amount Match (Gross or 6% WHT Net) | Bill total matches extracted invoice gross OR `Gross * (1 - 0.06)` within $\pm$ 2.0 UGX | `FAIL` (`REJECT`) on mismatch; `FLAG` if no amount extracted |
| **CHK-04** | Vendor Name Consistency | Bill vendor matches URA trade name | `FLAG` if individual vs. business trade name differs |
| **CHK-05** | Invoice Recency ($\le$ 30 Days) | `0 <= (reference_date - invoice_date).days <= 30` | `FLAG` if $> 30$ days old or future-dated |
| **CHK-07** | Business Class | One of `EBA`, `EXP`, `SEE CHANGE`, `OTHERS` | `FLAG` if unrecognized |
| **CHK-08** | Withholding Tax Arithmetic | Applied WHT equals $6\%$ of gross within $\pm$ 2.0 UGX | `FAIL` (`REJECT`) on arithmetic error |
| **CHK-09** | Director Approval Threshold | Bill total $<$ UGX 2,000,000 (~USD 554) | `FLAG` (`requires_director_approval = true`) when $\ge$ UGX 2,000,000 |
| **CHK-11** | Transaction Documentation | Required supporting docs present per category (PO, signed delivery note, attendance list, biometric/travel permit, cash receiver form) | `FAIL` (`REJECT`) if mandatory vendor docs missing |

**Overall Decision Precedence**:
1. Any check `FAIL` $\rightarrow$ **`REJECT`**
2. Any check `FLAG` or `requires_director_approval == true` $\rightarrow$ **`FLAG`**
3. All applicable checks `PASS` $\rightarrow$ **`PASS`**

---

## 5. Non-Functional Requirements

- **Fast Webhook Acknowledgement**: Webhook endpoints must verify HMAC signatures and return HTTP `200` within `< 500ms`, delegating heavy I/O (downloads, PDF merging, AI calls, Sheets sync) to background tasks.
- **Security**: Mandatory constant-time HMAC-SHA256 verification on `/webhook/approvalmax` (`x-am-signature`) and `/webhook/nylas` (`x-nylas-signature`), redacted auth headers in Sentry telemetry, and zero secrets committed to source control.
- **Idempotency**: Duplicate webhook deliveries must be detected via `webhook_events.idempotency_key` and safely skipped.
- **Graceful Degradation**: Missing or unreachable `OPENROUTER_API_KEY` must degrade cleanly to deterministic policy checks and regex PDF extraction rather than dropping bills or invoices.
