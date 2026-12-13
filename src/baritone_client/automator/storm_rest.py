"""Go to bed when phantoms come, instead of fleeing something that flies.

In a world whose daylight cycle is paused at noon (game rule
``advance_time`` off) there is no night: phantoms arrive only in
thunderstorms, which are also the only time a bed works. A player who never
sleeps draws them in every storm. Live A1 2026-12-13 logged 362 phantom
evasions in one stormy hour; running from a flyer gains nothing.

Phantoms do not count as monsters for the bed check. With every online player
in bed the storm ends, and phantoms burn in the returning daylight. Lying down
also resets the insomnia timer that spawns them at all. Any other hostile
near the bed still blocks sleep, and ordinary defence then runs as before.
"""

from __future__ import annotations

import time
from math import hypot
from typing import Any, Callable, Optional, Tuple

PHANTOM = "phantom"
#: Walk to the bed only from this close; phantoms strike on the way.
BED_REACH = 24.0
MIN_HEALTH = 8.0
#: Every player asleep for 100 ticks (5 s) ends the storm.
SLEEP_WAIT = 8.0
#: One attempt per minute, whatever its outcome.
RETRY_SECONDS = 60.0
#: Translation keys and English text for each refusal the game can send.
REFUSALS = (
    ("monsters nearby", ("block.minecraft.bed.not_safe", "monsters nearby")),
    ("no storm", ("block.minecraft.bed.no_sleep", "only at night")),
    ("too far", ("block.minecraft.bed.too_far_away", "too far away")),
    ("obstructed", ("block.minecraft.bed.obstructed", "obstructed")),
    ("occupied", ("block.minecraft.bed.occupied", "occupied")),
)
_LAST_ATTEMPT = "_storm_rest_last_attempt"

Result = Tuple[bool, str, int, int]


def home_bed(state: Any) -> Optional[Tuple[int, int, int]]:
    """The verified home bed recorded by home respawn, if any."""
    from ..common.home_respawn import HOME_RESPAWN_KEY, _custom, _xyz

    record = _custom(state).get(HOME_RESPAWN_KEY)
    return _xyz(record.get("bed")) if isinstance(record, dict) else None


def phantoms_near(client: Any, radius: int = 32) -> int:
    """Count live phantoms; an unreadable scan counts as none."""
    from ..common.combat import get_nearby_entities
    from ..common.combat_targeting import normalize_mob_type

    try:
        entities = get_nearby_entities(client, radius=radius, raise_on_error=True)
    except Exception:
        return 0
    return sum(1 for e in entities if normalize_mob_type(e.get("type")) == PHANTOM)


def _ground_threat(client: Any) -> bool:
    """Any hostile other than a phantom close enough to need defence."""
    from ..common.combat import get_nearby_entities
    from ..common.combat_targeting import normalize_mob_type
    from ..common.defense import assess_threats

    try:
        entities = get_nearby_entities(client, radius=16, raise_on_error=True)
        state = client.transport.dispatch("get_state", {})
    except Exception:
        return True
    ground = [e for e in entities if normalize_mob_type(e.get("type")) != PHANTOM]
    return any(threat.distance <= 10.0 for threat in assess_threats(ground, state))


def _refusal(client: Any, cursor: Optional[int]) -> str:
    if cursor is None:
        return ""
    try:
        data = client.transport.dispatch(
            "get_events", {"after_seq": cursor, "type": "chat", "limit": 50}
        )
    except Exception:
        return ""
    for event in data.get("events", []):
        message = str((event.get("data") or {}).get("message", "")).lower()
        for reason, markers in REFUSALS:
            if any(marker in message for marker in markers):
                return reason
    return ""


def _walk_to_bed(client: Any, bed: Tuple[int, int, int]) -> bool:
    """Walk to the bed, defending only against hostiles that are not phantoms."""
    from ..common.combat import defend_or_flee
    from ..common.navigation import goto

    def defend() -> bool:
        return _ground_threat(client) and bool(
            defend_or_flee(client, allow_safe_recovery_movement=True)
        )

    return goto(client, *bed, timeout=25, check_interval=0.5, tolerance=2.0, on_defense=defend)


def _lie_down(client: Any, bed: Tuple[int, int, int], sleep: Callable[[float], None]) -> str:
    """Use the bed and wait out the sleep; return a refusal reason or ""."""
    from ..common.home_respawn import _chat_cursor

    cursor = _chat_cursor(client)
    client.transport.dispatch("look_at", {"x": bed[0] + 0.5, "y": bed[1] + 0.3, "z": bed[2] + 0.5})
    client.transport.dispatch("interact_block", {"x": bed[0], "y": bed[1], "z": bed[2]})
    waited = 0.0
    try:
        while waited < SLEEP_WAIT:
            sleep(1.0)
            waited += 1.0
            if reason := _refusal(client, cursor):
                return reason
        return ""
    finally:
        try:
            client.transport.dispatch("close_screen", {})  # out of bed if others are awake
        except Exception:
            pass


def rest_from_phantoms(
    client: Any,
    state: Any,
    *,
    now: Optional[float] = None,
    sleep: Callable[[float], None] = time.sleep,
) -> Optional[Result]:
    """Sleep in the home bed when phantoms are about; None when not applicable."""
    from ..common.combat_action import exclusive_combat_action
    from ..common.home_respawn import _is_bed, _position

    current = time.monotonic() if now is None else float(now)
    last = getattr(client, _LAST_ATTEMPT, None)
    if isinstance(last, (int, float)) and current - last < RETRY_SECONDS:
        return None
    bed = home_bed(state)
    if bed is None:
        return None
    try:
        live = client.transport.dispatch("get_state", {})
    except Exception:
        return None
    here = _position(live) if isinstance(live, dict) else None
    if (
        here is None
        or bool(live.get("is_dead"))
        or "overworld" not in str(live.get("dimension", ""))
        or float(live.get("health", 0) or 0) < MIN_HEALTH
        or hypot(here[0] - bed[0], here[2] - bed[2]) > BED_REACH
    ):
        return None
    before = phantoms_near(client)
    if before == 0:
        return None
    setattr(client, _LAST_ATTEMPT, current)
    with exclusive_combat_action(client, blocking=False) as acquired:
        if not acquired:
            return None
        if not _is_bed(client, bed):
            detail = f"home bed at {bed} is missing"
        elif not _walk_to_bed(client, bed):
            detail = f"could not reach the home bed at {bed}"
        elif reason := _lie_down(client, bed, sleep):
            detail = f"bed at {bed} refused sleep ({reason})"
        else:
            after = phantoms_near(client)
            detail = f"slept in the home bed with {before} phantom(s) about; {after} left"
            print(f"STORM REST: {detail}")
            return True, detail, before, after
    print(f"STORM REST: {detail}")
    return False, detail, before, before


__all__ = ["BED_REACH", "REFUSALS", "home_bed", "phantoms_near", "rest_from_phantoms"]
