"""The bot's own motion is not an approach by a creeper hidden far below it.

Live A1 2026-12-30: one creeper sat pinned in a cave 14 blocks under the
house for hours. Each time the bot hopped, stepped down or walked, its own
speed read as the creeper closing in at over 0.15 blocks a tick. The defence
cancelled the walk and ran: 35 times in a day, and the home chest was never
reached. The creeper had not moved 0.1 blocks.

The creeper is still assessed and its own motion still counts, but it is
watched rather than fled from. Any sign that it knows of the bot, a real fall
or missing evidence keeps the normal rule.
"""

from __future__ import annotations

import math
import time
from typing import Any, Dict, Mapping, Optional, Tuple

from .defense_evidence import DefenseDecision, DefenseMode
from .tasks import PlayerDeathDetected, SurvivalRecoveryRequired

#: Twice the six blocks at which a creeper's blast still hurts.
DEEP = 12.0
#: A hop, or a step down of one block. Anything more is a fall towards the mob.
HOP_FALL = 1.25
HOP_SPEED = 0.8
#: Closing speed at which ``choose_defense_action`` acts on a distant mob.
APPROACH = 0.15


def _vector(value: Any) -> Optional[Tuple[float, float, float]]:
    if not isinstance(value, Mapping):
        return None
    axes = tuple(value.get(axis) for axis in ("x", "y", "z"))
    if any(type(axis) not in (int, float) or not math.isfinite(axis) for axis in axes):
        return None
    return axes  # type: ignore[return-value]


def _keeps_its_height(state: Mapping[str, Any]) -> bool:
    velocity = _vector(state.get("velocity"))
    if velocity is None or abs(velocity[1]) > HOP_SPEED:
        return False
    if state.get("is_on_ground") is True:
        return True
    fallen = state.get("fall_distance")
    return (state.get("is_on_ground") is False and type(fallen) in (int, float)
            and 0 <= fallen <= HOP_FALL)


def _unaware(entity: Mapping[str, Any]) -> bool:
    return (entity.get("can_see_player") is False and entity.get("is_aggressive") is False
            and all(entity.get(key) is None for key in ("target_id", "target_uuid", "target_type"))
            and all(entity.get(key, False) is False
                    for key in ("is_attacking", "angry_at_player", "hostile")))


def is_hidden_below(entity: Mapping[str, Any], state: Mapping[str, Any]) -> bool:
    """A creeper far below that shows no sign of knowing the bot is there."""
    mob, player = _vector(entity.get("position")), _vector(state.get("position"))
    distance = entity.get("distance")
    return (entity.get("type") == "minecraft:creeper" and mob is not None and player is not None
            and _vector(entity.get("velocity")) is not None
            and type(distance) in (int, float) and math.isfinite(distance)
            and player[1] - mob[1] >= DEEP and abs(math.dist(mob, player) - distance) <= 0.25
            and _unaware(entity) and _keeps_its_height(state))


def approach_state(entity: Mapping[str, Any], state: Dict[str, Any]) -> Dict[str, Any]:
    """The player state to measure ``entity``'s closing speed against."""
    if not is_hidden_below(entity, state):
        return state
    return {**state, "velocity": {"x": 0.0, "y": 0.0, "z": 0.0}}


def _only_watched(threat: Any, state: Any) -> bool:
    """Hidden below, and not coming nearer by its own motion.

    Measured here: a scan made without the player's state reports no speed.
    """
    if not is_hidden_below(threat.entity, state or {}):
        return False
    mob, player, motion = (_vector(value) for value in (
        threat.entity["position"], state["position"], threat.entity["velocity"]))
    gap = [there - here for there, here in zip(player, mob)]
    return sum(v * d for v, d in zip(motion, gap)) / math.hypot(*gap) <= APPROACH


def hold_deep_alert(client: Any, decision: Any, state: Any, assessments: Any) -> Any:
    """Keep watching past the alert time limit when nothing else is near.

    A creeper pushing at its cave wall is never quite still, so it stays
    assessed, and after 15 seconds of alert the defence would run from it.
    The time limit starts afresh as soon as anything about this changes.
    """
    stalled = decision.mode is DefenseMode.EVADE and decision.reason.startswith("threat stalled")
    if (not (stalled or decision.mode is DefenseMode.ALERT) or not assessments
            or not all(_only_watched(threat, state) for threat in assessments)):
        return decision
    from .combat import _defense_runtime

    _defense_runtime(client).entered_at = time.monotonic()
    return DefenseDecision(DefenseMode.ALERT, "unaware creeper far below", decision.primary)


def without_hidden(client: Any, threats: list, state: Any = None) -> list:
    """Drop what the defence only watches, for work that waits for quiet.

    Otherwise that work, looking for food among it, would wait for good.
    """
    if state is None and any(
        threat.entity.get("type") == "minecraft:creeper" and _unaware(threat.entity)
        and threat.distance >= DEEP for threat in threats
    ):
        try:
            state = client.transport.dispatch("get_state", {})
            state = state.get("data", state)
        except (PlayerDeathDetected, SurvivalRecoveryRequired):
            raise
        except Exception:
            return threats
    return [threat for threat in threats if not _only_watched(threat, state)]


__all__ = ["DEEP", "approach_state", "hold_deep_alert", "is_hidden_below", "without_hidden"]
