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
#: A hostile out of sight this long is forgotten. The scheduler and the
#: defence each see a different subset, and the scheduler alone may look only
#: once a cycle, so absence from one call is no proof it left.
FORGET_SECONDS = 300.0
_KEY = "_standoff_tracker"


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


def hold_alerts(client: Any, decision: Any, state: Any, assessments: Any):
    """Every post-decision hold: verified shelter first, then a standoff."""
    from . import sheltered_alert

    decision = sheltered_alert.hold_sheltered_alert(client, decision, state, assessments)
    return hold_standoff_alert(client, decision, state, assessments)


def reaching_threats(client: Any, entities: Iterable[Any], state: Any, *, now: Optional[float] = None) -> list:
    """Hostiles that can reach the bot and are not standing off: what blocks local work."""
    from .combat import _threat_can_reach_player
    from .defense import assess_threats

    threats = [threat for threat in assess_threats(entities, state) if _threat_can_reach_player(threat.entity, state)]
    standing = observe(client, threats, state, now=now)
    return [threat for threat in threats if _uid(threat) not in standing]


__all__ = ["CLOSE", "DRIFT", "STANDOFF_SECONDS", "hold_alerts", "hold_standoff_alert", "observe", "reaching_threats"]
