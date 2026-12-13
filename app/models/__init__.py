"""Domain database models and Pydantic schemas."""

from app.models.bills import (
    BillAttachmentSchema,
    BillReadSchema,
    BillRecord,
    SheetBillRowSchema,
)
from app.models.database import (
    Base,
    configure_database,
    get_db,
    get_engine,
    init_db,
    session_scope,
)
from app.models.invoices import (
    ExtractedInvoiceSchema,
    FiscalInvoiceReadSchema,
    FiscalInvoiceRecord,
    PaymentTrackerRowSchema,
)
from app.models.oauth_tokens import (
    OAuthCallbackResponse,
    OAuthTokenPayload,
    OAuthTokenRecord,
)
from app.models.webhook_events import (
    ApprovalMaxEventItem,
    ApprovalMaxWebhookPayload,
    NylasWebhookPayload,
    WebhookAckResponse,
    WebhookEventRecord,
)

__all__ = [
    "Base",
    "configure_database",
    "get_db",
    "get_engine",
    "init_db",
    "session_scope",
    "BillRecord",
    "BillAttachmentSchema",
    "SheetBillRowSchema",
    "BillReadSchema",
    "FiscalInvoiceRecord",
    "ExtractedInvoiceSchema",
    "PaymentTrackerRowSchema",
    "FiscalInvoiceReadSchema",
    "OAuthTokenRecord",
    "OAuthTokenPayload",
    "OAuthCallbackResponse",
    "WebhookEventRecord",
    "ApprovalMaxEventItem",
    "ApprovalMaxWebhookPayload",
    "NylasWebhookPayload",
    "WebhookAckResponse",
]
