"""Minimum-step channel-change planner.

Rules (from the theatre workflow):

* There are at most 5 microphones. Each mic has a current channel and a target
  channel. At most 8 candidate channels exist.
* One step moves exactly one mic to one other channel.
* After every step all mic channels must be distinct.
* After every step the set of channels held by the mics must not contain any
  complete forbidden group ("不能占齐任何禁配组").
* A channel that is occupied by an outside (external) user may keep being used
  by the mic that currently sits on it, but no mic may move *into* such a
  channel. External occupancy therefore only restricts move destinations and
  goal validity, not the starting state.
* Optionally the outside occupancy of channels is decided by fresh frequency
  scans instead: the caller passes a set of channels that are scan-verified
  enterable. A mic may then only move into a channel in that set; keeping the
  current channel and goal checks follow the same "keep but not enter" rule.
* Goal: every mic is on its target channel.
* If no sequence reaches the goal, the planner says so with an explicit reason.

The state space is tiny (permutations with <=5 mics over <=8 channels, at most
~ 8P5 = 6720 states), so plain breadth-first search gives the provably minimum
number of moves and needs no heuristic.
"""
from __future__ import annotations

from collections import deque
from dataclasses import dataclass
from typing import Optional

# Sentinel: use ``LiveState.externally_occupied`` for enterability.
_USE_STATE_OCCUPANCY = object()


@dataclass(frozen=True)
class LiveState:
    # Ordered mic ids and their display names.
    mic_ids: tuple[int, ...]
    mic_names: tuple[str, ...]
    # Current channel per mic (aligned with mic_ids); None = not on a channel.
    currents: tuple[Optional[str], ...]
    targets: tuple[Optional[str], ...]
    candidates: frozenset[str]
    externally_occupied: frozenset[str]
    forbidden_groups: tuple[frozenset[str], ...]


@dataclass
class PlanResult:
    feasible: bool
    reason: Optional[str]
    steps: list[dict]
    goal: Optional[tuple[Optional[str], ...]]


def _holds_forbidden_group(channels_held: frozenset[str], state: LiveState) -> bool:
    return any(group <= channels_held for group in state.forbidden_groups)


def _validate_goal(
    state: LiveState,
    blocked_channels: frozenset[str],
    blocked_label: str,
) -> Optional[str]:
    """Static checks that make the goal unreachable regardless of routing."""
    goal = list(state.targets)

    if any(t is None for t in goal):
        return "存在话筒未设置目标频道，无法成单"

    if len(set(goal)) != len(goal):
        return "目标频道有重复，各支话筒无法同时落在不同频道"

    unknown = {t for t in goal if t not in state.candidates}
    if unknown:
        return f"目标频道不在候选频道内: {sorted(unknown)}"

    # A blocked channel may be *kept* by the mic already sitting on it, but no
    # mic may move into one.
    blocked = [
        state.mic_names[i]
        for i, t in enumerate(goal)
        if t in blocked_channels and state.currents[i] != t
    ]
    if blocked:
        return f"目标频道{blocked_label}，不可换入: {sorted(blocked)}"

    if _holds_forbidden_group(frozenset(goal), state):
        return "目标频道占齐了某个禁配组，无解"

    return None


def plan(
    state: LiveState,
    enterable_channels=_USE_STATE_OCCUPANCY,
) -> PlanResult:
    """Find the minimum-step plan.

    ``enterable_channels`` defaults to "everything not externally occupied".
    When scan verification is used, pass the set of channels whose fresh
    per-point readings are all clear; only those may be entered.
    """
    if enterable_channels is _USE_STATE_OCCUPANCY:
        enterable = state.candidates - state.externally_occupied
        blocked_label = "被外场占用"
    else:
        enterable = frozenset(enterable_channels) & state.candidates
        blocked_label = "未通过扫频核对"

    blocked_channels = state.candidates - enterable

    reason = _validate_goal(state, blocked_channels, blocked_label)
    if reason is not None:
        return PlanResult(False, reason, [], None)

    goal_tuple = tuple(state.targets)
    start = tuple(state.currents)

    if start == goal_tuple:
        return PlanResult(True, None, [], goal_tuple)

    name_by_id = dict(zip(state.mic_ids, state.mic_names))

    # BFS over channel assignments. Each node stores the assignment plus the
    # first move that led into it, used to reconstruct the path.
    # parent[node] = (parent_node, move_dict)
    parent: dict[tuple[Optional[str], ...],
                 tuple[tuple[Optional[str], ...], dict]] = {start: (None, None)}  # type: ignore[arg-type]
    queue: deque[tuple[Optional[str], ...]] = deque([start])

    while queue:
        node = queue.popleft()
        occupied_now = frozenset(c for c in node if c is not None)

        for idx, mic_id in enumerate(state.mic_ids):
            from_channel = node[idx]
            for dest in state.candidates:
                if dest == from_channel:
                    continue
                # No two mics may share a channel.
                if dest in occupied_now:
                    continue
                # Blocked channels can only be kept, not entered.
                if dest not in enterable:
                    continue

                new_node = list(node)
                new_node[idx] = dest
                new_node = tuple(new_node)
                if new_node in parent:
                    continue

                held = frozenset(c for c in new_node if c is not None)
                if _holds_forbidden_group(held, state):
                    continue

                move = {
                    "step": 0,  # filled in during reconstruction
                    "mic_id": mic_id,
                    "mic_name": name_by_id[mic_id],
                    "from_channel": from_channel,
                    "to_channel": dest,
                }
                parent[new_node] = (node, move)

                if new_node == goal_tuple:
                    return PlanResult(
                        True, None, _reconstruct(parent, new_node), goal_tuple
                    )
                queue.append(new_node)

    constraint = (
        "不换入外场占用" if blocked_label == "被外场占用"
        else "不换入未通过扫频核对的频道"
    )
    return PlanResult(
        False,
        f"在“每步一支、频道互不相同、不占齐禁配组、{constraint}”约束下无法到达目标",
        [],
        None,
    )


def _reconstruct(parent, final_node) -> list[dict]:
    moves: list[dict] = []
    node = final_node
    while parent[node][0] is not None:
        prev, move = parent[node]
        moves.append(move)
        node = prev
    moves.reverse()
    for i, move in enumerate(moves, start=1):
        move["step"] = i
    return moves
