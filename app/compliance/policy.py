"""Versioned YAML compliance policy schema and loader."""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path

import yaml
from pydantic import BaseModel, Field

from app.core.config import get_settings

POLICIES_DIR = Path(__file__).resolve().parent / "policies"


class PolicyThresholds(BaseModel):
    """Numeric thresholds governing compliance rules."""

    director_approval_ugx: float = 2_000_000.0
    director_approval_usd_equiv: float = 554.0
    invoice_max_age_days: int = 30
    amount_match_tolerance: float = 2.0
    wht_rate: float = 0.06


class DocumentationRule(BaseModel):
    """Transaction-category documentation requirement rule."""

    label: str
    ura_efris_mandatory: bool = False
    required_documents: list[str] = Field(default_factory=list)
    notes: str = ""


class CompliancePolicy(BaseModel):
    """Complete versioned compliance policy specification."""

    policy_id: str = "educate_uganda"
    version: str = "uganda_v1"
    semantic_version: str = "1.0.0"
    effective_date: str = "2026-01-01"
    organization: str = "Educate! Uganda"
    currency: str = "UGX"
    thresholds: PolicyThresholds = Field(default_factory=PolicyThresholds)
    allowed_business_classes: list[str] = Field(
        default_factory=lambda: ["EBA", "EXP", "SEE CHANGE", "OTHERS"]
    )
    mandatory_fields: list[str] = Field(
        default_factory=lambda: ["vendor", "total", "date", "description"]
    )
    documentation_requirements: dict[str, DocumentationRule] = Field(default_factory=dict)
    fiscal_email_patterns: list[str] = Field(default_factory=list)


@lru_cache(maxsize=8)
def _load_policy_cached(policy_path: str) -> CompliancePolicy:
    with open(policy_path, "r", encoding="utf-8") as handle:
        raw = yaml.safe_load(handle) or {}
    return CompliancePolicy.model_validate(raw)


def load_policy(version: str | None = None) -> CompliancePolicy:
    """Load and validate a versioned compliance policy from app/compliance/policies/."""
    target_version = (version or get_settings().COMPLIANCE_POLICY_VERSION or "uganda_v1").strip()
    yaml_path = POLICIES_DIR / f"{target_version}.yaml"
    if not yaml_path.exists():
        raise FileNotFoundError(
            f"Compliance policy '{target_version}' not found at {yaml_path}"
        )
    return _load_policy_cached(str(yaml_path))
