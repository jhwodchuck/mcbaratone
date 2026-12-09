"""Projectiles resting in a block are spent, not incoming.

An arrow or trident that hits a block stays there for about a minute with a
velocity of zero. Live A1 2026-12-08: arrows lying 0.3-2 m from the player
outranked the two skeletons that fired them, so defense spent 30-40 s per try
evading and relocating from a dead arrow while the skeletons kept shooting
(health 20 -> 0.4). Seven of the eight arrows it chose reported a velocity of
exactly (0, 0, 0).
"""

import math

#: Projectiles that stick in blocks; fireballs, skulls and charges never rest.
STICKING_PROJECTILES = frozenset({"arrow", "spectral_arrow", "trident"})
RESTING_SPEED = 0.01  # blocks per tick; an incoming arrow moves at ~1-3


def at_rest(entity_type, entity) -> bool:
    """True only for a sticking projectile with a known, near-zero velocity.

    A missing, partial or non-numeric velocity is unknown, not resting, so
    the projectile stays a threat.
    """
    kind = str(entity_type or "").lower().split(":", 1)[-1]
    if kind not in STICKING_PROJECTILES or not isinstance(entity, dict):
        return False
    velocity = entity.get("velocity")
    if not isinstance(velocity, dict):
        return False
    parts = [velocity.get(axis) for axis in "xyz"]
    if any(
        isinstance(part, bool)
        or not isinstance(part, (int, float))
        or not math.isfinite(part)
        for part in parts
    ):
        return False
    return math.hypot(*parts) <= RESTING_SPEED
