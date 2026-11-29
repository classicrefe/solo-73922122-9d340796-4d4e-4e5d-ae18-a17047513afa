"""SQLite persistence for the theatre channel-change desk.

Tables:
    meta          - single-row state version counter (optimistic concurrency)
    mics          - up to 5 microphones, current + target channel
    channels      - up to 8 candidate channels, external occupancy flag
    forbidden     - forbidden groups (sets of channels that must never all be held)
    scan_readings - per-point frequency-scan readings (channel, sampled_at,
                    external_signal); the newest sampled_at per point/channel
                    wins and readings expire after 60 seconds
    plans         - generated change plans plus the live-state version they were
                    computed against, so a later live change can invalidate
                    them; scan-based plans also record the instant used to judge
                    enterability and the enterable channel set at issue time
"""
from __future__ import annotations

import os
import threading
from datetime import datetime

from sqlalchemy import (
    Boolean,
    Column,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    create_engine,
    inspect,
    text,
)
from sqlalchemy.orm import DeclarativeBase, relationship, sessionmaker

DB_PATH = os.environ.get("MIC_DB_PATH", "/data/mics.db")

# check_same_thread=False: we serialize writers with a process-wide lock and
# only ever use short-lived sessions per request.
engine = create_engine(
    f"sqlite:///{DB_PATH}",
    connect_args={"check_same_thread": False},
    future=True,
)
SessionLocal = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)

# Serializes every state-mutating request and the version counter.
write_lock = threading.RLock()


class Base(DeclarativeBase):
    pass


class Meta(Base):
    __tablename__ = "meta"

    id = Column(Integer, primary_key=True)
    state_version = Column(Integer, nullable=False, default=1)


class Mic(Base):
    __tablename__ = "mics"

    id = Column(Integer, primary_key=True)
    name = Column(String(64), nullable=False, unique=True)
    current_channel = Column(String(32), nullable=True)
    target_channel = Column(String(32), nullable=True)


class Channel(Base):
    __tablename__ = "channels"

    id = Column(Integer, primary_key=True)
    name = Column(String(32), nullable=False, unique=True)
    externally_occupied = Column(Boolean, nullable=False, default=False)


class ForbiddenGroup(Base):
    __tablename__ = "forbidden_groups"

    id = Column(Integer, primary_key=True)
    name = Column(String(64), nullable=False, default="")
    members = relationship(
        "ForbiddenMember",
        cascade="all, delete-orphan",
        back_populates="group",
    )


class ForbiddenMember(Base):
    __tablename__ = "forbidden_members"

    id = Column(Integer, primary_key=True)
    group_id = Column(
        Integer, ForeignKey("forbidden_groups.id", ondelete="CASCADE"), nullable=False
    )
    channel_name = Column(String(32), nullable=False)
    group = relationship("ForbiddenGroup", back_populates="members")


class ScanReading(Base):
    """One frequency-scan report for a measurement point on a channel.

    Per (point, channel) the row with the newest ``sampled_at`` is the live
    reading. Reports with an older or equal sample time never replace it; an
    equal-time report therefore keeps the original row/value ("同刻重报保留
    原值").
    """

    __tablename__ = "scan_readings"
    __table_args__ = (
        Index(
            "ix_scan_readings_point_channel_sampled",
            "point",
            "channel_name",
            "sampled_at",
        ),
    )

    id = Column(Integer, primary_key=True)
    point = Column(String(32), nullable=False)
    channel_name = Column(String(32), nullable=False)
    # Stored as naive UTC (see app.scan.to_storage).
    sampled_at = Column(DateTime, nullable=False)
    received_at = Column(DateTime, nullable=False)
    external_signal = Column(Boolean, nullable=False)


class Plan(Base):
    __tablename__ = "plans"

    id = Column(Integer, primary_key=True)
    state_version = Column(Integer, nullable=False)
    feasible = Column(Boolean, nullable=False)
    reason = Column(String(255), nullable=True)
    steps_json = Column(Text, nullable=False, default="[]")
    # Snapshot of the live state used for computation, for audit/display.
    snapshot_json = Column(Text, nullable=False, default="{}")
    applied = Column(Boolean, nullable=False, default=False)
    # Scan verification options, frozen at issue/reissue time.
    use_scan = Column(Boolean, nullable=False, default=False)
    # Single epoch instant every mic's enterability was judged at.
    judgement_at = Column(DateTime, nullable=True)
    # JSON array of channel names enterable under scan verification at issue.
    enterable_json = Column(Text, nullable=True)


def _add_missing_plan_columns() -> None:
    """Lightweight migration for databases created before scan support."""
    existing = {c["name"] for c in inspect(engine).get_columns("plans")}
    additions = {
        "use_scan": "BOOLEAN NOT NULL DEFAULT 0",
        "judgement_at": "DATETIME",
        "enterable_json": "TEXT",
    }
    with engine.begin() as conn:
        for column, ddl in additions.items():
            if column not in existing:
                conn.execute(
                    text(f"ALTER TABLE plans ADD COLUMN {column} {ddl}")
                )


def init_db() -> None:
    os.makedirs(os.path.dirname(DB_PATH) or ".", exist_ok=True)
    Base.metadata.create_all(engine)
    _add_missing_plan_columns()
    with write_lock, SessionLocal() as db:
        if db.get(Meta, 1) is None:
            db.add(Meta(id=1, state_version=1))
            db.commit()


def bump_version(db) -> int:
    """Increment and return the global live-state version."""
    meta = db.get(Meta, 1)
    meta.state_version += 1
    return meta.state_version


def get_version(db) -> int:
    return db.get(Meta, 1).state_version
