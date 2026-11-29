"""Scan-verification tests: readings, expiry, channel overview, scan plans."""
from datetime import datetime, timedelta, timezone

import pytest

from app import scan


class Clock:
    def __init__(self, start):
        self.now = start

    def __call__(self):
        return self.now

    def advance(self, seconds):
        self.now = self.now + timedelta(seconds=seconds)


@pytest.fixture
def clock(monkeypatch):
    c = Clock(datetime(2026, 1, 1, 12, 0, 0, tzinfo=timezone.utc))
    monkeypatch.setattr(scan, "now_utc", c)
    return c


def _iso(dt):
    return dt.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def _setup(client, occupied=()):
    for name in ("CH1", "CH2", "CH3", "CH4"):
        client.post("/channels", json={
            "name": name,
            "externally_occupied": name in occupied,
        })
    client.post("/mics", json={
        "name": "M1", "current_channel": "CH1", "target_channel": "CH2"
    })
    client.post("/mics", json={
        "name": "M2", "current_channel": "CH2", "target_channel": "CH1"
    })


def _reading(channel, point, sampled, signal=False):
    return {
        "channel": channel,
        "point": point,
        "sampled_at": _iso(sampled),
        "external_signal": signal,
    }


def _report_clear(client, clock, channel, sampled=None, points=("stage_mouth",
                                                               "side_stage")):
    sampled = sampled or clock.now - timedelta(seconds=5)
    r = client.post("/scan/readings", json={"readings": [
        _reading(channel, p, sampled) for p in points
    ]})
    assert r.status_code == 201, r.text
    return r.json()


def _report_clear_many(client, clock, channels, sampled=None):
    sampled = sampled or clock.now - timedelta(seconds=5)
    readings = []
    for name in channels:
        for point in ("stage_mouth", "side_stage"):
            readings.append(_reading(name, point, sampled))
    r = client.post("/scan/readings", json={"readings": readings})
    assert r.status_code == 201, r.text
    return r.json()


def test_partial_channels_and_points_are_accepted(client, clock):
    _setup(client)
    sampled = clock.now - timedelta(seconds=3)
    body = client.post("/scan/readings", json={"readings": [
        _reading("CH3", "stage_mouth", sampled),
    ]}).json()

    assert len(body["stored"]) == 1
    assert body["stored"][0]["channel"] == "CH3"
    assert body["stored"][0]["point"] == "stage_mouth"
    assert body["stored"][0]["outcome"] == "kept"

    detail = client.get("/scan/channels/CH3").json()
    by_point = {p["point"]: p for p in detail["points"]}
    assert by_point["stage_mouth"]["status"] == "clear"
    assert by_point["stage_mouth"]["valid"] is True
    assert by_point["side_stage"]["status"] == "missing"
    assert by_point["side_stage"]["needs_rescan"] is True
    assert detail["needs_rescan_points"] == ["side_stage"]
    assert detail["enterable"] is False


def test_sampling_time_may_not_be_after_receipt(client, clock):
    _setup(client)
    future = clock.now + timedelta(seconds=1)
    r = client.post("/scan/readings", json={"readings": [
        _reading("CH3", "stage_mouth", future),
    ]})
    assert r.status_code == 400
    assert "采样时刻" in r.json()["detail"]

    # Equal to receipt is fine.
    r = client.post("/scan/readings", json={"readings": [
        _reading("CH3", "stage_mouth", clock.now),
    ]})
    assert r.status_code == 201


def test_naive_sampling_time_rejected(client, clock):
    _setup(client)
    r = client.post("/scan/readings", json={"readings": [{
        "channel": "CH3",
        "point": "stage_mouth",
        "sampled_at": "2026-01-01T11:59:00",
        "external_signal": False,
    }]})
    assert r.status_code == 422


def test_newest_sample_wins_and_equal_time_keeps_original(client, clock):
    _setup(client)
    t0 = clock.now - timedelta(seconds=20)
    t1 = clock.now - timedelta(seconds=10)

    _report_clear(client, clock, "CH3", sampled=t0)
    newer = client.post("/scan/readings", json={"readings": [
        _reading("CH3", "stage_mouth", t1, signal=True),
    ]}).json()
    assert newer["stored"][0]["external_signal"] is True

    # An older report never overrides the live reading.
    older = client.post("/scan/readings", json={"readings": [
        _reading("CH3", "stage_mouth", t0 - timedelta(seconds=1),
                 signal=False),
    ]}).json()
    assert older["stored"] == []
    assert older["ignored"][0]["outcome"] == "stale_ignored"

    # Same instant re-report keeps the original value (signal=True).
    same = client.post("/scan/readings", json={"readings": [
        _reading("CH3", "stage_mouth", t1, signal=False),
    ]}).json()
    assert same["stored"] == []
    assert same["ignored"][0]["external_signal"] is True

    detail = client.get("/scan/channels/CH3").json()
    stage = next(p for p in detail["points"] if p["point"] == "stage_mouth")
    assert stage["external_signal"] is True
    assert detail["signal_points"] == ["stage_mouth"]


def test_reading_expires_at_sixty_seconds(client, clock):
    _setup(client)
    sampled = clock.now - timedelta(seconds=5)
    _report_clear(client, clock, "CH3", sampled=sampled)

    # 59 s after the sample: still valid.
    clock.now = sampled + timedelta(seconds=59)
    detail = client.get("/scan/channels/CH3").json()
    assert detail["enterable"] is True
    assert detail["needs_rescan_points"] == []

    # Exactly 60 s: expired ("满 60 秒的读数失效").
    clock.now = sampled + timedelta(seconds=60)
    detail = client.get("/scan/channels/CH3").json()
    assert detail["enterable"] is False
    assert sorted(detail["needs_rescan_points"]) == ["side_stage",
                                                     "stage_mouth"]
    statuses = {p["point"]: p["status"] for p in detail["points"]}
    assert statuses == {"stage_mouth": "expired", "side_stage": "expired"}


def test_channel_overview_shows_manual_mark_signal_and_rescan(client, clock):
    _setup(client, occupied=("CH4",))
    sampled = clock.now - timedelta(seconds=2)
    # CH1 clear, CH2 has outside signal at side stage, CH3 missing.
    _report_clear(client, clock, "CH1", sampled=sampled)
    client.post("/scan/readings", json={"readings": [
        _reading("CH2", "stage_mouth", sampled),
        _reading("CH2", "side_stage", sampled, signal=True),
    ]})

    overview = client.get("/scan/channels").json()
    assert overview["ttl_seconds"] == 60
    by_ch = {c["channel"]: c for c in overview["channels"]}

    assert by_ch["CH1"]["enterable"] is True
    assert by_ch["CH1"]["scan_clear"] is True

    assert by_ch["CH2"]["enterable"] is False
    assert by_ch["CH2"]["signal_points"] == ["side_stage"]

    assert by_ch["CH3"]["needs_rescan_points"] == ["stage_mouth",
                                                   "side_stage"]

    assert by_ch["CH4"]["externally_occupied"] is True
    assert by_ch["CH4"]["enterable"] is False
    assert "manually_marked_occupied" in by_ch["CH4"]["block_reasons"]

    # Look-at-a-future-instant view for expiry demos in /docs.
    later = sampled + timedelta(seconds=61)
    view = client.get("/scan/channels", params={
        "as_of": _iso(later)
    }).json()
    assert view["as_of"].startswith("2026-01-01T12:")
    assert all(not c["enterable"] for c in view["channels"])


def test_unknown_channel_rejected(client, clock):
    _setup(client)
    r = client.post("/scan/readings", json={"readings": [
        _reading("CH9", "stage_mouth", clock.now),
    ]})
    assert r.status_code == 400


def test_scan_plan_uses_verified_channels_and_marks_scan_option(client, clock):
    _setup(client)
    # A swap needs to enter CH1, CH2 and the CH3 buffer, so verify them all.
    _report_clear_many(client, clock, ("CH1", "CH2", "CH3"))

    plan = client.post("/plans", json={"use_scan": True}).json()
    assert plan["use_scan"] is True
    assert plan["feasible"] is True
    assert len(plan["steps"]) == 3
    assert plan["enterable_channels"] == ["CH1", "CH2", "CH3"]
    assert plan["judgement_at"] is not None
    assert plan["scan_stale"] is False
    assert plan["expired"] is False

    # Every entered channel is scan-verified.
    assert all(s["to_channel"] in plan["enterable_channels"]
               for s in plan["steps"])


def test_scan_plan_without_spare_buffer_is_infeasible(client, clock):
    _setup(client)
    _report_clear_many(client, clock, ("CH1", "CH2"))
    # CH3 has an outside signal at the side stage -> not enterable.
    sampled = clock.now - timedelta(seconds=2)
    client.post("/scan/readings", json={"readings": [
        _reading("CH3", "stage_mouth", sampled),
        _reading("CH3", "side_stage", sampled, signal=True),
    ]})

    plan = client.post("/plans", json={"use_scan": True}).json()
    assert plan["feasible"] is False
    assert "扫频" in plan["reason"]


def test_manual_mark_blocks_even_with_clear_readings(client, clock):
    _setup(client, occupied=("CH3",))
    _report_clear_many(client, clock, ("CH1", "CH2", "CH3"))

    assert client.get("/scan/channels/CH3").json()["enterable"] is False
    plan = client.post("/plans", json={"use_scan": True}).json()
    # No verified spare buffer remains for the swap.
    assert plan["feasible"] is False
    assert "扫频" in plan["reason"]


def test_mic_may_stay_on_unverified_channel(client, clock):
    # M1 stays on externally occupied CH4; M2 needs CH2, which is verified.
    client.post("/channels", json={"name": "CH4",
                                   "externally_occupied": True})
    client.post("/channels", json={"name": "CH1"})
    client.post("/channels", json={"name": "CH2"})
    client.post("/mics", json={
        "name": "M1", "current_channel": "CH4", "target_channel": "CH4"
    })
    client.post("/mics", json={
        "name": "M2", "current_channel": "CH1", "target_channel": "CH2"
    })
    _report_clear(client, clock, "CH2")

    plan = client.post("/plans", json={"use_scan": True}).json()
    assert plan["feasible"] is True
    assert [(s["mic_name"], s["to_channel"]) for s in plan["steps"]] == [
        ("M2", "CH2")
    ]


def test_scan_plan_expires_on_ttl_without_new_report(client, clock):
    _setup(client)
    sampled = clock.now - timedelta(seconds=5)
    _report_clear_many(client, clock, ("CH1", "CH2", "CH3"), sampled=sampled)
    plan = client.post("/plans", json={"use_scan": True}).json()
    assert plan["scan_stale"] is False

    # No new report at all; only the clock moves past the 60 s limit.
    clock.now = sampled + timedelta(seconds=61)
    fetched = client.get(f"/plans/{plan['plan_id']}").json()
    assert fetched["stale"] is False  # live state version is unchanged
    assert fetched["scan_stale"] is True
    assert fetched["expired"] is True


def test_scan_plan_expires_when_enterable_set_changes(client, clock):
    _setup(client)
    _report_clear_many(client, clock, ("CH1", "CH2", "CH3"))
    plan = client.post("/plans", json={"use_scan": True}).json()
    assert plan["expired"] is False

    # A fresh report says CH3 now carries outside signal.
    client.post("/scan/readings", json={"readings": [
        _reading("CH3", "side_stage", clock.now, signal=True),
    ]})
    fetched = client.get(f"/plans/{plan['plan_id']}").json()
    assert fetched["scan_stale"] is True
    assert fetched["expired"] is True


def test_reissue_reuses_scan_option(client, clock):
    _setup(client)
    sampled = clock.now - timedelta(seconds=5)
    _report_clear_many(client, clock, ("CH1", "CH2", "CH3"), sampled=sampled)
    plan = client.post("/plans", json={"use_scan": True}).json()

    # Let readings lapse; reissue keeps the scan option and finds no buffer.
    clock.now = sampled + timedelta(seconds=61)
    reissued = client.post(f"/plans/{plan['plan_id']}/reissue").json()
    assert reissued["use_scan"] is True
    assert reissued["feasible"] is False
    assert reissued["scan_stale"] is False  # freshly judged against new state

    # Fresh readings restore the plan on another reissue.
    _report_clear_many(client, clock, ("CH1", "CH2", "CH3"))
    recovered = client.post(f"/plans/{plan['plan_id']}/reissue").json()
    assert recovered["use_scan"] is True
    assert recovered["feasible"] is True
    assert len(recovered["steps"]) == 3


def test_plan_without_scan_option_is_unchanged_by_readings(client, clock):
    _setup(client)
    # Signal on the only buffer channel is irrelevant without use_scan.
    client.post("/scan/readings", json={"readings": [
        _reading("CH3", "stage_mouth", clock.now - timedelta(seconds=2)),
        _reading("CH3", "side_stage", clock.now - timedelta(seconds=2),
                 signal=True),
    ]})
    plan = client.post("/plans").json()
    assert plan["use_scan"] is False
    assert plan["feasible"] is True
    assert len(plan["steps"]) == 3
    assert plan["scan_stale"] is False
    assert plan["enterable_channels"] is None
    assert plan["judgement_at"] is None


def test_entire_plan_judged_at_one_instant(client, clock):
    _setup(client)
    # CH3 sample is 30 s old, CH1/CH2 are 10 s old; at issue all are valid.
    _report_clear(client, clock, "CH3", sampled=clock.now - timedelta(
        seconds=30))
    _report_clear_many(client, clock, ("CH1", "CH2"), sampled=clock.now
                       - timedelta(seconds=10))

    plan = client.post("/plans", json={"use_scan": True}).json()
    assert plan["enterable_channels"] == ["CH1", "CH2", "CH3"]
    judgement = datetime.fromisoformat(
        plan["judgement_at"].replace("Z", "+00:00")
    )
    # The frozen judgement is one UTC instant for the whole plan.
    assert plan["judgement_at"].endswith("Z")

    # At judgement + 25 s: CH3 sample is 55 s old (still valid) -> unchanged.
    clock.now = judgement + timedelta(seconds=25)
    assert client.get(f"/plans/{plan['plan_id']}").json()[
        "scan_stale"] is False

    # At judgement + 31 s: CH3 sample has reached 61 s -> set shrinks.
    clock.now = judgement + timedelta(seconds=31)
    fetched = client.get(f"/plans/{plan['plan_id']}").json()
    assert fetched["scan_stale"] is True
    # CH1/CH2 samples only reached 41 s but judged, not dropped, at issue.
    assert fetched["enterable_channels"] == ["CH1", "CH2", "CH3"]


def test_reissue_empty_body_keeps_scan_option(client, clock):
    _setup(client)
    _report_clear_many(client, clock, ("CH1", "CH2", "CH3"))
    plan = client.post("/plans", json={"use_scan": True}).json()

    # Explicit empty body must not silently drop the scan option.
    reissued = client.post(f"/plans/{plan['plan_id']}/reissue", json={}).json()
    assert reissued["use_scan"] is True

    # An explicit override still wins.
    plain = client.post(f"/plans/{plan['plan_id']}/reissue",
                        json={"use_scan": False}).json()
    assert plain["use_scan"] is False
