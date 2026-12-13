"""FastAPI dependency providers for settings, clients, and workflows."""

from __future__ import annotations

from fastapi import Depends

from app.core.config import Settings, get_settings
from app.integrations.approvalmax import ApprovalMaxClient
from app.workflows.bill_lifecycle import BillLifecycleWorkflow
from app.workflows.fiscal_email import FiscalEmailWorkflow


def get_app_settings() -> Settings:
    """Resolve current application Settings."""
    return get_settings()


def get_approvalmax_client(
    settings: Settings = Depends(get_app_settings),
) -> ApprovalMaxClient:
    """Provide a configured ApprovalMaxClient instance."""
    return ApprovalMaxClient(settings)


def get_bill_lifecycle_workflow(
    settings: Settings = Depends(get_app_settings),
) -> BillLifecycleWorkflow:
    """Provide a configured BillLifecycleWorkflow instance."""
    return BillLifecycleWorkflow(settings)


def get_fiscal_email_workflow(
    settings: Settings = Depends(get_app_settings),
) -> FiscalEmailWorkflow:
    """Provide a configured FiscalEmailWorkflow instance."""
    return FiscalEmailWorkflow(settings)
