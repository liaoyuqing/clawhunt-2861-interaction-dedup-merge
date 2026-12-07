"""Request/response models for the interaction API."""

from __future__ import annotations

import uuid
from datetime import date, datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, field_validator


class InteractionIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    company_id: uuid.UUID
    contact_id: uuid.UUID | None = None
    type: str = Field(min_length=1, max_length=32)
    occurred_at: datetime
    summary: str = Field(default="")
    duration_minutes: int | None = Field(default=None, ge=0)
    next_action: str | None = None
    next_action_due: date | None = None
    lead_id: uuid.UUID | None = None
    opportunity_id: uuid.UUID | None = None
    source: str | None = Field(default=None, max_length=32)
    site_id: uuid.UUID | None = None

    @field_validator("occurred_at")
    @classmethod
    def _require_tz(cls, value: datetime) -> datetime:
        if value.tzinfo is None:
            raise ValueError("occurred_at must carry a timezone offset")
        return value


class InteractionBatchIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    items: list[InteractionIn] = Field(min_length=1, max_length=200)


class InteractionOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    org_id: uuid.UUID
    company_id: uuid.UUID
    contact_id: uuid.UUID | None
    type: str
    occurred_at: datetime
    summary: str
    duration_minutes: int | None
    next_action: str | None
    next_action_due: date | None
    lead_id: uuid.UUID | None
    opportunity_id: uuid.UUID | None
    source: str | None
    merged_into_id: uuid.UUID | None
    deleted_at: datetime | None


class InteractionCreateOut(BaseModel):
    item: InteractionOut
    possible_duplicate_ids: list[uuid.UUID]


class InteractionBatchOut(BaseModel):
    items: list[InteractionCreateOut]
    created: int


class DuplicateMember(BaseModel):
    id: uuid.UUID
    occurred_at: datetime
    summary: str
    duration_minutes: int | None
    source: str | None
    contact_id: uuid.UUID | None
    type: str


class DuplicateGroup(BaseModel):
    company_id: uuid.UUID
    type: str
    contact_id: uuid.UUID | None
    member_ids: list[uuid.UUID]
    members: list[DuplicateMember]
    earliest: datetime
    latest: datetime
    span_seconds: float
    max_pairwise_similarity: float


class DuplicatesOut(BaseModel):
    company_id: uuid.UUID
    occurred_from: datetime
    occurred_to: datetime
    span_days: float
    window_minutes: int
    similarity_threshold: float
    groups: list[DuplicateGroup]
    scanned: int
    truncated: bool = False


class MergeIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    master_id: uuid.UUID
    duplicate_ids: list[uuid.UUID] = Field(min_length=1, max_length=10)
    confirm: bool
    reason: str | None = Field(default=None, max_length=200)

    @field_validator("confirm")
    @classmethod
    def _must_confirm(cls, value: bool) -> bool:
        if value is not True:
            raise ValueError("confirm must be true to merge")
        return value


class MergeOut(BaseModel):
    master: InteractionOut
    merged_ids: list[uuid.UUID]
    appended_ids: list[uuid.UUID]
    operation_id: uuid.UUID
    summary: str
    duration_minutes: int | None
    next_action: str | None
    next_action_due: date | None
    lead_id: uuid.UUID | None
    opportunity_id: uuid.UUID | None
    separator: str


class ErrorOut(BaseModel):
    code: str
    message: str
    detail: dict[str, Any] | None = None
