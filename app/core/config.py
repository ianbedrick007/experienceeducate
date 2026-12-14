"""Application configuration powered by pydantic-settings."""

from __future__ import annotations

from pathlib import Path
from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

PROJECT_ROOT = Path(__file__).resolve().parents[2]


class Settings(BaseSettings):
    """Typed, environment-driven application settings."""

    model_config = SettingsConfigDict(
        env_file=str(PROJECT_ROOT / ".env"),
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    # Application & Server
    APP_NAME: str = "Experience Educate Webhook Server"
    APP_ENV: str = "development"
    APP_VERSION: str = "2.0.0"
    HOST: str = "0.0.0.0"
    PORT: int = 8000
    LOG_LEVEL: str = "INFO"
    LOG_JSON: bool = False
    LOGS_DIR: str = str(PROJECT_ROOT / "logs")
    DOWNLOADS_DIR: str = str(PROJECT_ROOT / "downloads")
    BILLS_CSV_PATH: str = str(PROJECT_ROOT / "bills_log.csv")
    ENABLE_CSV_LOG: bool = True

    # Database
    DATABASE_URL: str = Field(
        default=f"sqlite:///{(PROJECT_ROOT / 'educate_finance.db').as_posix()}"
    )

    # Observability (Sentry)
    SENTRY_DSN: str = ""
    SENTRY_TRACES_SAMPLE_RATE: float = 0.1
    SENTRY_ENVIRONMENT: str | None = None

    # ApprovalMax OAuth & API
    APPROVALMAX_CLIENT_ID: str = ""
    APPROVALMAX_CLIENT_SECRET: str = ""
    APPROVALMAX_REDIRECT_URI: str = ""
    APPROVALMAX_WEBHOOK_KEY: str = ""
    APPROVALMAX_SCOPES: str = (
        "openid https://www.approvalmax.com/scopes/public_api offline_access"
    )
    APPROVALMAX_AUTHORIZE_URL: str = "https://identity.approvalmax.com/connect/authorize"
    APPROVALMAX_TOKEN_URL: str = "https://identity.approvalmax.com/connect/token"
    APPROVALMAX_API_BASE_URL: str = "https://public-api.approvalmax.com/api/v1"
    INITIAL_ACCESS_TOKEN: str = ""
    INITIAL_REFRESH_TOKEN: str = ""

    # Nylas Email & Webhooks
    NYLAS_API_KEY: str = ""
    NYLAS_API_URI: str = "https://api.us.nylas.com"
    NYLAS_WEBHOOK_SECRET: str = ""

    # OpenRouter Multimodal AI
    OPENROUTER_API_KEY: str = ""
    OPENROUTER_MODEL: str = "google/gemini-3.7-flash"
    OPENROUTER_BASE_URL: str = "https://openrouter.ai/api/v1"

    # Google Drive & Google Sheets Native API
    GOOGLE_APPLICATION_CREDENTIALS: str = "credentials.json"
    GOOGLE_TOKEN_FILE: str = str(PROJECT_ROOT / "token.json")
    GOOGLE_CLIENT_SECRET_FILE: str = str(PROJECT_ROOT / "client_secret.json")
    GOOGLE_DRIVE_FOLDER_ID: str = ""
    GOOGLE_SPREADSHEET_ID: str = ""
    GOOGLE_BILLS_SHEET_NAME: str = ""
    GOOGLE_PAYMENT_TRACKER_SHEET_NAME: str = ""

    # Legacy env fallbacks (optional, kept so existing .env files continue working)
    SHEETSON_SPREADSHEET_ID: str = ""
    SHEETSON_SHEET_NAME: str = ""
    SHEETSON_PAYMENT_TRACKER_SHEET_NAME: str = ""

    # Compliance Policy
    COMPLIANCE_POLICY_DIR: str = str(PROJECT_ROOT / "config" / "compliance")
    COMPLIANCE_POLICY_VERSION: str = ""

    @property
    def project_root(self) -> Path:
        return PROJECT_ROOT

    @property
    def env_file_path(self) -> Path:
        return PROJECT_ROOT / ".env"


def get_settings() -> Settings:
    """Return current Settings resolved from environment variables and .env."""
    return Settings()
