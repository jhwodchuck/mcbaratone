"""Finish or repair the starter house any time it is left incomplete.

BASE_CONSTRUCTION's own repair loop only runs while that phase is active --
`execute()` short-circuits the instant its objective is satisfied, so a house
accepted in a degraded state (or damaged later) is never revisited. Confirmed
live on A1 2026-08-14: the starter house sat at 68/70 walls, 39/49 roof, and
no door at all for days after BASE_CONSTRUCTION completed, with nothing left
checking on it. `build_good_house` is already idempotent -- it surveys the
world and only places what is missing -- so this just needs to call it again
periodically, the same way `armor_upkeep` re-checks armour in every phase.
"""

from __future__ import annotations

import time
from typing import Any, Mapping, Optional, Tuple

#: Health floor for structural work. Below the comfort gate's 16 (this is not
#: combat-adjacent survival work like armour), but well above the emergency
#: threshold: a bot should not detour to place cobblestone while critical.
HOUSE_UPKEEP_MIN_HEALTH = 12.0
HOUSE_STRUCTURE_RECHECK_INTERVAL = 1800.0
#: A large repair must place its first block before tick 9000. Leave time for
#: the surveys and the walk, which took about 1600 ticks in simulation.
REPAIR_DAY_END = 7000
REPAIR_RETRY = "house_repair_retry"


def _house_origin(state: Any) -> Optional[Tuple[int, int, int]]:
    """Read the starter house's origin recorded by BASE_CONSTRUCTION."""
    custom = getattr(state, "custom_data", {}) or {}
    structures = custom.get("structures", {})
    if not isinstance(structures, Mapping):
        return None
    house = structures.get("starter_house", {})
    if not isinstance(house, Mapping):
        return None
    origin = house.get("origin")
    if not isinstance(origin, (list, tuple)) or len(origin) != 3:
        return None
    try:
        return (int(origin[0]), int(origin[1]), int(origin[2]))
    except (TypeError, ValueError):
        return None


def _house_repaired(state: Any) -> bool:
    """Trust completion briefly; later damage must receive a fresh survey."""
    custom = getattr(state, "custom_data", {}) or {}
    structures = custom.get("structures", {})
    if not isinstance(structures, Mapping):
        return False
    house = structures.get("starter_house", {})
    if not isinstance(house, Mapping) or not house.get("repaired"):
        return False
    try:
        age = time.time() - float(house["structure_checked_at"])
    except (KeyError, TypeError, ValueError):
        return False
    return 0 <= age < HOUSE_STRUCTURE_RECHECK_INTERVAL


def _mark_house_repaired(state: Any) -> None:
    structures = state.custom_data.setdefault("structures", {})
    house = structures.setdefault("starter_house", {})
    house["repaired"] = True
    house["structure_checked_at"] = time.time()


def house_upkeep_allowed(signals: Any) -> bool:
    """Structural work needs a genuinely calm moment, unlike armour upkeep.

    Placing shell/roof blocks takes the player outside the house's own
    perimeter defence for multiple slow bridge round-trips; a nearby hostile
    turns that into free damage. Armour upkeep intentionally ignores hostiles
    because it is the fix for taking hits -- house repair is not.
    """
    return (
        float(getattr(signals, "health", 0.0) or 0.0) >= HOUSE_UPKEEP_MIN_HEALTH
        and int(getattr(signals, "nearby_hostiles", 0) or 0) == 0
    )


def select_wall_opportunity(state: Any, signals: Any, cooldown_ready: bool):
    """A damaged house or a pending light survey cannot monopolize wall time."""
    from . import base_wall
    from .local_opportunity import LocalOpportunity, OpportunityKind

    origin = _house_origin(state)
    if (not cooldown_ready or origin is None or not house_upkeep_allowed(signals)
            or not getattr(signals, "safe_for_local_work", False)
            or not getattr(signals, "entities_observed", False)
            or not base_wall.wall_due(state, signals)):
        return None
    record = state.custom_data.get(base_wall.KEY, {})
    maintenance = isinstance(record, Mapping) and (record.get("finished") or record.get("stalled"))
    return LocalOpportunity(
        OpportunityKind.BASE_WALL, base_wall.MAINTENANCE_SCORE if maintenance else base_wall.SCORE,
        "inspect the base wall, repair gaps and maintain the yard", location=origin,
    )


def run_wall_upkeep(client: Any, state: Any) -> Tuple[bool, str, int, int]:
    from ..observability import emit_diagnostic
    from . import base_wall, wall_yard

    if _house_origin(state) is None or not base_wall.wall_due_now(client, state):
        return False, "base wall not ready for a daylight pass", 0, 0
    wall = state.custom_data.setdefault(base_wall.KEY, {})
    yard_total = int(wall.get("yard_total") or 0)
    before = int(wall.get("built_total") or 0) + yard_total
    if not base_wall.ready_at_wall(client, state, interior=False):
        detail = "base wall deferred: safe daylight arrival unverified"
        emit_diagnostic("base_wall_yard", changed=0, total=yard_total, detail=detail)
        return False, detail, before, before

    # Never spend the perimeter's work budget on the interior. A survey of
    # an already completed wall still earns a bounded yard maintenance turn.
    placed, _open, detail = base_wall.build_wall(client, state)
    changed = 0
    yard_detail = "yard deferred: safe daylight position unverified"
    coverage = {}
    if (not getattr(client, "_storage_survival_abort", False)
            and not getattr(client, "_last_navigation_survival_abort", False)
            and base_wall.ready_at_wall(client, state, interior=True)):
        changed, yard_detail = wall_yard.maintain(client, state)
        yard = state.custom_data.get("wall_yard", {})
        coverage = {k: yard[k] for k in ("cursor", "scanned", "filled", "skipped") if k in yard}
        wall["yard_total"] = yard_total + changed
    emit_diagnostic("base_wall_yard", changed=changed, total=yard_total + changed, detail=yard_detail, **coverage)
    return placed + changed > 0, f"{detail}; {yard_detail}", before, before + placed + changed


def _lighting_turn(state: Any) -> bool:
    """Alternate unresolved shell repairs with due light surveys."""
    data = getattr(state, "custom_data", {}) or {}
    try:
        return float(data.get("house_repair_attempt", 0)) > float(
            data.get("base_lighting", {}).get("last_run", 0))
    except (AttributeError, TypeError, ValueError):
        return False


def select_house_upkeep_opportunity(
    state: Any, signals: Any, cooldown_ready: bool
):
    """Offer one bounded house-repair pass, if the starter house needs one."""
    from .local_opportunity import LocalOpportunity, OpportunityKind

    from .base_lighting import lighting_allowed, lighting_due

    from .stone_house import SCORE as STONE_SCORE, reclad_due
    from .storehouse import SCORE as STOREHOUSE_SCORE, storehouse_due

    if not cooldown_ready:
        return None
    origin = _house_origin(state)
    if (origin is None or _house_repaired(state) or not house_upkeep_allowed(signals)
            or (_lighting_turn(state) and lighting_allowed(signals) and lighting_due(state))):
        # The house stands (or cannot be repaired now): keep the base lit.
        # Lighting is the fix for hostiles, so it has its own gentler gate.
        if lighting_allowed(signals) and lighting_due(state):
            return LocalOpportunity(
                OpportunityKind.HOUSE_UPKEEP,
                150,
                "the base has dark spots where monsters can spawn",
                location=origin, target_item="minecraft:torch",
            )
        if not (_house_repaired(state) and house_upkeep_allowed(signals)):
            return None
        # Full home chests get a stone storehouse first, then the house is re-clad.
        if storehouse_due(state, signals, origin):
            return LocalOpportunity(
                OpportunityKind.HOUSE_UPKEEP, STOREHOUSE_SCORE,
                "home chests are full: build the stone storehouse", location=origin,
            )
        if reclad_due(state, signals, origin):
            return LocalOpportunity(
                OpportunityKind.HOUSE_UPKEEP, STONE_SCORE,
                "the starter house can be re-clad in stone", location=origin,
            )
        return None
    return LocalOpportunity(
        OpportunityKind.HOUSE_UPKEEP,
        110,
        "the starter house has a persisted origin and may need repair",
        location=origin,
    )


def progression_repair(state: Any, signals: Any, now: float, cooldown_ready: bool):
    """Offer a shell repair to the progression paths, which skip the normal offers.

    Live A1 (2026-12-15 to 12-29): once a milestone was planned every turn, the
    selector above was never reached again. An explosion then opened the house
    and nothing looked at it. This offer places what is carried, in the morning
    only, and waits half an hour after a pass that placed nothing.
    """
    from ..common.base import _ALL_PLANKS
    from .local_opportunity import LocalOpportunity, OpportunityKind

    origin = _house_origin(state)
    clock = getattr(signals, "world_time", None)
    if (not cooldown_ready or origin is None or _house_repaired(state)
            or not house_upkeep_allowed(signals)
            or type(clock) is not int or clock < 0 or clock % 24000 >= REPAIR_DAY_END
            or not any(signals.count(item) for item in _ALL_PLANKS)):
        return None
    retry = state.custom_data.get(REPAIR_RETRY)
    if type(retry) in (int, float) and now < retry <= now + HOUSE_STRUCTURE_RECHECK_INTERVAL:
        return None
    return LocalOpportunity(OpportunityKind.HOUSE_UPKEEP, 150,
                            "check the starter house for damage and repair it", location=origin)


def job_options(target):
    if target == "yard_light":
        return {"yard_light": True}
    return {"lighting": True} if target == "minecraft:torch" else {}


def run_house_upkeep(
    client: Any, state: Any, *, lighting: bool = False, yard_light: bool = False
) -> Tuple[bool, str, int, int]:
    """Survey the starter house, repair what's missing, and record success.

    Returns the scheduler's (success, detail, before, after) contract, where
    before/after are the world-verified block+door count out of 169
    (168 planned blocks plus the door). A pass that only clears interior
    clutter also succeeds; ``detail`` reports the clutter left.
    """
    from ..common import base as house_utils
    from ..common.doorstep import mend_doorstep
    from ..common.house_clearing import clear_house_interior
    from ..common.navigation import goto

    if yard_light:
        from .yard_light import maintain

        return maintain(client, state)
    origin = _house_origin(state)
    if lighting or origin is None or _house_repaired(state):
        from .base_lighting import LIGHTING_KEY, light_base, lighting_due, lighting_zone
        from .stone_house import reclad_wanted, run_stone_reclad
        from .storehouse import run_storehouse, storehouse_wanted
        from ..common.inventory import get_inventory

        # Selection offered these only when no lighting pass was due.
        if not lighting and origin is not None and not lighting_due(state):
            try:
                carried = get_inventory(client)
            except Exception:  # unread inventory: count only the stone banked at home
                carried = {}
            if storehouse_wanted(state, carried):
                return run_storehouse(client, state, origin)
            if reclad_wanted(state):
                return run_stone_reclad(client, state, origin)
        if lighting_zone(state) is None:
            return False, "no persisted house origin", 0, 0

        record = state.custom_data.get(LIGHTING_KEY, {}) if isinstance(state.custom_data, dict) else {}
        before = int(record.get("placed_total", 0) or 0) if isinstance(record, dict) else 0
        placed, _remaining, detail = light_base(client, state)
        return placed > 0, detail, before, before + placed
    state.custom_data["house_repair_attempt"] = time.time()
    # An interrupted or fruitless pass waits. One that placed something clears this.
    state.custom_data[REPAIR_RETRY] = time.time() + HOUSE_STRUCTURE_RECHECK_INTERVAL
    x, y, z = origin

    def _survey() -> Tuple[int, dict]:
        progress = house_utils.summarize_house_progress(client, x, y, z)
        total = (
            progress["floor"] + progress["shell"] + progress["roof"]
            + int(progress["door_present"])
        )
        return total, progress

    remote_before, _ = _survey()
    if not goto(client, x + 3, y + 1, z - 2, timeout=60, tolerance=4.0):
        return (
            False,
            "could not reach the starter house to repair it",
            remote_before,
            remote_before,
        )

    mend_doorstep(client, origin)  # outside the plan, but the only way in
    # Re-survey now that the chunk is certainly loaded. Measured from across
    # the map every block reads void_air, so the remote survey scored 0 of 169
    # and the closing `after > before` test then reported a successful repair
    # for a house that was already standing and had not been touched.
    before, progress = _survey()
    clutter_before = int(progress.get("interior_clutter", 0) or 0)
    # A complete shell full of scaffolding is not a usable house: its chests
    # and furnace cannot be opened, so it still needs a repair pass.
    if (before == 169 and progress["floor"] == 49 and progress["shell"] == 70
            and progress["roof"] == 49 and progress["door_present"] is True
            and clutter_before == 0):
        _mark_house_repaired(state)
        return False, "starter house structure freshly verified complete", before, before
    # build_good_house is the shell only. Interior clearing works one bounded
    # batch per pass, so keep coming back until the interior is clear too.
    # Clear first: Baritone may dig through a wall to reach an interior cell
    # (live on A1 2026-12-05, two wall blocks beside the door), and the shell
    # repair that follows closes the hole in the same pass.
    if clutter_before:
        clear_house_interior(client, x, y, z)
    # One bounded turn: waiting out a night here would also stop every other job.
    complete = house_utils.build_good_house(client, x, y, z, upkeep=True)
    after, progress = _survey()
    clutter_after = int(progress.get("interior_clutter", 0) or 0)
    if complete and clutter_after == 0:
        _mark_house_repaired(state)

    detail = (
        f"starter house floor={progress['floor']}/{progress['floor_total']} "
        f"walls={progress['shell']}/{progress['shell_total']} "
        f"roof={progress['roof']}/{progress['roof_total']} "
        f"door={'yes' if progress['door_present'] else 'no'} "
        f"interior clutter={clutter_after}"
    )
    if after > before or clutter_after < clutter_before:
        state.custom_data.pop(REPAIR_RETRY, None)
        return True, detail, before, after
    return False, detail, before, after


__all__ = [
    "HOUSE_UPKEEP_MIN_HEALTH",
    "house_upkeep_allowed",
    "progression_repair",
    "run_house_upkeep",
    "run_wall_upkeep",
    "select_wall_opportunity",
    "select_house_upkeep_opportunity",
]
