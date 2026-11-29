"""SQLite persistence for the theatre channel-change desk.

Tables:
    meta        - single-row state version counter (optimistic concurrency)
    mics        - up to 5 microphones, current + target channel
    channels    - up to 8 candidate channels, external occupancy flag
    forbidden   - forbidden groups (sets of channels that must never all be held)
    plans       - generated change plans plus the live-state version they were
                  computed against, so a later live change can invalidate them
"""
from __future__ import annotations

import os
import threading

from sqlalchemy import (
    Boolean,
    Column,
    ForeignKey,
    Integer,
    String,
    Text,
    create_engine,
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


def init_db() -> None:
    os.makedirs(os.path.dirname(DB_PATH) or ".", exist_ok=True)
    Base.metadata.create_all(engine)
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
