"""Choose and prepare a site for each enabled machine that has none.

``home_machines.json`` may enable the cane collector or the crafter without
an ``origin``. This work then picks a site near home with the blueprint site
search, keeping clear of the house, pen, storehouse, farm plots and other
builds. It levels the ground to the floor each machine's own survey accepts,
clears every cell above to air, and for the cane collector pours the source
water beside the cane. It then records the machine's origin, and the
machine's own job builds and checks it from there.

A chosen origin is kept across restarts (``machine_config`` preserves it);
naming an ``origin`` in the settings file still pins a machine by hand.
"""

from __future__ import annotations

import time
from typing import Any, Iterable, Optional, Tuple

from . import blueprint
from .blueprint import Blueprint

KEY = "machine_site"
COBBLE, DIRT, WATER = "minecraft:cobblestone", "minecraft:dirt", "minecraft:water"
#: The cane survey's soil and floor (cane_machine.SOIL and FLOOR).
CANE_SOIL = frozenset({DIRT, "minecraft:grass_block", "minecraft:sand"})
CANE_FLOOR = CANE_SOIL | {"minecraft:stone", COBBLE, "minecraft:stone_bricks", "minecraft:polished_andesite"}
#: The crafter survey's floor (crafter_machine.FLOOR).
CRAFTER_FLOOR = frozenset({"minecraft:" + b for b in ("stone", "cobblestone", "grass_block", "dirt",
                                                      "stone_bricks", "smooth_stone", "polished_andesite", "cobbled_deepslate")})
SCORE = 90
FAIL_RETRY_SECONDS = 3600.0
#: The machines check their origin within 24 m of home; the site's middle stays inside that.
REACH = 22.0
#: Their origin sits 3 (cane) or 2 (crafter) blocks of height from home.
RISE = 2


def _floor(width: int, depth: int, special: dict) -> Tuple[Tuple[int, int, int, str], ...]:
    return tuple((dx, 0, dz, special.get((dx, dz), COBBLE)) for dx in range(width) for dz in range(depth))


def _avoid_plots(state: Any) -> Iterable[Tuple[int, int, int, int]]:
    """The machines refuse a site within 4 blocks of any farm plot."""
    from ..common.food_supply import _plots

    return [(px - 4, pz - 4, px + 4, pz + 4) for px, _py, pz in _plots(state)]


def supply_site(client: Any, state: Any, block: str, wanted: int) -> int:
    return blueprint.stock(client, state, block, wanted, "MACHINE SITE")


# Cane: a 4 x 7 pad from (-1, -3) to (2, 3) round the cane at (0, 0). Soil under
# the cane, its water source east of it, and a solid column east of the water
# so the source cannot spill; the row at -3 keeps the output chest clear.
CANE_AT, WATER_AT = (1, 0, 3), (2, 0, 3)
CANE_SITE = blueprint.register(Blueprint(
    "cane_site", "cane machine site", 4, 7, 4, 1, _floor(4, 7, {(1, 3): DIRT, (2, 3): DIRT}), supply_site,
    accepts={COBBLE: CANE_FLOOR, DIRT: CANE_SOIL | {WATER}}, max_rise=RISE, max_from_home=REACH,
    clear=True, owner="cane_machine", avoid=_avoid_plots))
# Crafter: a 5 x 5 floor with the crafter standing in the middle, one above it.
CRAFTER_AT = (2, 1, 2)
CRAFTER_SITE = blueprint.register(Blueprint(
    "crafter_site", "crafter site", 5, 5, 3, 2, _floor(5, 5, {}), supply_site,
    accepts={COBBLE: CRAFTER_FLOOR}, max_rise=RISE, max_from_home=REACH,
    clear=True, owner="crafter_machine", avoid=_avoid_plots))
#: machine key -> (site blueprint, machine origin offset, water offset or None), in build order.
SITES = {
    "cane_machine": (CANE_SITE, CANE_AT, WATER_AT),
    "crafter_machine": (CRAFTER_SITE, CRAFTER_AT, None),
}


def _at(origin, offset) -> Tuple[int, int, int]:
    return tuple(a + b for a, b in zip(origin, offset))


def _wanting(state: Any, now: float):
    """Enabled machines with no origin whose site is due, in build order."""
    custom = getattr(state, "custom_data", None) or {}
    for key, (site, _at_offset, _water) in SITES.items():
        config = custom.get(key)
        if (isinstance(config, dict) and config.get("enabled") is True and "origin" not in config
                and blueprint.due(state, site.key, now=now)):
            yield key


def prepare(client: Any, state: Any, key: str, *, now: Optional[float] = None) -> Tuple[bool, str, int, int]:
    """One pass at a machine's site: choose, level and clear, water, then hand over."""
    from ..common.farming import ensure_farm_water

    current = time.time() if now is None else float(now)
    site, offset, water = SITES[key]
    record = blueprint.record_of(state, site.key)
    if not (blueprint.origin_of(state, site.key) is not None and record.get("finished")):
        progress = blueprint.run(client, state, site, now=current)
        if not record.get("finished"):
            return progress
    origin = blueprint.origin_of(state, site.key)
    if water is not None and not ensure_farm_water(client, *_at(origin, water), state, size=1):
        record["next_check"] = current + FAIL_RETRY_SECONDS
        detail = f"{site.name} at {origin}: could not pour the source water"
        print(f"MACHINE SITE: {detail}")
        return False, detail, 0, 0
    machine = _at(origin, offset)
    state.custom_data[key]["origin"] = list(machine)
    record["handed_over"] = current
    detail = f"{site.name} ready: {key} origin {machine}"
    print(f"MACHINE SITE: {detail}")
    return True, detail, 0, 1


def run_machine_site(client: Any, state: Any) -> Tuple[bool, str, int, int]:
    key = next(_wanting(state, time.time()), None)
    if key is None:
        return False, "no machine needs a site", 0, 0
    return prepare(client, state, key)


def select_machine_site(state: Any, signals: Any, cooldown_ready: bool, *, now: Optional[float] = None):
    from .house_upkeep import _house_origin
    from .local_opportunity import LocalOpportunity, OpportunityKind

    current = time.time() if now is None else float(now)
    house = _house_origin(state)
    if not cooldown_ready or house is None or not getattr(signals, "safe_for_local_work", False):
        return None
    key = next(_wanting(state, current), None)
    if key is None:
        return None
    return LocalOpportunity(OpportunityKind.MACHINE_SITE, SCORE, f"choose and prepare a site for the {key}",
                            location=house)


__all__ = ["CANE_SITE", "CRAFTER_SITE", "SITES", "prepare", "run_machine_site", "select_machine_site"]
