"""Inbound webhook routes (ApprovalMax & Nylas) — thin controllers only."""

from __future__ import annotations

from fastapi import APIRouter, BackgroundTasks, Depends, Header, HTTPException, Query, Request, Response

from app.api.dependencies import (
    get_app_settings,
    get_bill_lifecycle_workflow,
    get_fiscal_email_workflow,
)
from app.core.config import Settings
from app.core.logging import get_logger
from app.core.security import verify_approvalmax_signature, verify_nylas_signature
from app.models.webhook_events import WebhookAckResponse
from app.workflows.bill_lifecycle import BillLifecycleWorkflow
from app.workflows.fiscal_email import FiscalEmailWorkflow

logger = get_logger("api.webhooks")

router = APIRouter(prefix="/webhook", tags=["webhooks"])


@router.post("/approvalmax", response_model=WebhookAckResponse)
async def handle_approvalmax_webhook(
    request: Request,
    background_tasks: BackgroundTasks,
    x_am_signature: str | None = Header(default=None),
    settings: Settings = Depends(get_app_settings),
    workflow: BillLifecycleWorkflow = Depends(get_bill_lifecycle_workflow),
) -> WebhookAckResponse:
    """Verify ApprovalMax HMAC signature and enqueue asynchronous bill lifecycle processing."""
    if not x_am_signature:
        logger.error("Rejected ApprovalMax webhook: missing x-am-signature header.")
        raise HTTPException(status_code=401, detail="Missing signature header")

    webhook_key = (settings.APPROVALMAX_WEBHOOK_KEY or "").strip()
    if not webhook_key:
        logger.error("APPROVALMAX_WEBHOOK_KEY is not configured on the server.")
        raise HTTPException(
            status_code=500, detail="ApprovalMax webhook key not configured on server"
        )

    raw_payload = await request.body()
    if not verify_approvalmax_signature(raw_payload, x_am_signature, webhook_key):
        logger.error("Rejected ApprovalMax webhook: invalid x-am-signature.")
        raise HTTPException(status_code=401, detail="Invalid signature")

    payload = await request.json()
    background_tasks.add_task(workflow.process_webhook, payload)
    return WebhookAckResponse(status="received", message="Processing in background")


@router.get("/nylas")
async def nylas_webhook_challenge(
    request: Request,
    challenge: str | None = Query(default=None, description="Nylas verification challenge"),
) -> Response:
    """Respond with plain-text verification challenge required during Nylas webhook registration."""
    challenge_val = (
        challenge
        or request.query_params.get("challenge")
        or request.query_params.get("Challenge")
    )
    if challenge_val:
        return Response(
            content=str(challenge_val).strip(),
            media_type="text/plain",
            status_code=200,
        )
    return Response(
        content="Nylas webhook endpoint active",
        media_type="text/plain",
        status_code=200,
    )


@router.post("/nylas", response_model=WebhookAckResponse)
async def handle_nylas_webhook(
    request: Request,
    background_tasks: BackgroundTasks,
    x_nylas_signature: str | None = Header(default=None),
    settings: Settings = Depends(get_app_settings),
    workflow: FiscalEmailWorkflow = Depends(get_fiscal_email_workflow),
) -> WebhookAckResponse:
    """Verify Nylas HMAC signature and enqueue asynchronous fiscal email processing."""
    raw_payload = await request.body()
    secret = (settings.NYLAS_WEBHOOK_SECRET or "").strip()

    if secret:
        if not x_nylas_signature:
            logger.error("Rejected Nylas webhook: missing x-nylas-signature header.")
            raise HTTPException(status_code=401, detail="Missing signature header")
        if not verify_nylas_signature(raw_payload, x_nylas_signature, secret):
            logger.error("Rejected Nylas webhook: invalid x-nylas-signature.")
            raise HTTPException(status_code=401, detail="Invalid signature")

    payload = await request.json()
    background_tasks.add_task(workflow.process_webhook, payload)
    return WebhookAckResponse(
        status="received",
        message="Processing Nylas email event in background",
    )
