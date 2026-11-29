"""Frequency-scan (扫频) verification readings.

The engineer checks two fixed measurement points separately:

* ``stage_mouth`` - 舞台口 (normally scanning clear)
* ``side_stage``  - 侧台 (may still carry an outside signal)

A reading is tied to one channel and carries the UTC instant it was sampled.
The same (point, channel) keeps the reading with the newest ``sampled_at``.
A reading is valid for less than 60 seconds; once it *reaches* 60 seconds it
is expired and that point must be re-scanned.

A channel may be entered by a mic only when it is not manually marked as
externally occupied and **both** points have a currently valid reading that
reports no outside signal.  A mic already sitting on a channel may stay there
regardless - this mirrors the existing "occupied channels can be kept, not
entered" rule.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Optional

from sqlalchemy.orm import Session

from .database import ScanReading

POINTS: tuple[str, ...] = ("stage_mouth", "side_stage")
POINT_LABELS = {"stage_mouth": "舞台口", "side_stage": "侧台"}

# A reading is valid while its age is strictly below 60 seconds.
READING_TTL = timedelta(seconds=60)


def now_utc() -> datetime:
    """Server clock; tests monkeypatch this to simulate expiry."""
    return datetime.now(timezone.utc)


def to_storage(dt: datetime) -> datetime:
    """Normalise an aware datetime to naive UTC for SQLite storage."""
    if dt.tzinfo is None or dt.utcoffset() is None:
        raise ValueError("datetime must be timezone-aware")
    return dt.astimezone(timezone.utc).replace(tzinfo=None)


def from_storage(dt: Optional[datetime]) -> Optional[datetime]:
    if dt is None:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


@dataclass
class PointStatus:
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


@dataclass
class ChannelScanStatus:
    channel: str
    points: dict[str, PointStatus]
    # Valid readings that report an outside signal.
    signal_points: list[str]
    # Points with no reading at all or an expired reading.
    needs_rescan_points: list[str]
    # True only when every point has a valid, signal-free reading.
    scan_clear: bool
    # Human/machine readable reasons why scan verification is not clear.
    block_reasons: list[str]


def _latest_reading(
    db: Session, channel: str, point: str, as_of_storage: datetime
):
    """Newest reading at or before ``as_of``; ties keep the original row."""
    return (
        db.query(ScanReading)
        .filter(
            ScanReading.point == point,
            ScanReading.channel_name == channel,
            ScanReading.sampled_at <= as_of_storage,
        )
        .order_by(ScanReading.sampled_at.desc(), ScanReading.id.asc())
        .first()
    )


def evaluate_channel(
    db: Session, channel: str, as_of: datetime
) -> ChannelScanStatus:
    """Evaluate every point for one channel at a single instant."""
    if as_of.tzinfo is None or as_of.utcoffset() is None:
        raise ValueError("as_of must be timezone-aware")
    as_of = as_of.astimezone(timezone.utc)
    as_of_storage = to_storage(as_of)

    statuses: dict[str, PointStatus] = {}
    signal_points: list[str] = []
    needs_rescan_points: list[str] = []
    block_reasons: list[str] = []

    for point in POINTS:
        row = _latest_reading(db, channel, point, as_of_storage)
        if row is None:
            status = PointStatus(
                point=point,
                label=POINT_LABELS[point],
                status="missing",
                valid=False,
                needs_rescan=True,
                external_signal=None,
                sampled_at=None,
                received_at=None,
                age_seconds=None,
            )
            needs_rescan_points.append(point)
            block_reasons.append(f"no_reading:{point}")
        else:
            sampled_at = from_storage(row.sampled_at)
            age = (as_of - sampled_at).total_seconds()
            valid = 0 <= age < READING_TTL.total_seconds()
            if not valid:
                # A future-dated row should not happen (reports reject future
                # samples); treat anything outside [0, 60s) as expired.
                status_name = "expired"
                needs_rescan_points.append(point)
                block_reasons.append(f"expired_reading:{point}")
            elif row.external_signal:
                status_name = "signal"
                signal_points.append(point)
                block_reasons.append(f"external_signal:{point}")
            else:
                status_name = "clear"
            status = PointStatus(
                point=point,
                label=POINT_LABELS[point],
                status=status_name,
                valid=valid,
                needs_rescan=not valid,
                external_signal=row.external_signal,
                sampled_at=sampled_at,
                received_at=from_storage(row.received_at),
                age_seconds=age,
            )
        statuses[point] = status

    scan_clear = all(s.status == "clear" for s in statuses.values())
    return ChannelScanStatus(
        channel=channel,
        points=statuses,
        signal_points=signal_points,
        needs_rescan_points=needs_rescan_points,
        scan_clear=scan_clear,
        block_reasons=block_reasons,
    )
