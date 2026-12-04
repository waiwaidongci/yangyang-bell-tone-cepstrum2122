"""Request shapes for the style-label issuance workflow.

The HTTP layer accepts the canonical snake_case fields and a small set of
domain aliases; the service normalizes raw dicts as well so callers can use
either the documented names or the warehouse vocabulary.
"""
from typing import Any
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field


class LabelParametersInput(BaseModel):
    model_config = ConfigDict(extra="allow", strict=False)

    cepstral_terms: int = Field(default=6, ge=3, le=10)
    candidate_distance: float = Field(default=0.6, ge=0.0, le=5.0)
    candidate_margin: float | None = Field(default=None, ge=0.0, le=2.0)


class LabelBoxCreate(BaseModel):
    model_config = ConfigDict(extra="allow", str_strip_whitespace=True)

    name: str | None = Field(default=None, min_length=1, max_length=120)
    dataset_id: UUID | None = None
    inventory: Any = None
    parameters: LabelParametersInput | dict[str, Any] | None = None
    bell_ids: list[str] | None = None
    rows: list[dict[str, Any]] | None = None
    observations: list[dict[str, Any]] | None = None
    candidates: dict[str, list[str]] | None = None
    distances: dict[str, dict[str, float | None]] | None = None
    auto_issue: bool = False
    request_key: str | None = Field(default=None, max_length=96)


class ClaimInput(BaseModel):
    model_config = ConfigDict(extra="allow", str_strip_whitespace=True)

    box_id: UUID | None = None
    bell_id: str | None = Field(default=None, max_length=48)
    style: str | None = Field(default=None, max_length=32)
    request_key: str | None = Field(default=None, max_length=96)
    idempotency_key: str | None = Field(default=None, max_length=96)
    claim_key: str | None = Field(default=None, max_length=96)


class ReceiptInput(BaseModel):
    model_config = ConfigDict(extra="allow", str_strip_whitespace=True)

    box_id: UUID | None = None
    label_id: UUID | None = None
    label_code: str | None = Field(default=None, max_length=64)
    code: str | None = Field(default=None, max_length=64)
    receipt_no: str | None = Field(default=None, max_length=96)
    bell_id: str | None = Field(default=None, max_length=48)
    style: str | None = Field(default=None, max_length=32)
    note: str | None = Field(default=None, max_length=600)
    payload: dict[str, Any] | None = None


class InventoryCorrectionInput(BaseModel):
    model_config = ConfigDict(extra="allow", str_strip_whitespace=True)

    box_id: UUID | None = None
    counts: Any = None
    inventory: Any = None
    quotas: Any = None
    reason: str | None = Field(default=None, max_length=600)
    request_key: str | None = Field(default=None, max_length=96)
    idempotency_key: str | None = Field(default=None, max_length=96)
    correction_key: str | None = Field(default=None, max_length=96)


class IssueInput(BaseModel):
    model_config = ConfigDict(extra="allow", str_strip_whitespace=True)

    bell_ids: list[str] | None = None
    request_key: str | None = Field(default=None, max_length=96)
