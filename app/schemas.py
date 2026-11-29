"""Request/response schemas."""
from __future__ import annotations

from datetime import datetime
from typing import Optional

from pydantic import BaseModel, ConfigDict, Field, field_validator

from .scan import POINTS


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


class PlanOptions(BaseModel):
    """Optional scan verification when issuing/reissuing a plan."""
    use_scan: bool = False


class ScanPointStatusOut(BaseModel):
    point: str
    label: str
    # missing | expired | signal | clear
    status: str
    valid: bool
    needs_rescan: bool
    external_signal: Optional[bool]
    sampled_at: Optional[datetime]
    received_at: Optional[datetime]
    age_seconds: Optional[float]


class ChannelScanStatusOut(BaseModel):
    channel: str
    externally_occupied: bool
    # No manual external-occupancy mark and both fresh readings are clear.
    enterable: bool
    scan_clear: bool
    signal_points: list[str]
    needs_rescan_points: list[str]
    block_reasons: list[str]
    points: list[ScanPointStatusOut]


class ChannelScanListOut(BaseModel):
    state_version: int
    as_of: datetime
    ttl_seconds: int
    channels: list[ChannelScanStatusOut]


class PlanOut(BaseModel):
    plan_id: int
    state_version: int
    current_version: int
    stale: bool
    feasible: bool
    reason: Optional[str]
    steps: list[PlanStepOut]
    goal: Optional[list[Optional[str]]]
    # Scan verification frozen at issue/reissue time.
    use_scan: bool
    scan_stale: bool
    # stale or scan_stale: the plan can no longer be trusted as-is.
    expired: bool
    judgement_at: Optional[datetime]
    enterable_channels: Optional[list[str]]


class StatusOut(BaseModel):
    state_version: int
    mic_count: int
    channel_count: int
    forbidden_group_count: int
    mics: list[MicOut]
    channels: list[ChannelOut]
    forbidden_groups: list[ForbiddenGroupOut]


# ---------- scan readings ----------

class ScanReadingIn(BaseModel):
    """One measurement point for one channel.

    The engineer may report only some candidate channels per request and, per
    channel, only some points; every reported point needs its own UTC sample
    time and signal flag.
    """

    point: str
    channel: str = Field(min_length=1, max_length=32)
    sampled_at: datetime
    external_signal: bool

    @field_validator("point")
    @classmethod
    def _known_point(cls, value: str) -> str:
        if value not in POINTS:
            raise ValueError(f"测点必须是 {list(POINTS)} 之一")
        return value

    @field_validator("sampled_at")
    @classmethod
    def _aware_utc(cls, value: datetime) -> datetime:
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("采样时刻必须带时区（应为 UTC，如 ...Z）")
        return value


class ScanReportIn(BaseModel):
    readings: list[ScanReadingIn] = Field(min_length=1, max_length=64)


class ScanReadingOut(BaseModel):
    point: str
    channel: str
    external_signal: bool
    sampled_at: datetime
    received_at: datetime


class ScanReadingStoredOut(ScanReadingOut):
    channel_id: int
    # kept = stored; stale_ignored = an equal-or-newer reading already existed.
    outcome: str


class ScanReportOut(BaseModel):
    state_version: int
    received_at: datetime
    stored: list[ScanReadingStoredOut]
    ignored: list[ScanReadingStoredOut]
