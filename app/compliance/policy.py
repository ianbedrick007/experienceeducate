"""Versioned YAML compliance policy schema, natural-version discovery, and loader."""

from __future__ import annotations

import re
from functools import lru_cache
from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, Field, model_validator

from app.core.config import PROJECT_ROOT, get_settings

DEFAULT_POLICIES_DIR = PROJECT_ROOT / "config" / "compliance"

ViolationSeverity = Literal["FLAG", "FAIL"]
CheckOutcome = Literal["PASS", "FLAG", "FAIL", "N/A"]


class MandatoryFieldSpec(BaseModel):
    """Metadata source mapping for a required top-level bill field."""

    label: str
    source_keys: list[str] = Field(min_length=1)


class MandatoryFieldsRule(BaseModel):
    check_id: str = "CHK-01"
    enabled: bool = True
    label: str = "Mandatory Fields Populated"
    on_violation: ViolationSeverity = "FLAG"
    required_fields: dict[str, MandatoryFieldSpec] = Field(
        default_factory=lambda: {
            "vendor": MandatoryFieldSpec(
                label="Vendor", source_keys=["friendlyName", "vendorName", "name"]
            ),
            "total": MandatoryFieldSpec(label="Total Amount", source_keys=["total"]),
            "date": MandatoryFieldSpec(label="Bill Date", source_keys=["date", "createdAt"]),
            "description": MandatoryFieldSpec(
                label="Description/Memo", source_keys=["description", "memo"]
            ),
        }
    )
    prompt_guidance: str = (
        "Verify vendor, bill date, business class, category, description, and amount are populated."
    )


class UraEfrisRule(BaseModel):
    check_id: str = "CHK-02"
    llm_check_id: str = "C1"
    enabled: bool = True
    label: str = "URA E-Invoice / E-Receipt"
    on_missing_default: ViolationSeverity = "FLAG"
    on_vendor_payment_missing: ViolationSeverity = "FAIL"
    prompt_guidance: str = (
        "Mandatory for VENDOR PAYMENTS — payment cannot proceed without a valid URA EFRIS e-invoice or e-receipt."
    )


class AmountMatchRule(BaseModel):
    check_id: str = "CHK-03"
    llm_check_id: str = "C2"
    enabled: bool = True
    label: "str" = "Amount Match Verification"
    on_mismatch: ViolationSeverity = "FAIL"
    on_missing_bill_total: ViolationSeverity = "FAIL"
    on_unextracted_invoice_amount: ViolationSeverity = "FLAG"
    allow_net_of_wht: bool = True
    tolerances_by_currency: dict[str, float] = Field(
        default_factory=lambda: {"UGX": 2.0, "USD": 0.05}
    )
    prompt_guidance: str = (
        "Verify if the total amount in the attachment matches the bill total amount (exact gross or net of WHT)."
    )

    @model_validator(mode="after")
    def _normalize_currencies(self) -> AmountMatchRule:
        self.tolerances_by_currency = {
            k.strip().upper(): float(v) for k, v in self.tolerances_by_currency.items()
        }
        return self


class VendorConsistencyRule(BaseModel):
    check_id: str = "CHK-04"
    llm_check_id: str = "C4"
    enabled: bool = True
    label: str = "Vendor Name Consistency"
    on_violation: ViolationSeverity = "FLAG"
    prompt_guidance: str = (
        "Cross-check vendor name between URA receipt and bill metadata."
    )


class InvoiceRecencyRule(BaseModel):
    check_id: str = "CHK-05"
    enabled: bool = True
    label: str = "Invoice Recency"
    max_age_days: int = Field(default=30, ge=0)
    allow_future_dates: bool = False
    on_violation: ViolationSeverity = "FLAG"
    on_missing_or_unparsed: ViolationSeverity = "FLAG"
    prompt_guidance: str = "Check if invoice date is within the configured recency window."


class BusinessClassRule(BaseModel):
    check_id: str = "CHK-07"
    enabled: bool = True
    label: str = "Business Class Validation"
    allowed_classes: list[str] = Field(
        default_factory=lambda: ["EBA", "EXP", "SEE CHANGE", "OTHERS"]
    )
    source_keys: list[str] = Field(default_factory=lambda: ["businessClass", "class"])
    on_violation: ViolationSeverity = "FLAG"
    prompt_guidance: str = "Business class must match one of the permitted classes."


class WithholdingTaxRule(BaseModel):
    check_id: str = "CHK-08"
    llm_check_id: str = "C6"
    enabled: bool = True
    label: str = "Withholding Tax Verification"
    rate: float = Field(default=0.06, ge=0.0, le=1.0)
    on_violation: ViolationSeverity = "FAIL"
    prompt_guidance: str = "Verify Withholding Tax arithmetic where applicable."


class DirectorThresholdRule(BaseModel):
    check_id: str = "CHK-09"
    llm_check_id: str = "C5"
    enabled: bool = True
    label: str = "Director Approval Threshold"
    thresholds_by_currency: dict[str, float] = Field(
        default_factory=lambda: {"UGX": 2_000_000.0, "USD": 554.0}
    )
    on_threshold_met: ViolationSeverity = "FLAG"
    on_unknown_currency: ViolationSeverity = "FLAG"
    prompt_guidance: str = (
        "Flag bills meeting or exceeding the Director approval threshold for their currency."
    )

    @model_validator(mode="after")
    def _normalize_currencies(self) -> DirectorThresholdRule:
        self.thresholds_by_currency = {
            k.strip().upper(): float(v) for k, v in self.thresholds_by_currency.items()
        }
        return self


class DocumentationRule(BaseModel):
    """Transaction-category documentation requirement rule."""

    label: str
    ura_efris_mandatory: bool = False
    on_missing: CheckOutcome = "FAIL"
    required_documents: list[str] = Field(default_factory=list)
    notes: str = ""


class DocumentationCompletenessRule(BaseModel):
    check_id: str = "CHK-11"
    llm_check_id: str = "C3"
    enabled: bool = True
    label: str = "Required Documentation Completeness"
    on_violation: ViolationSeverity = "FAIL"
    prompt_guidance: str = (
        "Verify transaction-specific documentation requirements by expenditure category."
    )
    categories: dict[str, DocumentationRule] = Field(default_factory=dict)


class PolicyRulesConfig(BaseModel):
    """Container of all declarative compliance rules."""

    mandatory_fields: MandatoryFieldsRule = Field(default_factory=MandatoryFieldsRule)
    ura_efris: UraEfrisRule = Field(default_factory=UraEfrisRule)
    amount_match: AmountMatchRule = Field(default_factory=AmountMatchRule)
    vendor_consistency: VendorConsistencyRule = Field(default_factory=VendorConsistencyRule)
    invoice_recency: InvoiceRecencyRule = Field(default_factory=InvoiceRecencyRule)
    business_class: BusinessClassRule = Field(default_factory=BusinessClassRule)
    withholding_tax: WithholdingTaxRule = Field(default_factory=WithholdingTaxRule)
    director_threshold: DirectorThresholdRule = Field(default_factory=DirectorThresholdRule)
    documentation_completeness: DocumentationCompletenessRule = Field(
        default_factory=DocumentationCompletenessRule
    )


class DecisionRulesConfig(BaseModel):
    """High-level PASS / FLAG / REJECT descriptions rendered into the AI prompt."""

    pass_rule: str = Field(
        default="All enabled required documents are present, amounts match, and all compliance checks pass.",
        alias="pass",
    )
    flag: str = (
        "Minor or reviewable discrepancies (e.g., vendor name differs between individual and business name, "
        "invoice older than recency window with justification, or high-value bill requiring Director approval)."
    )
    reject: str = (
        "Any check resolves to FAIL (e.g., missing mandatory URA e-invoice/vendor documentation, "
        "or unapproved amount/WHT mismatch)."
    )

    model_config = {"populate_by_name": True}


class PolicyThresholds(BaseModel):
    """Convenience summary view over rule numeric thresholds."""

    director_approval_ugx: float = 2_000_000.0
    director_approval_usd_equiv: float = 554.0
    invoice_max_age_days: int = 30
    amount_match_tolerance: float = 2.0
    wht_rate: float = 0.06


class CompliancePolicy(BaseModel):
    """Complete versioned compliance policy specification loaded from config/compliance/."""

    policy_id: str = "educate_uganda"
    version: str = "uganda_v1"
    semantic_version: str = "1.0.0"
    effective_date: str = "2026-01-01"
    organization: str = "Educate! Uganda"
    base_currency: str = "UGX"
    rules: PolicyRulesConfig = Field(default_factory=PolicyRulesConfig)
    decision_rules: DecisionRulesConfig = Field(default_factory=DecisionRulesConfig)
    fiscal_email_patterns: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def _normalize_base_currency(self) -> CompliancePolicy:
        self.base_currency = (self.base_currency or "UGX").strip().upper()
        return self

    @property
    def currency(self) -> str:
        return self.base_currency

    @property
    def thresholds(self) -> PolicyThresholds:
        dt = self.rules.director_threshold.thresholds_by_currency
        tol = self.rules.amount_match.tolerances_by_currency
        return PolicyThresholds(
            director_approval_ugx=dt.get(self.base_currency, dt.get("UGX", 2_000_000.0)),
            director_approval_usd_equiv=dt.get("USD", 554.0),
            invoice_max_age_days=self.rules.invoice_recency.max_age_days,
            amount_match_tolerance=tol.get(self.base_currency, tol.get("UGX", 2.0)),
            wht_rate=self.rules.withholding_tax.rate,
        )

    @property
    def allowed_business_classes(self) -> list[str]:
        return self.rules.business_class.allowed_classes

    @property
    def mandatory_fields(self) -> list[str]:
        return list(self.rules.mandatory_fields.required_fields.keys())

    @property
    def documentation_requirements(self) -> dict[str, DocumentationRule]:
        return self.rules.documentation_completeness.categories


def _natural_version_key(stem: str) -> list[int | str]:
    """Natural sort key so 'uganda_v10' sorts higher than 'uganda_v2'."""
    return [int(tok) if tok.isdigit() else tok.lower() for tok in re.split(r"(\d+)", stem)]


def list_available_policy_versions(policies_dir: Path | None = None) -> list[str]:
    """Return all available policy version names sorted ascending by natural version order."""
    directory = policies_dir or Path(get_settings().COMPLIANCE_POLICY_DIR or DEFAULT_POLICIES_DIR)
    if not directory.exists():
        return []
    stems = [p.stem for p in directory.glob("*.yaml") if p.is_file()]
    return sorted(stems, key=_natural_version_key)


def resolve_active_policy_version(
    version: str | None = None,
    policies_dir: Path | None = None,
) -> str:
    """
    Resolve target policy version:
    1. Explicit `version` argument if passed
    2. `COMPLIANCE_POLICY_VERSION` environment / .env setting if non-empty
    3. Highest version discovered in `config/compliance/*.yaml`
    """
    explicit = (version or "").strip()
    if explicit:
        return explicit

    configured = (get_settings().COMPLIANCE_POLICY_VERSION or "").strip()
    if configured:
        return configured

    available = list_available_policy_versions(policies_dir=policies_dir)
    if not available:
        target_dir = policies_dir or Path(
            get_settings().COMPLIANCE_POLICY_DIR or DEFAULT_POLICIES_DIR
        )
        raise FileNotFoundError(f"No compliance policy YAML files found in {target_dir}")
    return available[-1]


@lru_cache(maxsize=16)
def _load_policy_file_cached(policy_path: str, mtime_ns: int) -> CompliancePolicy:
    del mtime_ns
    with open(policy_path, "r", encoding="utf-8") as handle:
        raw = yaml.safe_load(handle) or {}
    return CompliancePolicy.model_validate(raw)


def clear_policy_cache() -> None:
    """Clear in-memory parsed YAML cache."""
    _load_policy_file_cached.cache_clear()


def load_policy(
    version: str | None = None,
    policies_dir: str | Path | None = None,
) -> CompliancePolicy:
    """Load and validate a versioned compliance policy YAML from config/compliance/."""
    directory = (
        Path(policies_dir)
        if policies_dir is not None
        else Path(get_settings().COMPLIANCE_POLICY_DIR or DEFAULT_POLICIES_DIR)
    )
    target_version = resolve_active_policy_version(version=version, policies_dir=directory)
    yaml_path = directory / f"{target_version}.yaml"
    if not yaml_path.exists():
        raise FileNotFoundError(
            f"Compliance policy '{target_version}' not found at {yaml_path}"
        )
    stat = yaml_path.stat()
    return _load_policy_file_cached(str(yaml_path.resolve()), stat.st_mtime_ns)
