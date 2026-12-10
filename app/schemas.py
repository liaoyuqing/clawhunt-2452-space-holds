"""Request and response schemas (also the source of the published OpenAPI document)."""
from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

HoldStatus = Literal["active", "released", "expired", "converted"]


class HoldCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    lead_id: uuid.UUID = Field(description="Lead of the caller (ownership is verified)")
    unit_id: uuid.UUID = Field(description="Space unit: a workstation area or a whole office")
    workstation_ids: list[uuid.UUID] = Field(
        default_factory=list, max_length=50,
        description="Required (1..n) for a workstation area, must be empty for a whole office")
    hold_days: int = Field(ge=1, le=7, description="Hold length in days, 1..7")


class HoldRelease(BaseModel):
    model_config = ConfigDict(extra="forbid")

    reason: str = Field(min_length=2, max_length=200, description="Release reason, mandatory")


class HoldExtend(BaseModel):
    model_config = ConfigDict(extra="forbid")

    extend_days: int = Field(ge=1, le=7, description="Extension in days, 1..7, one extension per hold")


class SignContract(BaseModel):
    model_config = ConfigDict(extra="forbid")

    contract_ref: str = Field(min_length=1, max_length=64, description="Contract number that converted the hold")
    lead_id: uuid.UUID | None = Field(default=None, description="Optional lead of the signed contract")


class HoldOut(BaseModel):
    id: uuid.UUID
    org_id: uuid.UUID
    site_id: uuid.UUID
    lead_id: uuid.UUID
    advisor_id: uuid.UUID
    unit_id: uuid.UUID
    kind: Literal["workstation", "office"]
    workstation_ids: list[uuid.UUID]
    status: HoldStatus
    hold_days: int
    extension_days: int
    can_extend: bool
    source: str
    source_ref: uuid.UUID | None
    start_at: datetime
    expires_at: datetime
    released_at: datetime | None = None
    release_reason: str | None = None
    lock_version: int
    created_at: datetime
    updated_at: datetime


class HoldActions(BaseModel):
    hold: HoldOut


class HoldList(BaseModel):
    items: list[HoldOut]
    total: int


class ConvertOut(BaseModel):
    hold: HoldOut
    already_converted: bool


class ConflictItem(BaseModel):
    reason: Literal["lease", "hold"]
    workstation_id: uuid.UUID | None
    ref_id: uuid.UUID
    window: list[str] = Field(default_factory=list)


class QuoteApprovedData(BaseModel):
    model_config = ConfigDict(extra="allow")

    quote_id: uuid.UUID
    unit_id: uuid.UUID
    lead_id: uuid.UUID
    advisor_id: uuid.UUID
    valid_until: datetime = Field(description="The hold expires exactly at the quotation validity end")
    workstation_ids: list[uuid.UUID] = Field(default_factory=list)


class EventIn(BaseModel):
    model_config = ConfigDict(extra="allow")

    event_id: uuid.UUID = Field(description="Idempotency key of the event")
    event_type: str
    occurred_at: datetime | None = None
    data: QuoteApprovedData


class EventOut(BaseModel):
    event_id: uuid.UUID
    duplicate: bool
    status: Literal["created", "skipped", "replayed"]
    hold_id: uuid.UUID | None = None
    notified_user_id: uuid.UUID | None = None
    notification_template: str | None = None
    notification_id: uuid.UUID | None = None
    reason: str | None = None


class ExpireRunRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    limit: int | None = Field(default=None, ge=1, le=1000, description="Max holds per tick")


class ExpiredItem(BaseModel):
    hold_id: uuid.UUID
    advisor_id: uuid.UUID
    expires_at: datetime
    notification_id: uuid.UUID | None = None


class ExpireRunOut(BaseModel):
    ran_at: datetime
    scanned: int
    expired: int
    items: list[ExpiredItem]


class ErrorDetail(BaseModel):
    code: str
    message: str
    details: dict[str, Any] = Field(default_factory=dict)


class ErrorEnvelope(BaseModel):
    error: ErrorDetail
