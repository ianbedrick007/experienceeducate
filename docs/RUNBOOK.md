# Operations & Developer Runbook

## 1. Environment Setup

### Windows (PowerShell)
```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
```

### macOS / Linux
```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

---

## 2. Environment Variables (`.env`)

Create `.env` in the repository root:

| Variable | Required | Default | Purpose |
| :--- | :--- | :--- | :--- |
| `APP_ENV` | No | `development` | Runtime environment (`development`, `staging`, `production`) |
| `LOG_LEVEL` | No | `INFO` | Logging verbosity (`DEBUG`, `INFO`, `WARNING`, `ERROR`) |
| `LOG_JSON` | No | `false` | Emit structured JSON logs (`true` recommended in production) |
| `DATABASE_URL` | No | `sqlite:///.../educate_finance.db` | SQLAlchemy database URL (SQLite or PostgreSQL) |
| `SENTRY_DSN` | No | *(empty)* | Enables Sentry error & trace reporting when set |
| `COMPLIANCE_POLICY_VERSION` | No | *(auto: highest in `config/compliance/`)* | Pins a specific YAML policy version (e.g., `uganda_v1`) |
| `APPROVALMAX_CLIENT_ID` | Yes | — | ApprovalMax OAuth2 Client ID |
| `APPROVALMAX_CLIENT_SECRET` | Yes | — | ApprovalMax OAuth2 Client Secret |
| `APPROVALMAX_REDIRECT_URI` | Yes | — | Registered callback URL (`https://<host>/callback`) |
| `APPROVALMAX_WEBHOOK_KEY` | Yes | — | ApprovalMax webhook signing secret (Base64 or UTF-8) |
| `INITIAL_ACCESS_TOKEN` | Auto | — | Seeded/updated automatically via `/callback` & token refresh |
| `INITIAL_REFRESH_TOKEN` | Auto | — | Seeded/updated automatically via `/callback` & token refresh |
| `NYLAS_API_KEY` | Yes | — | Nylas v3 API key |
| `NYLAS_API_URI` | No | `https://api.us.nylas.com` | Nylas regional API base URI |
| `NYLAS_WEBHOOK_SECRET` | Auto/Yes | — | Nylas HMAC webhook secret (auto-saved by `manage_webhook.py`) |
| `OPENROUTER_API_KEY` | Recommended | — | OpenRouter API key for multimodal compliance & extraction |
| `OPENROUTER_MODEL` | No | `google/gemini-3.7-flash` | Multimodal model identifier on OpenRouter |
| `GOOGLE_DRIVE_FOLDER_ID` | Yes | — | Parent Google Drive folder ID for bill subfolders |
| `GOOGLE_SPREADSHEET_ID` | Yes | — | Target Google Spreadsheet ID for Google Sheets API v4 |
| `GOOGLE_BILLS_SHEET_NAME` | No | `Bill Reviews` | Bills ledger tab name |
| `GOOGLE_PAYMENT_TRACKER_SHEET_NAME` | No | `Payment Tracker` | URA fiscal invoice payment tracker tab name |
| `GOOGLE_APPLICATION_CREDENTIALS` | Conditional | `credentials.json` | Service account file path or inline JSON (if not using `token.json`) |

---

## 3. OAuth Bootstrap Procedures

### 3.1 Google Drive & Google Sheets (`token.json`)
If using personal/workspace user OAuth credentials instead of a Service Account:
1. Download OAuth 2.0 Desktop Client credentials from Google Cloud Console and save as `client_secret.json` in the project root.
2. Run:
   ```bash
   python scripts/get_google_token.py
   ```
3. Complete the browser consent flow. A refreshable `token.json` covering both `drive` and `spreadsheets` scopes is written to the project root.

### 3.2 ApprovalMax OAuth2
1. Start the server (`python scripts/run_local.py --no-tunnel` or via tunnel).
2. Open `http://127.0.0.1:8000/auth/approvalmax` in a browser and grant access.
3. ApprovalMax redirects to `/callback`, which exchanges the authorization code and persists tokens to SQLAlchemy (`oauth_tokens`), in-memory cache, and `.env`.

---

## 4. Running & Deploying the Service

### Local Development with Cloudflare Quick Tunnel
Starts `uvicorn app.main:app`, launches `cloudflared`, and automatically updates the Nylas `/webhook/nylas` destination:
```bash
python scripts/run_local.py
```

### Direct FastAPI Server (No Tunnel)
```bash
uvicorn app.main:app --host 0.0.0.0 --port 8000 --reload
```

### Production (`Procfile`)
```bash
uvicorn app.main:app --host 0.0.0.0 --port ${PORT:-8000}
```

Verify service readiness:
```bash
curl http://127.0.0.1:8000/health
```

---

## 5. Webhook Operations & Testing

### Manage Nylas Webhooks
```bash
# List active Nylas webhooks
python scripts/manage_webhook.py

# Point Nylas webhook at a new public domain or tunnel URL
python scripts/manage_webhook.py https://your-public-domain.example.com
```

### Simulate Signed Webhooks Against a Local Server
```bash
python scripts/manage_webhook.py --simulate approvalmax --target http://127.0.0.1:8000
python scripts/manage_webhook.py --simulate nylas --target http://127.0.0.1:8000
```

### Run Automated Unit & Golden-Fixture Tests
```bash
python -m unittest discover -s tests -v
```

---

## 6. Updating Compliance Policies

Declarative compliance thresholds, per-rule `enabled` / `on_violation` severities, multi-currency limits, and transaction documentation checklists live in `config/compliance/`:
1. Treat released policy files as immutable. Copy `config/compliance/uganda_v1.yaml` to `config/compliance/uganda_v2.yaml`.
2. Update rule blocks (e.g., `director_threshold.thresholds_by_currency`, `withholding_tax.rate`, `invoice_recency.max_age_days`, `on_violation: FLAG | FAIL`, `documentation_completeness.categories`) and increment `version: "uganda_v2"` and `semantic_version`.
3. Add golden-fixture regression tests in `tests/test_compliance_rules.py`.
4. Set `COMPLIANCE_POLICY_VERSION=uganda_v2` in `.env` (or leave unset to automatically resolve to the highest version in `config/compliance/`) and restart the server. Every reviewed bill records its `policy_version` in `bills.policy_version` in the database for historical auditing.

---

## 7. Troubleshooting Playbook

| Symptom | Root Cause | Resolution |
| :--- | :--- | :--- |
| **`401 Invalid signature` on `/webhook/approvalmax`** | `APPROVALMAX_WEBHOOK_KEY` mismatch or trailing whitespace | Copy the exact signing key from ApprovalMax webhook settings into `.env` (`verify_approvalmax_signature` supports both Base64 and plain UTF-8 keys). |
| **`401 Invalid signature` on `/webhook/nylas`** | Tunnel URL rotated without updating `NYLAS_WEBHOOK_SECRET` | Re-run `python scripts/manage_webhook.py <public_url>` or restart `python scripts/run_local.py` to re-sync secret. |
| **`RuntimeError: ApprovalMax token refresh failed`** | Refresh token revoked or expired after inactivity | Visit `/auth/approvalmax` in a browser to complete a fresh OAuth handshake. |
| **`AI Review Skipped` / Regex fallback used** | `OPENROUTER_API_KEY` unset or OpenRouter rate-limited | Verify `OPENROUTER_API_KEY` and quota; bills/invoices remain logged with `FLAG` / regex extraction so no events are lost. |
| **Google Sheets row update logs `No 'Bill Reviews' row found`** | `Approved` event arrived for a bill created prior to webhook onboarding or tab name mismatch | Verify `GOOGLE_BILLS_SHEET_NAME` matches exact tab title (`Bill Reviews`) and `requestId` column header exists in Row 1. |
