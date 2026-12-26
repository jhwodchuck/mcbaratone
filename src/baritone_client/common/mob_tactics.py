"""Mob-specific ordering of optional tactics before the existing escape path.

These preferences are not permissions or a threat classifier. The shared
policy still decides whether an entity is hostile and whether to engage or
evade; each action independently checks its loadout, terrain, health, and
observation. Unknown or avoid-only entities fall back to ordinary evasion.
"""

from __future__ import annotations

from .combat_targeting import normalize_mob_type


# A charged bow can resolve an exposed archer; use cover when a verified
# ranged attack is not possible, and a shield only under its own urgent gate.
_RANGED_THEN_COVER = frozenset({
    "skeleton", "stray", "bogged", "pillager", "witch",
    "blaze", "ghast", "shulker", "breeze", "phantom",
})
# A projectile may be blocked briefly without walking toward the shooter.
# Explosive or uncertain projectiles are never treated as blockable here.
_BLOCKABLE_PROJECTILES = frozenset({"arrow", "spectral_arrow", "trident"})
# Preserve ranged defenses for ordinary melee enemies when the canonical
# safety policy declines melee; guard only if the helper proves a safe block.
_RANGED_THEN_GUARD = frozenset({
    "zombie", "husk", "drowned", "zombie_villager", "spider", "cave_spider",
})


def preferred_evade_alternatives(entity_type: object) -> tuple[str, ...]:
    """Return ordered optional strategies; escape remains the next fallback."""
    kind = normalize_mob_type(entity_type)
    if kind in _BLOCKABLE_PROJECTILES:
        return ("shield_guard",)
    if kind == "creeper":
        return ("ranged",)  # Never approach a fuse to shield or take cover.
    if kind in _RANGED_THEN_COVER:
        return ("ranged", "cover", "shield_guard")
    if kind in _RANGED_THEN_GUARD:
        return ("ranged", "shield_guard")
    return ()
