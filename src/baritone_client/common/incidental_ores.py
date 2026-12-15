"""Valuable ore a mining trip passes is dug, up to a stock cap per kind.

Iron trips dug iron, and gold trips gold; everything else in the tunnel wall
was left behind. Live A1 on 2026-12-13 had no lapis anywhere, so no
enchanting-table roll was possible while its experience sat at level 49, and
only 5 diamonds in storage, enough for the table or a diamond pickaxe for its
obsidian, not both. So trips also dig the ores below that are in view and
safe, while carried plus banked-near-home stock is under the cap.

Copper for equipment is capped across raw ore and ingots. Each kind kept costs
pack space, which already ends trips early. Diamond, emerald, redstone and gold drop
nothing to a stone pickaxe: they are only sought with an iron-tier one
carried, only ever dug with one, and routes go around any the trip is not
taking, so a diamond is never broken with stone.
"""

from __future__ import annotations

from typing import Any, Dict, FrozenSet, NamedTuple

from .copper import COPPER, RAW_COPPER, STOCK_CAP
from .material_needs import build_costs


class OreWant(NamedTuple):
    drop: str
    ores: FrozenSet[str]
    cap: int
    iron_tier: bool


def _ores(name: str) -> FrozenSet[str]:
    return frozenset({f"minecraft:{name}_ore", f"minecraft:deepslate_{name}_ore"})


WANTS: Dict[str, OreWant] = {
    # Enchanting table (2) and a pickaxe for obsidian (3), with spares.
    "diamond": OreWant("minecraft:diamond", _ores("diamond"), 16, True),
    # Villager trades.
    "emerald": OreWant("minecraft:emerald", _ores("emerald"), 16, True),
    # Only when an enabled build needs dust. One cane collector plus one crafter.
    "redstone": OreWant("minecraft:redstone", _ores("redstone"), 7, True),
    # Three per level-30 enchanting roll.
    "lapis": OreWant("minecraft:lapis_lazuli", _ores("lapis"), 64, False),
    "copper": OreWant(RAW_COPPER, _ores("copper"), STOCK_CAP, False),
    # Torches and smelting fuel.
    "coal": OreWant("minecraft:coal", _ores("coal"), 64, False),
}
#: Ores in this table that need an iron-or-better pickaxe to drop anything.
IRON_TIER_ORES: FrozenSet[str] = frozenset(
    ore for want in WANTS.values() if want.iron_tier for ore in want.ores
)


def precious_ores() -> FrozenSet[str]:
    """Ores that drop nothing to a stone pickaxe and are worth keeping: gold, diamond, emerald and redstone."""
    from .piglin_ward import GOLD_ORES

    return GOLD_ORES | IRON_TIER_ORES


def needs_iron_tier(block: Any) -> bool:
    """Whether ``block`` may only be dug with an iron-or-better pickaxe.

    Breaking a diamond with stone destroys it. The miner refuses instead, and
    routes are planned around precious ore the trip is not taking.
    """
    return block in precious_ores()


def _wanted(client: Any, state: Any, want: OreWant) -> bool:
    from .inventory import count_item
    from .piglin_ward import _banked_near_home

    cap = want.cap
    if want.drop == "minecraft:redstone":
        cap = min(cap, build_costs(state)["redstone"])
        if not cap:
            return False
    items = (RAW_COPPER, COPPER) if want.drop == RAW_COPPER else (want.drop,)
    try:
        carried = sum(count_item(client, item) for item in items)
    except Exception:
        return False  # a detour, never a reason to fail
    if carried >= cap:
        return False
    if want.drop == "minecraft:redstone":
        from ..automator.machine_materials import managed_count

        return carried + managed_count(state, want.drop) < cap
    return carried + _banked_near_home(state, items) < cap


def wanted_ores(client: Any, state: Any, *, iron_tier: bool) -> FrozenSet[str]:
    """Every ore block a trip should also dig now."""
    return frozenset(
        ore
        for want in WANTS.values()
        if (iron_tier or not want.iron_tier) and _wanted(client, state, want)
        for ore in want.ores
    )


def dug_detail(stats: Any) -> str:
    """Trip detail for incidental ore in a verified tally, e.g. '; dug 3 lapis, 1 diamond ore'."""
    tally = getattr(stats, "ores_dug", None)
    if not isinstance(tally, dict):
        return ""
    parts = []
    for name, want in WANTS.items():
        dug = sum(int(count or 0) for block, count in tally.items() if block in want.ores)
        if dug:
            parts.append(f"{dug} {name}")
    return f"; dug {', '.join(parts)} ore" if parts else ""


__all__ = ["IRON_TIER_ORES", "OreWant", "WANTS", "dug_detail", "needs_iron_tier", "precious_ores", "wanted_ores"]
