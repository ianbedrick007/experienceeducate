# Experience Educate Webhook Server

A FastAPI application that automates fiscal document and bill approval workflows by integrating **Nylas** (email webhooks), **ApprovalMax** (bill approval webhooks & OAuth), **OpenRouter** (AI extraction and review), **Google Drive** (document storage), and **Sheetson** (spreadsheet logging).

---

## Prerequisites

- **Python 3.10+**
- **Virtual environment** (`.venv` recommended)
- **Cloudflare Tunnel** (`cloudflared.exe` in the project root or on `PATH`) if running locally with `run_app.py` to expose webhooks publicly.
- Credentials/API keys for Nylas, ApprovalMax, OpenRouter, Google Drive, and Sheetson.

---

## 1. Installation

Create and activate a virtual environment, then install dependencies:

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

## 2. Configuration

### Environment Variables (`.env`)

Create a `.env` file in the project root with the following variables:

```env
# ApprovalMax
APPROVALMAX_CLIENT_ID=
APPROVALMAX_CLIENT_SECRET=
APPROVALMAX_REDIRECT_URI=
APPROVALMAX_WEBHOOK_KEY=
INITIAL_ACCESS_TOKEN=
INITIAL_REFRESH_TOKEN=

# Nylas
NYLAS_API_KEY=
NYLAS_API_URI=https://api.us.nylas.com
NYLAS_WEBHOOK_SECRET=

# OpenRouter (AI extraction & review)
OPENROUTER_API_KEY=
OPENROUTER_MODEL=

# Google Drive
GOOGLE_APPLICATION_CREDENTIALS=
GOOGLE_DRIVE_FOLDER_ID=

# Sheetson
SHEETSON_API_KEY=
SHEETSON_SPREADSHEET_ID=
SHEETSON_SHEET_NAME=
SHEETSON_PAYMENT_TRACKER_SHEET_NAME=
SHEETSON_BASE_URL=
```

### Google Drive OAuth Token (`token.json`)

If authenticating with Google Drive via OAuth:
1. Place your Google Cloud OAuth `client_secret.json` in the project root.
2. Run the token generator script and complete the browser login:
   ```bash
   python get_google_token.py
   ```
   This saves `token.json` in the root directory for automatic uploads.

### ApprovalMax OAuth

Once the server is running, visit `http://127.0.0.1:8000/auth/approvalmax` in your browser to authorize ApprovalMax. The `/callback` endpoint automatically exchanges the authorization code and updates `INITIAL_ACCESS_TOKEN` and `INITIAL_REFRESH_TOKEN` in `.env`.

---

## 3. Running the Application

### Option A: Local Development with Cloudflare Tunnel (Recommended)

`run_app.py` starts the FastAPI server on port `8000`, launches a `cloudflared.exe` quick tunnel, and automatically registers/updates the `/webhook/nylas` URL (and `NYLAS_WEBHOOK_SECRET`) with Nylas:

```bash
python run_app.py
```

Press `Ctrl+C` to stop both the server and the tunnel cleanly.

### Option B: Run FastAPI Server Directly

Start the server with auto-reload for development:
```bash
python main.py
```

Or run with `uvicorn` (as configured in `Procfile` for production/cloud deployment):
```bash
uvicorn main:app --host 0.0.0.0 --port 8000
```

Once running, verify the server is up by visiting:
- `http://127.0.0.1:8000/health`

---

## 4. Endpoints

| Method | Path | Description |
| :--- | :--- | :--- |
| `GET` | `/` / `/health` | Health check endpoint |
| `GET` | `/auth/approvalmax` | Starts the ApprovalMax OAuth2 flow |
| `GET` | `/callback` | Handles ApprovalMax OAuth2 callback and saves tokens |
| `POST` | `/webhook/approvalmax` | Receives and verifies ApprovalMax webhook events (`x-am-signature`) |
| `GET` | `/webhook/nylas` | Handles Nylas webhook verification challenge |
| `POST` | `/webhook/nylas` | Receives and verifies Nylas email events (`x-nylas-signature`) |

---

## 5. Utility Scripts & Tests

- **Manage Nylas webhooks manually:**
  ```bash
  # List registered webhooks
  python manage_webhook.py

  # Update webhook URL manually
  python manage_webhook.py https://your-public-url.example.com
  ```
- **Run unit tests:**
  ```bash
  python -m unittest discover tests
  ```
