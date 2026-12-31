"""A walled wheat plot at home that the crop job keeps harvesting.

Every wheat patch A1 dug for itself was lost within weeks: the water went,
a path paved it over, or it sat somewhere a later build wanted. The plot is
a ``Blueprint``, so it has a recorded footprint that other builds keep out
of, and a daily survey puts back anything that was dug up or paved::

    C c c c c c c c c c C     c cobblestone path ring, flush with the bed
    c s s s s s s s s s c     C corner post with a torch on top
    c s s s s s s s s s c     s soil (dirt, grass or farmland)
    c s s s s W s s s s c     W the water source, dug into the bed centre
    ...                       one source waters all of a 9 x 9 bed

Once the plot is built it is planted with ``establish_wheat_farm`` (water,
tilling, seeds) and recorded as the home wheat farm, so the existing crop
job harvests and replants it. The ring is flush with the bed so nothing
steps down onto farmland and tramples it.
"""

from __future__ import annotations

from dataclasses import replace
import time
from typing import Any, Optional, Tuple

from . import blueprint
from .blueprint import Blueprint

KEY = "farm_plot"
SIZE = 11
BED = 9
SOIL = "minecraft:dirt"
COBBLESTONE = "minecraft:cobblestone"
TORCH = "minecraft:torch"
#: Standing blocks that already count as soil, or as the centre's water.
SOIL_ACCEPTS = frozenset({"minecraft:dirt", "minecraft:grass_block", "minecraft:farmland",
                          "minecraft:coarse_dirt", "minecraft:rooted_dirt", "minecraft:dirt_path",
                          "minecraft:water"})
SCORE = 115
#: A built plot is surveyed, repaired and replanted this often.
CHECK_SECONDS = 86400.0
#: How long to wait after a planting pass that planted nothing.
PLANT_RETRY_SECONDS = 3600.0
#: An 11 x 11 plot on a hillside needs deeper cuts, and more earthwork,
#: than a small build, and more ground read to find room beside the other
#: buildings. Live A1 2026-12-14 found no site at the default limits: its
#: home is on a slope whose lower ground lies 6 blocks below the house, and
#: the one site left reaches 30 m from where the bot stands.
MAX_EARTHWORK = 250
MAX_CUT = 4
MAX_RISE = 6
VIEW_RADIUS = 32


def _blocks(size=SIZE):
    edge = size - 1
    cells = []
    for dx in range(size):
        for dz in range(size):
            ring = dx in (0, edge) or dz in (0, edge)
            cells.append((dx, 0, dz, COBBLESTONE if ring else SOIL))
    for dx in (0, edge):
        for dz in (0, edge):
            cells += [(dx, 1, dz, COBBLESTONE), (dx, 2, dz, TORCH)]
    return tuple(cells)


def supply_plot(client: Any, state: Any, block: str, wanted: int) -> int:
    """Carry soil, cobblestone and torches for the plot from home."""
    from ..common.food_supply import _base_anchor
    from .base_lighting import ensure_torches

    if block == TORCH:
        anchor = _base_anchor(state)
        return ensure_torches(client, state, wanted, anchor) if anchor is not None else 0
    carried = blueprint.stock(client, state, block, wanted, "FARM PLOT")
    if block == SOIL and carried == 0:
        from .farm_soil import gather

        if gather(client, state, wanted):
            from ..common.inventory import count_item

            carried = count_item(client, SOIL)
    return carried


PLOT = blueprint.register(Blueprint(
    KEY, "farm plot", SIZE, SIZE, 2, SIZE // 2, _blocks(), supply_plot,
    accepts={SOIL: SOIL_ACCEPTS}, max_earthwork=MAX_EARTHWORK, max_cut=MAX_CUT,
    max_rise=MAX_RISE, view_radius=VIEW_RADIUS,
))


# The same wall, approach and protected-site rules apply to smaller beds.
SMALL_PLOTS = tuple(replace(PLOT, width=n, depth=n, approach_dx=n // 2, blocks=_blocks(n))
                    for n in (9, 7))


def _design(state: Any) -> Optional[Blueprint]:
    record = blueprint._custom(state).get(KEY)
    if not isinstance(record, dict) or "footprint" not in record:
        return PLOT  # existing full-size sites predate recorded dimensions
    return next((b for b in (PLOT, *SMALL_PLOTS) if record["footprint"] == [b.width, b.depth]), None)


def _record(state: Any) -> dict:
    return blueprint.record_of(state, KEY)


def built(state: Any) -> bool:
    return blueprint.origin_of(state, KEY) is not None and bool(_record(state).get("finished"))


def center(origin, width=SIZE) -> Tuple[int, int, int]:
    """The bed centre at soil level: the water source and the farm origin."""
    return origin[0] + width // 2, origin[1], origin[2] + width // 2


def bed_size(state: Any, location) -> Optional[int]:
    origin = blueprint.origin_of(state, KEY)
    design = _design(state)
    if origin and location and design and tuple(location) == center(origin, design.width):
        return design.width - 2
    return None


def is_plot_center(state: Any, location) -> bool:
    return bed_size(state, location) is not None


def _adopt(state: Any, middle) -> None:
    """Make the plot the home wheat farm the crop job tends."""
    custom = state.custom_data
    custom["wheat_farm"] = {"origin": list(middle), "size": bed_size(state, middle), "source": KEY}
    custom["farm_location"] = list(middle)


def plant(client: Any, state: Any, *, now: Optional[float] = None) -> Tuple[bool, str, int, int]:
    """Water, till and plant the whole bed; adopt the plot as the home farm."""
    from ..common.farming import establish_wheat_farm

    current = time.time() if now is None else float(now)
    record = _record(state)
    design = _design(state)
    if design is None:
        return False, "unknown farm footprint", 0, 0
    middle = center(blueprint.origin_of(state, KEY), design.width)
    planted = establish_wheat_farm(client, *middle, size=design.width - 2, state=state)
    if planted is None:
        record["next_check"] = current + PLANT_RETRY_SECONDS
        return False, f"farm plot at {middle}: could not water or plant the bed", 0, 0
    _adopt(state, middle)
    record.update(planted_at=current, next_check=current + CHECK_SECONDS)
    return True, f"farm plot at {middle}: planted and adopted as the home wheat farm", 0, 1


def run_farm_plot(client: Any, state: Any, *, now: Optional[float] = None) -> Tuple[bool, str, int, int]:
    """Build (or repair) the plot, then plant it once the structure is whole."""
    current = time.time() if now is None else float(now)
    design = _design(state)
    if design is None:
        return False, "unknown farm footprint", 0, 0
    from . import farm_soil

    record = _record(state)
    record["tried_compact"] = True
    if (record.get("planted_at") and not built(state)
            and state.custom_data.get("pearl_gear_resupply") is True and not farm_soil.ready(client)):
        record["next_check"] = current + 300
        farm_soil.return_home(client, state)
        done = record.get("built", 0)
        return False, "farm repair waiting for armor and daylight", done, done
    if record.get("needs_soil") and not blueprint.stock(client, state, SOIL, blueprint.BATCH, "FARM PLOT"):
        if not farm_soil.ready(client):
            record["next_check"] = current + 300
            farm_soil.return_home(client, state)
            done = record.get("built", 0)
            return False, "farm repair needs dirt and safe daylight with armor", done, done
    ok, detail, before, after = blueprint.run(client, state, design, now=current, alternatives=SMALL_PLOTS)
    if detail.endswith(("no dirt to place", "out of dirt")):
        record["needs_soil"] = True
        record["next_check"] = current + 300
    elif ok or built(state):
        record.pop("needs_soil", None)
    if not built(state) or record.get("last_run") != current:
        if not built(state) and blueprint.origin_of(state, KEY):
            farm_soil.return_home(client, state)
        return ok, detail, before, after
    planted, plant_detail, _b, _a = plant(client, state, now=current)
    return ok or planted, f"{detail}; {plant_detail}", before, after + int(planted)


def select_farm_plot(state: Any, signals: Any, cooldown_ready: bool, *, now: Optional[float] = None):
    """Build the plot once, then survey and replant it daily."""
    from .house_upkeep import _house_origin
    from .local_opportunity import LocalOpportunity, OpportunityKind

    current = time.time() if now is None else float(now)
    house = _house_origin(state)
    if not cooldown_ready or house is None or not getattr(signals, "safe_for_local_work", False):
        return None
    # Retry a legacy no-site hold once with the new smaller designs.
    record = blueprint._custom(state).get(KEY)
    legacy = (blueprint.origin_of(state, KEY) is None and isinstance(record, dict)
              and not record.get("tried_compact"))
    if not legacy and not blueprint.due(state, KEY, now=current):
        return None
    reason = "check and replant the farm plot" if built(state) else "build a walled farm plot at home"
    return LocalOpportunity(OpportunityKind.FARM_PLOT, SCORE, reason, location=house)


__all__ = ["BED", "KEY", "PLOT", "SIZE", "bed_size", "built", "center", "is_plot_center", "plant", "run_farm_plot",
           "select_farm_plot"]
