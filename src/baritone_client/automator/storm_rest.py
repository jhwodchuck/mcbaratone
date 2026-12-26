"""Preventive sleep at night or in thunderstorms, with reactive phantom recovery."""

from __future__ import annotations

import time
from math import hypot
from typing import Any, Callable, Optional, Tuple

from ..observability import emit_diagnostic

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
    """Display count. Departure decisions distinguish failed reads below."""
    return _scan_phantoms(client, radius) or 0


def _scan_phantoms(client: Any, radius: int = 32) -> Optional[int]:
    from ..common.combat import get_nearby_entities
    from ..common.combat_targeting import normalize_mob_type

    try:
        entities = get_nearby_entities(client, radius=radius, raise_on_error=True)
    except Exception:
        return None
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

    return goto(client, *bed, timeout=25, check_interval=0.5, tolerance=2.0, radius=1, on_defense=defend)


def _live(client: Any) -> dict:
    try:
        data = client.transport.dispatch("get_state", {})
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _near(live: dict, bed) -> bool:
    from ..common.home_respawn import _position

    here = _position(live)
    return bool(bed and here and live.get("dimension") == "minecraft:overworld"
                and hypot(here[0] - bed[0], here[2] - bed[2]) <= BED_REACH
                and abs(here[1] - bed[1]) <= 12)


def _safe(live: dict) -> bool:
    health = live.get("health")
    return (live.get("is_dead") is False and type(health) in (int, float)
            and health >= MIN_HEALTH and not live.get("is_sleeping")
            and not live.get("on_fire") and not live.get("eyes_in_water"))


def _window(live: dict) -> str:
    if live.get("can_sleep_here") is not True:
        return ""
    return "thunderstorm" if live.get("is_thundering") else "night"


def _age(state) -> Optional[int]:
    from ..common.home_respawn import _custom

    last = _custom(state).get("last_verified_sleep")
    if type(last) in (float, int) and 0 < last <= time.time():
        return int(time.time() - last)
    return None


def _cooling(client, now: float) -> bool:
    last = getattr(client, _LAST_ATTEMPT, None)
    return type(last) in (int, float) and 0 <= now - last < RETRY_SECONDS


def sleep_due(client: Any, state: Any) -> str:
    """Offer rest on the first legal opportunity, before insomnia attracts phantoms."""
    bed = home_bed(state)
    live = _live(client) if bed else {}
    window = _window(live)
    age = _age(state)
    if not bed:
        reason = "no_home_bed"
    elif not live:
        reason = "unreadable_state"
    elif not _near(live, bed):
        reason = "away_from_bed"
    elif not _safe(live):
        reason = "unsafe"
    elif not window:
        reason = "window_closed" if live.get("can_sleep_here") is False else "unknown_window"
    elif age is not None and age < 600:
        reason = "recent_sleep"
    elif _cooling(client, time.monotonic()):
        reason = "retry_delay"
    elif _ground_threat(client):
        reason = "ground_threat_or_unreadable"
    else:
        reason = "due"
    key = (reason, window)
    previous = getattr(client, "_sleep_status", None)
    if not isinstance(previous, tuple) or previous[:2] != key or time.monotonic() - previous[2] >= 300:
        emit_diagnostic("sleep_status", reason=reason, window=window, age_s=age,
                        world_time=live.get("world_time"), thundering=live.get("is_thundering"))
        if hasattr(client, "__dict__"):
            client._sleep_status = (*key, time.monotonic())
    return window if reason == "due" else ""


def defer_mining(client: Any, state: Any) -> bool:
    bed = home_bed(state)
    if not bed:
        return False
    from ..common.home_respawn import _position

    live = _live(client)
    if _position(live) is None or live.get("dimension") != "minecraft:overworld":
        emit_diagnostic("sleep_mining_hold", reason="unreadable_or_wrong_dimension")
        return True
    if not _near(live, bed):
        return False
    count = _scan_phantoms(client)
    if count is None or count or sleep_due(client, state):
        reason = "unreadable_scan" if count is None else ("phantoms" if count else "sleep_due")
        emit_diagnostic("sleep_mining_hold", reason=reason, phantoms=count)
        return True
    return False


def _attempt(client, state, bed, before, trigger, current, sleep) -> Result:
    from ..common.combat_action import exclusive_combat_action
    from ..common.home_respawn import _custom, _is_bed
    from .bed_action import lie_down

    emit_diagnostic("sleep_attempt", trigger=trigger, before=before, age_s=_age(state))
    after = before
    success = False
    with exclusive_combat_action(client, blocking=False) as acquired:
        if not acquired:
            setattr(client, _LAST_ATTEMPT, current - RETRY_SECONDS + 5)
            detail = "controls busy"
        else:
            setattr(client, _LAST_ATTEMPT, current)
            try:
                if not _is_bed(client, bed):
                    detail = f"home bed at {bed} is missing"
                elif not _walk_to_bed(client, bed):
                    detail = f"could not reach the home bed at {bed}"
                elif reason := lie_down(client, bed, sleep):
                    detail = f"bed at {bed} refused sleep ({reason})"
                else:
                    _custom(state)["last_verified_sleep"] = time.time()
                    success = True
                    after = phantoms_near(client)
                    detail = f"slept in the home bed with {before} phantom(s) about; {after} left"
            except Exception as exc:
                detail = f"bed action failed ({type(exc).__name__})"
    emit_diagnostic("sleep_outcome", trigger=trigger, success=success, detail=detail,
                    before=before, after=after, age_s=_age(state))
    print(f"STORM REST: {detail}")
    return success, detail, before, after


def run_sleep(client: Any, state: Any) -> Result:
    trigger = sleep_due(client, state)
    bed = home_bed(state)
    if not trigger or not bed:
        emit_diagnostic("sleep_outcome", success=False, detail="no longer due")
        return False, "sleep no longer due", 0, 0
    return _attempt(client, state, bed, phantoms_near(client), trigger, time.monotonic(), time.sleep)


def rest_from_phantoms(
    client: Any,
    state: Any,
    *,
    now: Optional[float] = None,
    sleep: Callable[[float], None] = time.sleep,
) -> Optional[Result]:
    """Reactive fallback for clients that cannot read a sleep window."""
    current = time.monotonic() if now is None else float(now)
    bed = home_bed(state)
    if not bed or _cooling(client, current):
        return None
    live = _live(client)
    if not _near(live, bed) or not _safe(live) or live.get("can_sleep_here") is False:
        return None
    before = phantoms_near(client)
    age = _age(state)
    if not before or (age is not None and age < 600) or _ground_threat(client):
        return None
    return _attempt(client, state, bed, before, "phantoms", current, sleep)
