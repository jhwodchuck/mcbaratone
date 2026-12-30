"""Stop defending against hostiles that stay put and never get at the bot.

Live A1 2026-12-14 stood for 90+ minutes at full health on a cave ledge.
Three zombies were in a water pool 6-7 m away and 2 blocks down; neither
side could reach the other. Every 1.5 s the defence chose to evade, found
no escape route, and "defended in place" without pursuit: 2137 DEFENSE lines
in 40 minutes. The scheduler counted the zombies as near, so no other work
ran at all.

A hostile is *standing off* once it has been watched for
``STANDOFF_SECONDS`` without moving more than ``DRIFT`` blocks from where it
was first seen, while staying farther than ``CLOSE``, and the bot has lost no
health meanwhile. The defence then holds an alert instead of evading, and
local work no longer counts it. It counts again at once if it moves, comes
within ``CLOSE``, or the bot is hurt; the defence that runs on every
movement tick still watches it.
"""

from __future__ import annotations

import math
import time
from typing import Any, Dict, Iterable, Optional, Set, Tuple

STANDOFF_SECONDS = 180.0
DRIFT = 2.0
CLOSE = 5.0
REACH = 4.5
#: A melee mob farther above or below than this is left to come to the bot.
LEVEL_RISE = 2.0
#: A hostile out of sight this long is forgotten. The scheduler and the
#: defence each see a different subset, and the scheduler alone may look only
#: once a cycle, so absence from one call is no proof it left.
FORGET_SECONDS = 300.0
_KEY = "_standoff_tracker"
_WATCH = "_off_level_watch"


def _tracker(client: Any) -> Dict[str, Any]:
    tracker = getattr(client, _KEY, None)
    if not isinstance(tracker, dict):
        tracker = {"seen": {}, "health": None}
        try:
            setattr(client, _KEY, tracker)
        except (AttributeError, TypeError):
            pass
    return tracker


def _position(entity: Any) -> Optional[Tuple[float, float, float]]:
    position = entity.get("position") if isinstance(entity, dict) else None
    source = position if isinstance(position, dict) else entity
    try:
        point = tuple(float(source[axis]) for axis in ("x", "y", "z"))
    except (KeyError, TypeError, ValueError):
        return None
    return point if all(math.isfinite(v) for v in point) else None


def _health(state: Any) -> Optional[float]:
    try:
        value = float((state or {}).get("health"))
    except (TypeError, ValueError, AttributeError):
        return None
    return value if math.isfinite(value) else None


def observe(client: Any, assessments: Iterable[Any], state: Any, *, now: Optional[float] = None) -> Set[Any]:
    """Update the watch on each hostile; return the ids of those standing off."""
    current = time.monotonic() if now is None else float(now)
    tracker = _tracker(client)
    health, floor = _health(state), tracker["health"]
    if health is None or (floor is not None and health < floor):
        tracker["seen"] = {}  # hurt (or unknown): nothing is harmless any more
    tracker["health"] = health
    seen, standing = tracker["seen"], set()
    kept = {uid: entry for uid, entry in seen.items() if current - entry[2] <= FORGET_SECONDS}
    for threat in assessments:
        entity = getattr(threat, "entity", None) or {}
        uid = entity.get("uuid") or entity.get("id")
        where = _position(entity)
        if uid is None or where is None:
            continue
        since, anchor, _last = kept.get(uid, (current, where, current))
        if getattr(threat, "distance", 0.0) <= CLOSE or math.dist(where, anchor) > DRIFT:
            since, anchor = current, where
        kept[uid] = (since, anchor, current)
        if current - since >= STANDOFF_SECONDS:
            standing.add(uid)
    tracker["seen"] = kept
    return standing


def _uid(threat: Any) -> Any:
    entity = getattr(threat, "entity", None) or {}
    return entity.get("uuid") or entity.get("id")


def hold_standoff_alert(client: Any, decision: Any, state: Any, assessments: Any, *, now: Optional[float] = None):
    """Watch, rather than evade or engage, when every hostile is standing off."""
    from .defense import DefenseDecision, DefenseMode

    threats = list(assessments or ())
    standing = observe(client, threats, state, now=now)
    if decision.mode not in (DefenseMode.EVADE, DefenseMode.ENGAGE) or not threats:
        return decision
    if any(_uid(threat) not in standing for threat in threats):
        return decision
    return DefenseDecision(DefenseMode.ALERT, "hostiles standing off out of reach; watching", decision.primary)


def off_level(entity: Any, state: Any) -> bool:
    """Whether a melee mob out of reach is more than ``LEVEL_RISE`` above or below.

    Live A1 2026-12-30: three deaths in thirty minutes began with the bot, at
    full health, going after a zombie four or five blocks down in a cave below
    the crop field. It arrived among more mobs, with no way out.

    Drowned are never off level: they throw tridents from where they stand.
    Nor is a mob without a profile: a new kind of archer would be one.
    """
    from .defense import AttackStyle, _profile_for, normalize_entity_type

    there, here = _position(entity), _position((state or {}).get("block_position") or state)
    if there is None or here is None or normalize_entity_type(entity.get("type")) == "drowned":
        return False
    # Read the profile, not the assessment: a mob that fell out of sight is no
    # longer assessed as a threat, and following it is the same mistake.
    profile = _profile_for(entity.get("type"))
    try:
        distance = float(entity.get("distance", math.inf))
    except (TypeError, ValueError):
        return False
    return (profile is not None and profile.style == AttackStyle.MELEE
            and distance >= REACH and abs(there[1] - here[1]) > LEVEL_RISE)


def hold_off_level_alert(client: Any, decision: Any, state: Any, assessments: Any):
    """Watch a lone melee mob on another level instead of going to it; it can come."""
    from .defense import DefenseDecision, DefenseMode

    threats, watched = list(assessments or ()), None
    stalled = decision.mode is DefenseMode.EVADE and decision.reason.startswith("threat stalled")
    if (len(threats) == 1 and (stalled or decision.mode in (DefenseMode.ENGAGE, DefenseMode.ALERT))
            and off_level(threats[0].entity, state)):
        watched = (_uid(threats[0]), dict((state or {}).get("block_position") or state))
        if decision.mode is not DefenseMode.ALERT:
            decision = DefenseDecision(
                DefenseMode.ALERT, "hostile on another level; not chasing it", decision.primary)
    try:
        setattr(client, _WATCH, watched)
    except (AttributeError, TypeError):
        pass
    return decision


def without_watched(client: Any, threats: list, state: Any = None) -> list:
    """Drop the one mob the defence chose to leave on another level.

    It would otherwise hold off chests, shelter and every local job for as
    long as it wanders in a cave below. It counts again the moment it is in
    reach, on this level, joined by another, or judged differently.
    An unaware creeper far below is dropped as well.
    """
    from .hidden_below import without_hidden

    threats = without_hidden(client, threats, state)
    watched = getattr(client, _WATCH, None)
    if (isinstance(watched, tuple) and len(threats) == 1 and _uid(threats[0]) == watched[0]
            and off_level(threats[0].entity, state or watched[1])):
        return []
    return threats


def hold_alerts(client: Any, decision: Any, state: Any, assessments: Any):
    """Every post-decision hold: a deep cave, shelter, another level, then a standoff."""
    from . import hidden_below, sheltered_alert

    decision = hidden_below.hold_deep_alert(client, decision, state, assessments)
    decision = sheltered_alert.hold_sheltered_alert(client, decision, state, assessments)
    decision = hold_off_level_alert(client, decision, state, assessments)
    return hold_standoff_alert(client, decision, state, assessments)


def reaching_threats(client: Any, entities: Iterable[Any], state: Any, *, now: Optional[float] = None) -> list:
    """Hostiles that can reach the bot and are not standing off: what blocks local work."""
    from .combat import _threat_can_reach_player
    from .defense import assess_threats

    threats = [threat for threat in assess_threats(entities, state) if _threat_can_reach_player(threat.entity, state)]
    standing = observe(client, threats, state, now=now)
    return without_watched(client, [threat for threat in threats if _uid(threat) not in standing], state)


__all__ = ["CLOSE", "DRIFT", "LEVEL_RISE", "STANDOFF_SECONDS", "hold_alerts", "hold_off_level_alert",
           "hold_standoff_alert", "observe", "off_level", "reaching_threats",
           "without_watched"]
