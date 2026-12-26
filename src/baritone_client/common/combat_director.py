"""Select tactics within the canonical self-defense decision and record their outcomes."""

from enum import Enum
import math

from .combat_telemetry import record_combat_action
from .defense import AttackStyle, DefenseMode


class TacticalStrategy(str, Enum):
    WATCH = "watch"
    RECOVER = "recover"
    MELEE = "melee"
    SHIELDED_APPROACH = "shielded_approach"
    RANGED = "ranged"
    COVER = "cover"
    SHIELD_GUARD = "shield_guard"
    ESCAPE = "escape"
    CORNERED = "cornered"


def strategy_for(decision, *, shielded_blaze=False):
    if decision.mode is DefenseMode.ENGAGE:
        return TacticalStrategy.SHIELDED_APPROACH if shielded_blaze else TacticalStrategy.MELEE
    return {
        DefenseMode.CLEAR: TacticalStrategy.WATCH,
        DefenseMode.ALERT: TacticalStrategy.WATCH,
        DefenseMode.RECOVER: TacticalStrategy.RECOVER,
        DefenseMode.EVADE: TacticalStrategy.ESCAPE,
    }[decision.mode]


def record_strategy(client, strategy, decision, outcome, *, target=None):
    record_combat_action(
        client, "tactical_strategy", source="defend_or_flee", strategy=strategy.value,
        outcome=outcome, reason=decision.reason,
        target=target if target is not None else (decision.primary.entity if decision.primary else None),
    )


def observe_threats(client, assessments):
    """Discard spent tactical alternatives after an observed threat leaves."""
    spent = getattr(client, "_tactical_alternatives_spent", None)
    if isinstance(spent, set):
        active_ids = {item.entity.get("id") for item in assessments}
        spent.intersection_update(key for key in spent if key[0] in active_ids)


def try_evade_alternatives(client, decision, assessments, state, snapshot):
    """Try mob-specific alternatives within their own gates before escaping."""
    from .mob_tactics import preferred_evade_alternatives
    from .ranged_defense import try_ranged_defense
    from .tactical_guard import _choose_guard, _player_scope, complete_tactical_snapshot, try_shield_guard
    from .tactical_positioning import cover

    if decision.mode is not DefenseMode.EVADE or decision.primary is None:
        return False
    # A close melee attacker needs the immediate escape and contact-counter
    # path. Drawing a bow, moving to cover, or waiting for a shield delays it.
    if any(threat.style is AttackStyle.MELEE and threat.distance <= 2.8
           for threat in assessments):
        return False
    health = state.get("health")
    target_id = decision.primary.entity.get("id")
    if type(target_id) is not int:
        return False
    # Ranged defense retains its own qualification and arrow budget. Positioning
    # needs a complete snapshot, survival margin and a known encounter identity.
    scope = _player_scope(state)
    can_position = (
        scope is not None and complete_tactical_snapshot(snapshot)
        and _player_scope(snapshot["player"]) == scope
        and type(health) in (int, float) and math.isfinite(health) and health >= 12
        and snapshot["player"].get("is_on_ground") is True
        and snapshot["player"].get("on_fire") is False
        and snapshot["player"].get("eyes_in_water") is False
    )
    spent = getattr(client, "_tactical_alternatives_spent", None)
    if not isinstance(spent, set):
        spent = client._tactical_alternatives_spent = set()
    for choice in preferred_evade_alternatives(decision.primary.entity_type):
        strategy = TacticalStrategy(choice)
        key = (target_id, strategy)
        if key in spent:
            continue
        if strategy is TacticalStrategy.RANGED:
            record_strategy(client, strategy, decision, "selected")
            record_strategy(client, strategy, decision, "attempted")
            handled = try_ranged_defense(client, decision, assessments, state)
        else:
            if not can_position:
                continue
            if strategy is TacticalStrategy.COVER and (
                decision.primary.style is not AttackStyle.RANGED or len(assessments) != 1
                or decision.primary.entity.get("can_see_player") is not True
                or not decision.primary.entity.get("uuid")
            ):
                continue
            if strategy is TacticalStrategy.SHIELD_GUARD and _choose_guard(
                decision.primary, assessments, state,
            ) is None:
                # A valid guard window can open later in the encounter.
                continue
            spent.add(key)
            attempt = cover if strategy is TacticalStrategy.COVER else try_shield_guard
            record_strategy(client, strategy, decision, "selected")
            record_strategy(client, strategy, decision, "attempted")
            handled = attempt(client, decision, assessments, state, snapshot)
        if handled:
            record_strategy(client, strategy, decision, "handled")
            return True
        if handled is None:
            # A failed movement or use may have changed the situation. End this
            # tick before selecting another action from the original snapshot.
            spent.add(key)
            record_strategy(client, strategy, decision, "unverified")
            return True
        record_strategy(client, strategy, decision, "declined")
    return False
