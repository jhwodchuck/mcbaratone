"""Keep a covered pearl watch from becoming an incidental melee pursuit."""

from contextlib import contextmanager
import math
from threading import Lock

from .defense import AttackStyle, DefenseDecision, DefenseMode, assess_threats
from .tasks import (IncrementalProgressRequired, PacingHoldRequired, PlayerDeathDetected,
                    ProgressRecoveryRequired, SurvivalRecoveryRequired)
from .airborne_threat_confirmation import _complete, _number, _vector

_LOCK = Lock()
_WATCHES = {}
_GROUND = frozenset({"zombie", "zombie_villager", "husk", "spider", "cave_spider", "silverfish", "endermite"})


def _session(client):
    transport = getattr(client, "transport", None)
    return id(transport if transport is not None else client)


@contextmanager
def guard_watch(client, center, covered):
    """Publish the watch to both the foreground and ambient defense threads.

    Hold no input lock while watching. The normal survival system must remain
    able to shield, attack, or flee, even while the foreground loop sleeps.
    """
    key = _session(client)
    token = object()
    with _LOCK:
        _WATCHES.setdefault(key, {})[token] = client, tuple(center), covered
    try:
        yield
    finally:
        with _LOCK:
            del _WATCHES[key][token]
            if not _WATCHES[key]:
                del _WATCHES[key]


def incidental(client, snapshot, assessments=None, *, target=None):
    """Admit only one observed, out-of-reach, non-closing ground mob."""
    with _LOCK:
        active = _WATCHES.get(_session(client))
        if not active or len(active) != 1:
            return False
        token, (owner, center, covered) = next(iter(active.items()))
    try:
        if (not _complete(snapshot) or snapshot["radius"] < 16 or snapshot.get("error")
                or snapshot.get("complete") is False or snapshot.get("snapshot_valid") is False
                or snapshot.get("success") is False or snapshot.get("serialization_errors")):
            return False
        state = snapshot["player"]
        here = _vector(state["position"])
        if (not here or tuple(map(math.floor, here)) != center
                or tuple(state["block_position"][k] for k in "xyz") != center
                or state.get("is_on_ground") is not True or state.get("is_pathing") is not False
                or state.get("dimension") not in ("minecraft:overworld", "minecraft:the_nether")
                or state.get("on_fire") is not False or state.get("eyes_in_water") is not False
                or state.get("is_dead") is not False or not 16 <= _number(state["health"]) <= 20
                or not 14 <= _number(state["food_level"]) <= 20
                or _vector(state["velocity"]) is None):
            return False
        if assessments is None:
            assessments = assess_threats(snapshot["entities"], state)
        if len(assessments) != 1:
            return False
        primary = assessments[0]
        mob = primary.entity
        if target is not None and (target.get("id") != mob["id"] or target.get("type") != mob["type"]):
            return False
        there = _vector(mob["position"])
        distance = _number(mob["distance"])
        if (primary.style is not AttackStyle.MELEE or primary.always_evade or primary.entity_type not in _GROUND
                or mob.get("type") != "minecraft:" + primary.entity_type
                or mob.get("is_aggressive") is not False or type(mob.get("can_see_player")) is not bool
                or any(mob.get(k) is not None for k in ("target_id", "target_uuid", "target_type"))
                or any(mob.get(k, False) is not False for k in ("is_attacking", "angry_at_player", "hostile"))
                or not there or _vector(mob["velocity"]) is None or not 4.5 <= distance <= snapshot["radius"]
                or math.dist(here, there) < 4.5 or abs(math.dist(here, there) - distance) > .25
                or not math.isfinite(primary.closing_speed) or primary.closing_speed > .1):
            return False
        if covered(owner, center) is not True:
            return False
        with _LOCK:
            return token in _WATCHES.get(_session(client), {}) and len(active) == 1
    except (PlayerDeathDetected, SurvivalRecoveryRequired, ProgressRecoveryRequired,
            IncrementalProgressRequired, PacingHoldRequired):
        raise
    except (ValueError, TypeError, KeyError, AttributeError, RuntimeError, OSError, OverflowError):
        return False


def hold_watch(client, decision, snapshot, assessments):
    if decision.mode is DefenseMode.ENGAGE and incidental(client, snapshot, assessments):
        return DefenseDecision(DefenseMode.ALERT, "watching melee mob from verified pearl shelter", decision.primary)
    return decision
