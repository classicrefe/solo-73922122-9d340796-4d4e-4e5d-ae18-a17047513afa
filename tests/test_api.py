"""End-to-end API tests against an in-process TestClient + temp SQLite."""


def _setup_swap(client, occupied=(), groups=()):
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
    for g in groups:
        client.post("/forbidden-groups", json={"channels": list(g)})


def test_health_and_empty_status(client):
    assert client.get("/health").json() == {"status": "ok"}
    body = client.get("/status").json()
    assert body["state_version"] == 1
    assert body["mic_count"] == 0


def test_swap_plan_is_three_steps_and_executable(client):
    _setup_swap(client)
    r = client.post("/plans")
    assert r.status_code == 201
    plan = r.json()
    assert plan["feasible"] is True
    assert plan["stale"] is False
    assert len(plan["steps"]) == 3

    # Execute the plan through the same endpoint the engineer uses.
    for step in plan["steps"]:
        mv = client.post(f"/mics/{step['mic_id']}/move",
                         json={"to_channel": step["to_channel"]})
        assert mv.status_code == 200, mv.text

    mics = {m["name"]: m for m in client.get("/mics").json()}
    assert mics["M1"]["current_channel"] == "CH2"
    assert mics["M2"]["current_channel"] == "CH1"

    # Now the goal is already reached -> zero-step plan.
    again = client.post("/plans").json()
    assert again["feasible"] is True and again["steps"] == []


def test_plan_goes_stale_after_live_change_and_reissue(client):
    _setup_swap(client)
    plan = client.post("/plans").json()
    version_at_issue = plan["state_version"]

    # Engineer registers a real move while the desk is being worked.
    client.post("/mics/1/move", json={"to_channel": "CH3"})

    fetched = client.get(f"/plans/{plan['plan_id']}").json()
    assert fetched["stale"] is True
    assert fetched["current_version"] > version_at_issue

    # Reissue recomputes against the new live state.
    reissued = client.post(f"/plans/{plan['plan_id']}/reissue").json()
    assert reissued["stale"] is False
    assert reissued["feasible"] is True
    # M1 already moved to CH3; finish the swap in 2 moves.
    assert len(reissued["steps"]) == 2


def test_external_occupancy_update_invalidates_plan_and_can_make_unsolvable(client):
    _setup_swap(client)
    plan = client.post("/plans").json()
    assert plan["feasible"] is True

    # Outside users take every spare buffer channel (CH3 and CH4).
    channels = {c["name"]: c for c in client.get("/channels").json()}
    for name in ("CH3", "CH4"):
        ch = channels[name]
        client.patch(f"/channels/{ch['id']}",
                     json={"externally_occupied": True})

    assert client.get(f"/plans/{plan['plan_id']}").json()["stale"] is True
    new_plan = client.post(f"/plans/{plan['plan_id']}/reissue").json()
    assert new_plan["feasible"] is False
    assert new_plan["reason"]

    # Free the buffers again -> solvable again.
    for name in ("CH3", "CH4"):
        ch = channels[name]
        client.patch(f"/channels/{ch['id']}",
                     json={"externally_occupied": False})
    recovered = client.post("/plans").json()
    assert recovered["feasible"] is True
    assert len(recovered["steps"]) == 3


def test_cannot_move_into_occupied_or_colliding_channel(client):
    _setup_swap(client, occupied=("CH4",))
    # CH4 externally occupied: move-in rejected.
    r = client.post("/mics/1/move", json={"to_channel": "CH4"})
    assert r.status_code == 409
    # Collision: M2 already holds CH2.
    r = client.post("/mics/1/move", json={"to_channel": "CH2"})
    assert r.status_code == 409
    # Unknown channel rejected.
    r = client.post("/mics/1/move", json={"to_channel": "CHX"})
    assert r.status_code == 400


def test_capacity_limits_five_mics_and_eight_channels(client):
    for i in range(1, 9):
        assert client.post("/channels", json={"name": f"C{i}"}).status_code == 201
    ninth = client.post("/channels", json={"name": "C9"})
    assert ninth.status_code == 409

    for i in range(1, 6):
        assert client.post("/mics", json={"name": f"MIC{i}"}).status_code == 201
    sixth = client.post("/mics", json={"name": "MIC6"})
    assert sixth.status_code == 409


def test_channel_referenced_by_mic_cannot_be_deleted(client):
    _setup_swap(client)
    ch1 = next(c for c in client.get("/channels").json()
               if c["name"] == "CH1")
    assert client.delete(f"/channels/{ch1['id']}").status_code == 409
    spare = next(c for c in client.get("/channels").json()
                 if c["name"] == "CH3")
    assert client.delete(f"/channels/{spare['id']}").status_code == 204


def test_forbidden_group_enforced_through_api(client):
    _setup_swap(client, groups=(("CH3", "CH4"),))
    plan = client.post("/plans").json()
    # CH4 free, so group never completes via CH3 alone; still feasible.
    assert plan["feasible"] is True
    # Now make both goal channels the forbidden pair.
    client.patch("/mics/1", json={"target_channel": "CH3"})
    client.patch("/mics/2", json={"target_channel": "CH4"})
    bad = client.post("/plans").json()
    assert bad["feasible"] is False
    assert "禁配组" in bad["reason"]


def test_invalid_channel_reference_rejected_on_mic_create(client):
    client.post("/channels", json={"name": "CH1"})
    r = client.post("/mics", json={
        "name": "M1", "current_channel": "CH1", "target_channel": "CH9"
    })
    assert r.status_code == 400


def test_version_bumps_on_every_mutation(client):
    _setup_swap(client)
    v0 = client.get("/status").json()["state_version"]
    client.patch("/mics/1", json={"target_channel": "CH3"})
    v1 = client.get("/status").json()["state_version"]
    assert v1 == v0 + 1
    # No-op channel patch must not bump the version.
    ch = client.get("/channels").json()[0]
    client.patch(f"/channels/{ch['id']}",
                 json={"externally_occupied": ch["externally_occupied"]})
    assert client.get("/status").json()["state_version"] == v1
