# Experience Educate! Finance & Compliance Automation

A domain-layered FastAPI service automating accounts payable compliance, document bundling, and two-way URA fiscal e-invoice reconciliation for **Educate! Uganda** across **ApprovalMax**, **Nylas**, **OpenRouter**, **Google Drive**, and **Google Sheets**.

---

## Repository Layout

```text
app/
  api/            # FastAPI routes (webhooks, auth, health) — thin controllers only
  workflows/      # Business orchestration (bill_lifecycle.py, fiscal_email.py, reconciliation.py)
  integrations/   # Pure API clients (approvalmax.py, nylas.py, google_drive.py, google_sheets.py, openrouter.py)
  compliance/     # Deterministic rules + AI reviewer + versioned YAML policy loader
  models/         # SQLAlchemy DB models & Pydantic schemas (bills, invoices, webhook_events, oauth_tokens)
  core/           # Settings (pydantic-settings), structured logging, Sentry init, HMAC & PDF utilities
config/
  compliance/     # Immutable versioned compliance policies (uganda_v1.yaml, ...)
scripts/          # Dev/ops CLIs (run_local.py, manage_webhook.py, get_google_token.py, sort_sheet1.gs)
docs/             # PRD.md, ARCHITECTURE.md, RUNBOOK.md
tests/            # Unit + golden-fixture tests for compliance rules & webhook flows
```

---

## Quick Start

### 1. Install Dependencies
```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
```

### 2. Configure `.env` & OAuth Credentials
Configure `.env` (see [docs/RUNBOOK.md](docs/RUNBOOK.md) for the full variable reference), then optional OAuth helpers:
```bash
# Generate Google Drive + Sheets OAuth token.json
python scripts/get_google_token.py
```

### 3. Run the Server
```bash
# Local dev with Cloudflare Quick Tunnel + automatic Nylas webhook sync
python scripts/run_local.py

# Or run FastAPI directly
uvicorn app.main:app --host 0.0.0.0 --port 8000 --reload
```

### 4. Run Tests
```bash
python -m unittest discover -s tests -v
```

---

## HTTP Endpoints

| Method | Path | Description |
| :--- | :--- | :--- |
| `GET` | `/` , `/health` | Service health, version, and environment status |
| `GET` | `/auth/approvalmax` | Initiates ApprovalMax OAuth2 authorization flow |
| `GET` | `/callback` | Handles ApprovalMax OAuth2 callback and persists tokens |
| `POST` | `/webhook/approvalmax` | Verifies `x-am-signature` and processes ApprovalMax bill lifecycle events |
| `GET` | `/webhook/nylas` | Responds to Nylas webhook verification challenges |
| `POST` | `/webhook/nylas` | Verifies `x-nylas-signature` and processes incoming URA fiscal emails |

---

## Documentation

- **Product Requirements**: [docs/PRD.md](docs/PRD.md)
- **System Architecture**: [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md)
- **Operations & Developer Runbook**: [docs/RUNBOOK.md](docs/RUNBOOK.md)
