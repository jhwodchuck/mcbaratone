"""Recover a blocked home approach that finished on the roof."""

import math

from ..common.chest_pairs import _data
from ..common.container_reads import _safe_stand, _walk_to_stand
from ..common.navigation import _verified_navigation_state
from ..common.storage_safety import storage_travel_safe
from ..common.tasks import PlayerDeathDetected, SurvivalRecoveryRequired
from ..common.water_hazards import avoiding_water
from ..core.exceptions import CommandError, TransportError


def _standing(client):
    if getattr(client, "_last_navigation_survival_abort", False):
        return None
    live = _verified_navigation_state(_data(client.transport.dispatch("get_state", {})))
    if (live.get("dimension") != "minecraft:overworld" or live.get("is_dead") is not False
            or live.get("is_on_ground") is not True or live.get("is_pathing") is not False
            or live.get("path_calculating") is not False or not storage_travel_safe(live)):
        return None
    return tuple(live["block_position"][axis] for axis in "xyz")


@avoiding_water
def descend_to_home_floor(client, anchor, radius):
    """GoalNear is spherical. A roof inside it still needs an exact floor goal.

    Try the yard before interior stands. Use the short storage route guard
    which disables digging and underground egress even without a bound home.
    """
    try:
        here = _standing(client)
        x, y, z = anchor
        if here is None or here[1] <= y + 2 or math.dist(here, anchor) > radius:
            return False
        attempts = 0
        for offset in (radius, 1):
            for dx, dz in ((0, offset), (0, -offset), (offset, 0), (-offset, 0)):
                target = x + dx, y, z + dz
                if not _safe_stand(client, target):
                    continue
                attempts += 1
                print(f"IRON SUPPLY: above home at {here}, routing to floor stand {target}")
                arrived = _walk_to_stand(client, target, math.dist(here, target))
                here = _standing(client)
                if arrived:
                    return here == target and _safe_stand(client, target)
                if (attempts >= 2 or here is None or here[1] <= y + 2
                        or getattr(client, "_last_navigation_outcome", None) not in ("stalled", "timeout")):
                    return False
    except (PlayerDeathDetected, SurvivalRecoveryRequired):
        raise
    except (CommandError, TransportError, RuntimeError, TypeError, ValueError, OverflowError):
        return False
    return False
