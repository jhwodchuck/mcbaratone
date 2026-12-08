"""Context-local movement restriction for failed-escape defensive fights."""

import math
from contextvars import ContextVar

_OWNERS: ContextVar[tuple[object, ...]] = ContextVar(
    "mcbaratone_stationary_defense", default=()
)

#: Ranged mobs that walk and hold their ground: melee beats them once reached.
CLOSABLE_RANGED = frozenset({"witch", "skeleton", "stray", "bogged", "pillager", "evoker"})
CLOSE_IN_REACH = 8.0  # horizontal blocks
CLOSE_IN_RISE = 2.0  # blocks above or below the player
CLOSE_IN_SECONDS = 5  # per approach; a short walk, never a chase


def stationary_defense_active(client) -> bool:
    """Do not leak a last-resort restriction to another client or thread."""
    return any(owner is client for owner in _OWNERS.get())


def _xyz(value):
    """Finite (x, y, z) from an entity or player state, else None."""
    if not isinstance(value, dict):
        return None
    for key in ("position", "block_position"):
        if isinstance(value.get(key), dict):
            value = value[key]
            break
    try:
        point = tuple(float(value[axis]) for axis in "xyz")
    except (KeyError, TypeError, ValueError):
        return None
    return point if all(map(math.isfinite, point)) else None


def close_in_allowed(target, player) -> bool:
    """A ranged mob a few steps away on about the player's level.

    Standing off one leaves the bot in its fire. Live A1 2026-12-08: a witch
    5-6 m away and 1-2 blocks up on the Nether portal ledge killed the bot
    three times in 12 minutes; with no arrows carried, every fight ended
    ``cornered_pursuit_refused``.
    """
    kind = str((target or {}).get("type", "")).lower().split(":", 1)[-1]
    there, here = _xyz(target), _xyz(player)
    if kind not in CLOSABLE_RANGED or there is None or here is None:
        return False
    reach = math.hypot(there[0] - here[0], there[2] - here[2])
    return reach <= CLOSE_IN_REACH and abs(there[1] - here[1]) <= CLOSE_IN_RISE


def stationary_pursuit_refused(client, distance, target=None, player=None) -> bool:
    """Require a known finite melee distance before in-place defense,
    unless :func:`close_in_allowed` (a bounded walk, not a chase)."""
    if not stationary_defense_active(client):
        return False
    try:
        distance = float(distance)
    except (TypeError, ValueError):
        return True
    if 0 <= distance < 4.5:
        return False
    return not (math.isfinite(distance) and close_in_allowed(target, player))


def approach_seconds(client, remaining) -> int:
    """Bound each target approach; in-place defense only closes a short gap."""
    limit = CLOSE_IN_SECONDS if stationary_defense_active(client) else 15
    return min(limit, int(remaining))


def fight_without_pursuit(client, fight, target, **kwargs) -> bool:
    """Allow in-place defense, not a chase disguised as failed evasion."""
    token = _OWNERS.set((*_OWNERS.get(), client))
    try:
        return fight(client, target, **kwargs)
    finally:
        _OWNERS.reset(token)
