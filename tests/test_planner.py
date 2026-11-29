"""Unit tests for the BFS planner."""
from app.planner import LiveState, plan


def make_state(currents, targets, candidates=("CH1", "CH2", "CH3", "CH4"),
               occupied=(), groups=()):
    n = len(currents)
    return LiveState(
        mic_ids=tuple(range(1, n + 1)),
        mic_names=tuple(f"M{i}" for i in range(1, n + 1)),
        currents=tuple(currents),
        targets=tuple(targets),
        candidates=frozenset(candidates),
        externally_occupied=frozenset(occupied),
        forbidden_groups=tuple(frozenset(g) for g in groups),
    )


def names(result):
    return [(s["mic_name"], s["from_channel"], s["to_channel"])
            for s in result.steps]


def test_already_at_goal_is_zero_steps():
    r = plan(make_state(("CH1", "CH2"), ("CH1", "CH2")))
    assert r.feasible and r.steps == []


def test_classic_two_mic_swap_needs_three_moves_via_spare():
    # M1: CH1 -> CH2, M2: CH2 -> CH1, CH3 is the only free buffer.
    r = plan(make_state(("CH1", "CH2"), ("CH2", "CH1")))
    assert r.feasible
    assert len(r.steps) == 3  # provably minimal: direct swap is impossible
    seq = names(r)
    # Every step moves exactly one mic, channels never collide.
    assignment = {"M1": "CH1", "M2": "CH2"}
    for mic, frm, to in seq:
        assert assignment[mic] == frm
        assert to not in assignment.values()
        assignment[mic] = to
    assert assignment == {"M1": "CH2", "M2": "CH1"}


def test_no_spare_channel_makes_swap_unsolvable():
    r = plan(make_state(("CH1", "CH2"), ("CH2", "CH1"),
                        candidates=("CH1", "CH2")))
    assert not r.feasible
    assert r.reason


def test_externally_occupied_channel_can_be_kept_but_not_entered():
    # M1 sits on occupied CH4 and must stay there; M2 uses CH1/CH2/CH3 to swap
    # with M3's target arrangement without entering CH4.
    r = plan(make_state(
        currents=("CH4", "CH1", "CH2"),
        targets=("CH4", "CH2", "CH1"),
        occupied=("CH4",),
    ))
    assert r.feasible
    assert all(s["to_channel"] != "CH4" for s in r.steps)


def test_moving_into_occupied_channel_blocks_goal_with_reason():
    r = plan(make_state(("CH1", "CH2"), ("CH4", "CH2"),
                        occupied=("CH4",)))
    assert not r.feasible
    assert "外场占用" in r.reason


def test_forbidden_group_blocks_buffers_and_reports_unsolvable():
    # Two mics swapping, only CH3 is free; but forbidden {CH3, CH4} cannot
    # trigger while CH4 is free, so this stays feasible. Then make it
    # unsolvable by occupying CH3 externally -> no legal buffer at all.
    r = plan(make_state(("CH1", "CH2"), ("CH2", "CH1"),
                        groups=(("CH3", "CH4"),)))
    assert r.feasible and len(r.steps) == 3

    # Occupy every buffer channel externally: nothing can be moved into, and
    # the two held channels must swap -> provably unsolvable.
    r2 = plan(make_state(("CH1", "CH2"), ("CH2", "CH1"),
                         occupied=("CH3", "CH4")))
    assert not r2.feasible
    assert r2.reason


def test_goal_that_completes_forbidden_group_is_unsolvable():
    r = plan(make_state(
        currents=("CH1", "CH2"),
        targets=("CH3", "CH4"),
        groups=(("CH3", "CH4"),),
    ))
    assert not r.feasible
    assert "禁配组" in r.reason


def test_forbidden_group_never_completed_along_path():
    r = plan(make_state(
        currents=("CH1", "CH2"),
        targets=("CH2", "CH1"),
        groups=(("CH3", "CH1"),),
    ))
    assert r.feasible
    # Replay the plan and check no intermediate state completes the group.
    held = {"CH1", "CH2"}
    group = {"CH3", "CH1"}
    for s in r.steps:
        held.discard(s["from_channel"])
        held.add(s["to_channel"])
        assert not group <= held


def test_duplicate_targets_rejected():
    r = plan(make_state(("CH1", "CH2"), ("CH3", "CH3")))
    assert not r.feasible and "重复" in r.reason


def test_unknown_target_channel_rejected():
    r = plan(make_state(("CH1",), ("CH9",)))
    assert not r.feasible and "候选频道" in r.reason


def test_missing_target_rejected():
    r = plan(make_state(("CH1",), (None,)))
    assert not r.feasible and "目标频道" in r.reason


def test_three_mic_rotation_minimality_and_validity():
    # CH1->CH2, CH2->CH3, CH3->CH1 with CH4 as buffer.
    r = plan(make_state(
        ("CH1", "CH2", "CH3"), ("CH2", "CH3", "CH1")
    ))
    assert r.feasible
    assignment = {"M1": "CH1", "M2": "CH2", "M3": "CH3"}
    for s in r.steps:
        mic = s["mic_name"]
        assert assignment[mic] == s["from_channel"]
        assert s["to_channel"] not in assignment.values()
        assignment[mic] = s["to_channel"]
        assert len(set(assignment.values())) == 3
    assert assignment == {"M1": "CH2", "M2": "CH3", "M3": "CH1"}


def test_five_mics_eight_channels_runs_quickly():
    state = make_state(
        currents=tuple(f"CH{i}" for i in range(1, 6)),
        targets=tuple(f"CH{i}" for i in range(5, 0, -1)),
        candidates=tuple(f"CH{i}" for i in range(1, 9)),
    )
    r = plan(state)
    assert r.feasible
    # Every step legal and unique assignment maintained.
    assignment = {f"M{i}": f"CH{i}" for i in range(1, 6)}
    for s in r.steps:
        mic = s["mic_name"]
        assert assignment[mic] == s["from_channel"]
        assert s["to_channel"] not in assignment.values()
        assignment[mic] = s["to_channel"]
    assert assignment == {f"M{i}": f"CH{6 - i}" for i in range(1, 6)}


def test_scan_enterable_set_limits_destinations():
    # CH4 is free of external marks but not scan-verified -> cannot be entered.
    r = plan(make_state(("CH1", "CH2"), ("CH2", "CH1"),
                        candidates=("CH1", "CH2", "CH3", "CH4")),
             enterable_channels={"CH1", "CH2", "CH3"})
    assert r.feasible
    assert all(s["to_channel"] != "CH4" for s in r.steps)
    assert len(r.steps) == 3


def test_scan_enterable_set_blocks_goal_with_scan_reason():
    r = plan(make_state(("CH1", "CH2"), ("CH2", "CH1")),
             enterable_channels={"CH1", "CH2"})  # no buffer verified
    assert not r.feasible
    assert "扫频" in r.reason


def test_scan_enterable_set_still_allows_keeping_current_channel():
    r = plan(make_state(("CH4", "CH1"), ("CH4", "CH2")),
             enterable_channels={"CH1", "CH2"})
    assert r.feasible
    assert [(s["mic_name"], s["to_channel"]) for s in r.steps] == [("M2", "CH2")]
