"""FastAPI app: theatre microphone channel-change desk."""
from __future__ import annotations

import json
from contextlib import asynccontextmanager
from typing import Optional

from fastapi import Depends, FastAPI, HTTPException
from sqlalchemy.orm import Session

from . import planner, schemas
from .database import (
    Channel,
    ForbiddenGroup,
    ForbiddenMember,
    Mic,
    Plan,
    SessionLocal,
    bump_version,
    get_version,
    init_db,
    write_lock,
)

MAX_MICS = 5
MAX_CHANNELS = 8


# --------------------------------------------------------------------------
# DB dependency
# --------------------------------------------------------------------------

def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


# --------------------------------------------------------------------------
# Helpers
# --------------------------------------------------------------------------

def _channel_names(db: Session) -> set[str]:
    return {c.name for c in db.query(Channel).all()}


def _load_live_state(db: Session) -> planner.LiveState:
    mics = db.query(Mic).order_by(Mic.id).all()
    channels = db.query(Channel).order_by(Channel.id).all()
    groups = db.query(ForbiddenGroup).order_by(ForbiddenGroup.id).all()

    return planner.LiveState(
        mic_ids=tuple(m.id for m in mics),
        mic_names=tuple(m.name for m in mics),
        currents=tuple(m.current_channel for m in mics),
        targets=tuple(m.target_channel for m in mics),
        candidates=frozenset(c.name for c in channels),
        externally_occupied=frozenset(
            c.name for c in channels if c.externally_occupied
        ),
        forbidden_groups=tuple(
            frozenset(mb.channel_name for mb in g.members) for g in groups
        ),
    )


def _snapshot(db: Session) -> dict:
    return {
        "mics": [
            {
                "id": m.id,
                "name": m.name,
                "current_channel": m.current_channel,
                "target_channel": m.target_channel,
            }
            for m in db.query(Mic).order_by(Mic.id).all()
        ],
        "channels": [
            {
                "id": c.id,
                "name": c.name,
                "externally_occupied": c.externally_occupied,
            }
            for c in db.query(Channel).order_by(Channel.id).all()
        ],
        "forbidden_groups": [
            {
                "id": g.id,
                "name": g.name,
                "channels": [mb.channel_name for mb in g.members],
            }
            for g in db.query(ForbiddenGroup).order_by(ForbiddenGroup.id).all()
        ],
    }


def _validate_channel_refs(db: Session, *refs: Optional[str]) -> None:
    names = _channel_names(db)
    bad = sorted({r for r in refs if r is not None and r not in names})
    if bad:
        raise HTTPException(400, f"频道不存在（请先登记候选频道）: {bad}")


def _serialize_plan(db: Session, plan_row: Plan) -> schemas.PlanOut:
    current = get_version(db)
    return schemas.PlanOut(
        plan_id=plan_row.id,
        state_version=plan_row.state_version,
        current_version=current,
        stale=current != plan_row.state_version,
        feasible=plan_row.feasible,
        reason=plan_row.reason,
        steps=json.loads(plan_row.steps_json),
        goal=json.loads(plan_row.snapshot_json).get("goal"),
    )


def _compute_and_persist(db: Session, plan_row: Optional[Plan] = None) -> Plan:
    state = _load_live_state(db)
    result = planner.plan(state)
    version = get_version(db)
    snapshot = _snapshot(db)
    snapshot["goal"] = list(state.targets)

    if plan_row is None:
        plan_row = Plan()
        db.add(plan_row)

    plan_row.state_version = version
    plan_row.feasible = result.feasible
    plan_row.reason = result.reason
    plan_row.steps_json = json.dumps(result.steps, ensure_ascii=False)
    plan_row.snapshot_json = json.dumps(snapshot, ensure_ascii=False)
    db.commit()
    db.refresh(plan_row)
    return plan_row


# --------------------------------------------------------------------------
# Lifespan: init schema + optional demo seed
# --------------------------------------------------------------------------

@asynccontextmanager
async def lifespan(app: FastAPI):
    init_db()
    import os

    if os.environ.get("SEED_SAMPLE") == "1":
        with write_lock, SessionLocal() as db:
            if db.query(Mic).count() == 0 and db.query(Channel).count() == 0:
                db.add_all(
                    [
                        Channel(name="CH1"),
                        Channel(name="CH2"),
                        Channel(name="CH3"),
                        Channel(name="CH4", externally_occupied=True),
                    ]
                )
                db.flush()
                db.add_all(
                    [
                        Mic(name="M1", current_channel="CH1", target_channel="CH2"),
                        Mic(name="M2", current_channel="CH2", target_channel="CH1"),
                    ]
                )
                db.flush()
                group = ForbiddenGroup(name="禁配:CH3+CH4")
                db.add(group)
                db.flush()
                db.add_all(
                    [
                        ForbiddenMember(group_id=group.id, channel_name="CH3"),
                        ForbiddenMember(group_id=group.id, channel_name="CH4"),
                    ]
                )
                bump_version(db)
                db.commit()
    yield


app = FastAPI(
    title="剧场话筒换频台",
    description=(
        "登记话筒当前/目标频道、候选频道（含外场占用）与禁配组，"
        "并按实况生成步数最少的换频单。每步只换一支话筒。"
    ),
    version="1.0.0",
    lifespan=lifespan,
)


# --------------------------------------------------------------------------
# Health / status
# --------------------------------------------------------------------------

@app.get("/health", tags=["system"])
def health():
    return {"status": "ok"}


@app.get("/status", response_model=schemas.StatusOut, tags=["system"])
def status(db: Session = Depends(get_db)):
    groups = db.query(ForbiddenGroup).order_by(ForbiddenGroup.id).all()
    return schemas.StatusOut(
        state_version=get_version(db),
        mic_count=db.query(Mic).count(),
        channel_count=db.query(Channel).count(),
        forbidden_group_count=len(groups),
        mics=db.query(Mic).order_by(Mic.id).all(),
        channels=db.query(Channel).order_by(Channel.id).all(),
        forbidden_groups=[
            schemas.ForbiddenGroupOut(
                id=g.id,
                name=g.name,
                channels=[mb.channel_name for mb in g.members],
            )
            for g in groups
        ],
    )


# --------------------------------------------------------------------------
# Channels
# --------------------------------------------------------------------------

@app.post("/channels", response_model=schemas.ChannelOut, status_code=201,
          tags=["channels"])
def create_channel(body: schemas.ChannelIn, db: Session = Depends(get_db)):
    with write_lock:
        if db.query(Channel).count() >= MAX_CHANNELS:
            raise HTTPException(409, f"候选频道至多 {MAX_CHANNELS} 个")
        if db.query(Channel).filter_by(name=body.name).first():
            raise HTTPException(409, f"频道 {body.name} 已存在")
        ch = Channel(
            name=body.name, externally_occupied=body.externally_occupied
        )
        db.add(ch)
        bump_version(db)
        db.commit()
        db.refresh(ch)
        return ch


@app.get("/channels", response_model=list[schemas.ChannelOut], tags=["channels"])
def list_channels(db: Session = Depends(get_db)):
    return db.query(Channel).order_by(Channel.id).all()


@app.patch("/channels/{channel_id}", response_model=schemas.ChannelOut,
           tags=["channels"])
def update_channel(channel_id: int, body: schemas.ChannelUpdate,
                   db: Session = Depends(get_db)):
    with write_lock:
        ch = db.get(Channel, channel_id)
        if ch is None:
            raise HTTPException(404, "频道不存在")
        if ch.externally_occupied != body.externally_occupied:
            ch.externally_occupied = body.externally_occupied
            bump_version(db)
            db.commit()
            db.refresh(ch)
        return ch


@app.delete("/channels/{channel_id}", status_code=204, tags=["channels"])
def delete_channel(channel_id: int, db: Session = Depends(get_db)):
    with write_lock:
        ch = db.get(Channel, channel_id)
        if ch is None:
            raise HTTPException(404, "频道不存在")
        used = (
            db.query(Mic)
            .filter(
                (Mic.current_channel == ch.name)
                | (Mic.target_channel == ch.name)
            )
            .count()
        )
        if used:
            raise HTTPException(409, f"频道 {ch.name} 仍被话筒引用，不能删除")
        in_group = (
            db.query(ForbiddenMember)
            .filter_by(channel_name=ch.name)
            .count()
        )
        if in_group:
            raise HTTPException(409, f"频道 {ch.name} 仍属于禁配组，不能删除")
        db.delete(ch)
        bump_version(db)
        db.commit()


# --------------------------------------------------------------------------
# Mics
# --------------------------------------------------------------------------

@app.post("/mics", response_model=schemas.MicOut, status_code=201, tags=["mics"])
def create_mic(body: schemas.MicIn, db: Session = Depends(get_db)):
    with write_lock:
        if db.query(Mic).count() >= MAX_MICS:
            raise HTTPException(409, f"话筒至多 {MAX_MICS} 支")
        if db.query(Mic).filter_by(name=body.name).first():
            raise HTTPException(409, f"话筒 {body.name} 已存在")
        _validate_channel_refs(db, body.current_channel, body.target_channel)
        mic = Mic(
            name=body.name,
            current_channel=body.current_channel,
            target_channel=body.target_channel,
        )
        db.add(mic)
        bump_version(db)
        db.commit()
        db.refresh(mic)
        return mic


@app.get("/mics", response_model=list[schemas.MicOut], tags=["mics"])
def list_mics(db: Session = Depends(get_db)):
    return db.query(Mic).order_by(Mic.id).all()


@app.get("/mics/{mic_id}", response_model=schemas.MicOut, tags=["mics"])
def get_mic(mic_id: int, db: Session = Depends(get_db)):
    mic = db.get(Mic, mic_id)
    if mic is None:
        raise HTTPException(404, "话筒不存在")
    return mic


@app.patch("/mics/{mic_id}", response_model=schemas.MicOut, tags=["mics"])
def update_mic(mic_id: int, body: schemas.MicUpdate,
               db: Session = Depends(get_db)):
    with write_lock:
        mic = db.get(Mic, mic_id)
        if mic is None:
            raise HTTPException(404, "话筒不存在")
        if body.name is not None and body.name != mic.name:
            if db.query(Mic).filter_by(name=body.name).first():
                raise HTTPException(409, f"话筒名 {body.name} 已被占用")
            mic.name = body.name
        if body.current_channel is not None:
            mic.current_channel = body.current_channel
        if body.target_channel is not None:
            mic.target_channel = body.target_channel
        _validate_channel_refs(db, mic.current_channel, mic.target_channel)
        bump_version(db)
        db.commit()
        db.refresh(mic)
        return mic


@app.delete("/mics/{mic_id}", status_code=204, tags=["mics"])
def delete_mic(mic_id: int, db: Session = Depends(get_db)):
    with write_lock:
        mic = db.get(Mic, mic_id)
        if mic is None:
            raise HTTPException(404, "话筒不存在")
        db.delete(mic)
        bump_version(db)
        db.commit()


@app.post("/mics/{mic_id}/move", response_model=schemas.MicOut, tags=["mics"])
def register_move(mic_id: int, body: schemas.MicMove,
                  db: Session = Depends(get_db)):
    """Register a real-world channel change performed by the engineer."""
    with write_lock:
        mic = db.get(Mic, mic_id)
        if mic is None:
            raise HTTPException(404, "话筒不存在")
        dest = db.query(Channel).filter_by(name=body.to_channel).first()
        if dest is None:
            raise HTTPException(400, f"频道 {body.to_channel} 不在候选频道内")
        if dest.externally_occupied:
            raise HTTPException(
                409, f"频道 {dest.name} 被外场占用，只能留用不能换入"
            )
        clash = (
            db.query(Mic)
            .filter(Mic.id != mic_id, Mic.current_channel == dest.name)
            .first()
        )
        if clash is not None:
            raise HTTPException(
                409, f"频道 {dest.name} 已被话筒 {clash.name} 占用"
            )
        mic.current_channel = dest.name
        bump_version(db)
        db.commit()
        db.refresh(mic)
        return mic


# --------------------------------------------------------------------------
# Forbidden groups
# --------------------------------------------------------------------------

@app.post("/forbidden-groups", response_model=schemas.ForbiddenGroupOut,
          status_code=201, tags=["forbidden"])
def create_forbidden_group(body: schemas.ForbiddenGroupIn,
                           db: Session = Depends(get_db)):
    with write_lock:
        names = _channel_names(db)
        unknown = sorted(set(body.channels) - names)
        if unknown:
            raise HTTPException(400, f"禁配组中存在未登记频道: {unknown}")
        unique_channels = list(dict.fromkeys(body.channels))
        group = ForbiddenGroup(name=body.name)
        db.add(group)
        db.flush()
        for ch in unique_channels:
            db.add(ForbiddenMember(group_id=group.id, channel_name=ch))
        bump_version(db)
        db.commit()
        db.refresh(group)
        return schemas.ForbiddenGroupOut(
            id=group.id,
            name=group.name,
            channels=[mb.channel_name for mb in group.members],
        )


@app.get("/forbidden-groups",
         response_model=list[schemas.ForbiddenGroupOut], tags=["forbidden"])
def list_forbidden_groups(db: Session = Depends(get_db)):
    groups = db.query(ForbiddenGroup).order_by(ForbiddenGroup.id).all()
    return [
        schemas.ForbiddenGroupOut(
            id=g.id,
            name=g.name,
            channels=[mb.channel_name for mb in g.members],
        )
        for g in groups
    ]


@app.delete("/forbidden-groups/{group_id}", status_code=204,
            tags=["forbidden"])
def delete_forbidden_group(group_id: int, db: Session = Depends(get_db)):
    with write_lock:
        group = db.get(ForbiddenGroup, group_id)
        if group is None:
            raise HTTPException(404, "禁配组不存在")
        db.delete(group)
        bump_version(db)
        db.commit()


# --------------------------------------------------------------------------
# Plans
# --------------------------------------------------------------------------

@app.post("/plans", response_model=schemas.PlanOut, status_code=201,
          tags=["plans"])
def issue_plan(db: Session = Depends(get_db)):
    """Compute the minimum-step change plan against the current live state."""
    with write_lock:
        if db.query(Mic).count() == 0:
            raise HTTPException(400, "尚未登记任何话筒，无法排单")
        return _serialize_plan(db, _compute_and_persist(db))


@app.get("/plans", response_model=list[schemas.PlanOut], tags=["plans"])
def list_plans(db: Session = Depends(get_db)):
    rows = db.query(Plan).order_by(Plan.id).all()
    return [_serialize_plan(db, r) for r in rows]


@app.get("/plans/{plan_id}", response_model=schemas.PlanOut, tags=["plans"])
def get_plan(plan_id: int, db: Session = Depends(get_db)):
    row = db.get(Plan, plan_id)
    if row is None:
        raise HTTPException(404, "换频单不存在")
    return _serialize_plan(db, row)


@app.post("/plans/{plan_id}/reissue", response_model=schemas.PlanOut,
          tags=["plans"])
def reissue_plan(plan_id: int, db: Session = Depends(get_db)):
    """Re-run the planner against the latest live state on the same plan."""
    with write_lock:
        row = db.get(Plan, plan_id)
        if row is None:
            raise HTTPException(404, "换频单不存在")
        return _serialize_plan(db, _compute_and_persist(db, row))
