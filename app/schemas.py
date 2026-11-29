"""Request/response schemas."""
from __future__ import annotations

from typing import Optional

from pydantic import BaseModel, ConfigDict, Field


class ORMModel(BaseModel):
    # Allow constructing response models straight from SQLAlchemy objects.
    model_config = ConfigDict(from_attributes=True)


# ---------- channels ----------

class ChannelIn(BaseModel):
    name: str = Field(min_length=1, max_length=32)
    externally_occupied: bool = False


class ChannelUpdate(BaseModel):
    externally_occupied: bool


class ChannelOut(ORMModel):
    id: int
    name: str
    externally_occupied: bool


# ---------- mics ----------

class MicIn(BaseModel):
    name: str = Field(min_length=1, max_length=64)
    current_channel: Optional[str] = None
    target_channel: Optional[str] = None


class MicUpdate(BaseModel):
    name: Optional[str] = Field(default=None, min_length=1, max_length=64)
    current_channel: Optional[str] = None
    target_channel: Optional[str] = None


class MicOut(ORMModel):
    id: int
    name: str
    current_channel: Optional[str]
    target_channel: Optional[str]


class MicMove(BaseModel):
    """Sound engineer registers one real-world channel change."""
    to_channel: str = Field(min_length=1, max_length=32)


# ---------- forbidden groups ----------

class ForbiddenGroupIn(BaseModel):
    name: str = Field(default="", max_length=64)
    channels: list[str] = Field(min_length=1)


class ForbiddenGroupOut(BaseModel):
    id: int
    name: str
    channels: list[str]


# ---------- plans ----------

class PlanStepOut(BaseModel):
    step: int
    mic_id: int
    mic_name: str
    from_channel: Optional[str]
    to_channel: str


class PlanOut(BaseModel):
    plan_id: int
    state_version: int
    current_version: int
    stale: bool
    feasible: bool
    reason: Optional[str]
    steps: list[PlanStepOut]
    goal: Optional[list[Optional[str]]]


class StatusOut(BaseModel):
    state_version: int
    mic_count: int
    channel_count: int
    forbidden_group_count: int
    mics: list[MicOut]
    channels: list[ChannelOut]
    forbidden_groups: list[ForbiddenGroupOut]
