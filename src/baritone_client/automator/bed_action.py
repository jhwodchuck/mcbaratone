"""Bounded bed use with proof that this player slept and woke up."""

from __future__ import annotations

from math import dist
from typing import Any, Callable

from ..common.home_respawn import _chat_cursor, _position
from ..observability import emit_diagnostic

_OVERWORLD = "minecraft:overworld"


def _sleeping(state: dict) -> bool | None:
    if state.get("dimension") != _OVERWORLD or state.get("is_dead") is not False:
        return None
    if "is_sleeping" in state:
        value = state["is_sleeping"]
        return value if isinstance(value, bool) else None
    # Older bridges expose the Minecraft 26.2 GUI class via get_state.
    # get_screen reports the inventory menu, which doesn't change in bed.
    return {"InBedChatScreen": True, "none": False}.get(state.get("screen"))


def _read_state(dispatch: Callable) -> dict:
    # A transient disconnect should not strand the player in bed.
    try:
        return dispatch("get_state", {})
    except Exception:
        return dispatch("get_state", {})


def _observe(client: Any, cursor: int | None, sleep: Callable[[float], None]) -> str:
    from .storm_rest import SLEEP_WAIT, _refusal

    dispatch = client.transport.dispatch
    samples = 0
    for _ in range(int(SLEEP_WAIT)):
        sleep(1.0)
        state = _read_state(dispatch)
        sleeping = _sleeping(state)
        if sleeping is None:
            return "sleep state unavailable"
        if sleeping:
            samples += 1
            if samples == 1:
                source = "is_sleeping" if "is_sleeping" in state else "InBedChatScreen"
                emit_diagnostic("bed_entered", evidence=source)
        elif samples:
            emit_diagnostic("bed_exited", sleeping_samples=samples, wake_requested=False)
            return "" if samples >= 2 else "sleep interrupted"
        elif reason := _refusal(client, cursor):
            return reason
    if not samples:
        return "sleep not observed"
    # Other players may still be awake. Closing a menu doesn't send STOP_SLEEPING.
    if "is_sleeping" not in state:
        return "wake unverified on legacy bridge"
    try:
        dispatch("wake_up", {})
    except Exception:
        pass  # The request may have reached the server. Observe before deciding.
    for _ in range(4):
        sleep(0.5)
        if _sleeping(_read_state(dispatch)) is False:
            emit_diagnostic("bed_exited", sleeping_samples=samples, wake_requested=True)
            return "" if samples >= 2 else "sleep interrupted"
    return "wake unverified"


def lie_down(client: Any, bed: tuple[int, int, int], sleep: Callable[[float], None]) -> str:
    """Return an empty reason only for observed sustained sleep followed by waking."""
    from .storm_rest import MIN_HEALTH, _ground_threat

    dispatch = client.transport.dispatch
    try:
        if _ground_threat(client):
            return "ground threat or unreadable surroundings"
        target = dict(zip("xyz", bed))
        block = dispatch("get_block", target).get("id", "")
        if not block.startswith("minecraft:") or not block.endswith("_bed"):
            return "bed missing"
        cursor = _chat_cursor(client)
        state = _read_state(dispatch)
        here = _position(state)
        if (
            _sleeping(state) is not False
            or state.get("screen", "none") != "none"
            or not float(state.get("health", 0)) >= MIN_HEALTH
            or state.get("on_fire") or state.get("eyes_in_water")
            or here is None or not dist(here, bed) <= 4
        ):
            return "unsafe or out of reach"
        if state.get("can_sleep_here") is False:
            return "sleep window closed"
        dispatch("look_at", {"x": bed[0] + 0.5, "y": bed[1] + 0.3, "z": bed[2] + 0.5})
        try:
            dispatch("interact_block", dict(target, expected_dimension=_OVERWORLD, expected_block=block))
        except Exception:
            # An uncertain receipt is not permission to interact twice.
            if _sleeping(_read_state(dispatch)) is not True:
                return "bed interaction unverified"
        return _observe(client, cursor, sleep)
    except Exception as exc:
        return f"sleep unverified ({type(exc).__name__})"
