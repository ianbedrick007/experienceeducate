"""OAuth2 authentication routes — thin controllers delegating to ApprovalMaxClient."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import RedirectResponse

from app.api.dependencies import get_approvalmax_client
from app.core.logging import get_logger
from app.integrations.approvalmax import ApprovalMaxClient
from app.models.oauth_tokens import OAuthCallbackResponse

logger = get_logger("api.auth")

router = APIRouter(tags=["auth"])


@router.get("/auth/approvalmax")
async def start_approvalmax_auth(
    state: str | None = Query(default=None, description="Optional OAuth2 CSRF state token"),
    client: ApprovalMaxClient = Depends(get_approvalmax_client),
) -> RedirectResponse:
    """Redirect user to ApprovalMax OAuth2 authorization consent screen."""
    return RedirectResponse(url=client.build_authorize_url(state=state))


@router.get("/callback", response_model=OAuthCallbackResponse, response_model_exclude_none=True)
async def approvalmax_oauth_callback(
    code: str | None = Query(default=None, description="One-time 5-minute authorization code"),
    state: str | None = Query(default=None, description="CSRF state token"),
    error: str | None = Query(default=None, description="OAuth error code if denied"),
    error_description: str | None = Query(default=None, description="OAuth error description"),
    client: ApprovalMaxClient = Depends(get_approvalmax_client),
) -> OAuthCallbackResponse:
    """Handle ApprovalMax OAuth2 redirect callback and persist exchanged tokens."""
    del state
    if error:
        logger.error(f"ApprovalMax OAuth authorization error: {error} - {error_description}")
        return OAuthCallbackResponse(
            status="error",
            error=error,
            error_description=error_description,
        )

    if not code:
        raise HTTPException(status_code=400, detail="Missing OAuth authorization code")

    try:
        tokens = client.exchange_authorization_code(code)
        access_preview = f"{tokens.access_token[:15]}..." if tokens.access_token else None
        refresh_preview = f"{tokens.refresh_token[:15]}..." if tokens.refresh_token else None
        return OAuthCallbackResponse(
            status="success",
            message="OAuth exchange successful! ApprovalMax is now authorized and connected.",
            access_token_preview=access_preview,
            refresh_token_preview=refresh_preview,
        )
    except RuntimeError as exc:
        logger.error(f"ApprovalMax OAuth token exchange failed: {exc}")
        return OAuthCallbackResponse(
            status="error",
            message=str(exc),
        )
