"""Start a walled bed from one local seed source, without a roaming mine."""

from math import dist
import time

from .farm_crop_identity import _age, _successful_data
from .farm_maintenance import plot_on_cooldown
from .farm_plot_evidence import _block_data
from .farm_site_travel import farm_goto, farm_site_fenced
from .food_workstation import _settled_safe_position
from .home_surface import HOME_RADIUS, protect_home_route
from .inventory import count_item, free_inventory_slots
from .survival_farm import _hostile_close
from .tasks import PlayerDeathDetected, SurvivalRecoveryRequired
from .wheat_recovery import stock_home_seeds

SEEDS = "minecraft:wheat_seeds"
WHEAT = "minecraft:wheat"
GRASS = "minecraft:short_grass"


def _source(client, state, home, middle):
    """Prefer mature wheat on a saved patch, even if its irrigation is gone."""
    from .food_supply import _plots

    plots = [p for p in _plots(state) if p != middle and not plot_on_cooldown(state, p)
             and not farm_site_fenced(state, p)]
    data = _successful_data(client.transport.dispatch("find_blocks", {
        "blocks": [WHEAT, GRASS], "radius": int(HOME_RADIUS), "limit": 128, "center": dict(zip("xyz", home)),
    }))
    candidates = {WHEAT: [], GRASS: []}
    for row in (data or {}).get("found", []):
        pos = x, y, z = tuple(row[k] for k in "xyz")
        if (not all(type(v) is int for v in pos) or dist(home, pos) > HOME_RADIUS
                or abs(y - home[1]) > 5 or farm_site_fenced(state, pos)):
            continue
        crop = row.get("block")
        if crop == WHEAT and any(py + 1 == y and max(abs(px - x), abs(pz - z)) <= 2
                                 for px, py, pz in plots):
            candidates[WHEAT].append(pos)
        elif crop == GRASS:
            candidates[GRASS].append(pos)
    # Alternate the two sources and advance before travel. An unreachable
    # mature plant must not win every pass, even if it is the only wheat.
    cursors = getattr(client, "_farm_seed_cursors", {})
    client._farm_seed_cursors = cursors
    for cells in candidates.values():
        cells.sort(key=lambda pos: (dist(home, pos), pos))
    remaining = {crop: len(cells) for crop, cells in candidates.items()}
    for _ in range(min(8, sum(remaining.values()))):
        crop = cursors.get("next", WHEAT)
        if not remaining[crop]:
            crop = GRASS if crop == WHEAT else WHEAT
        cursors["next"] = GRASS if crop == WHEAT else WHEAT
        cells = candidates[crop]
        index = cursors.get(crop, 0) % len(cells)
        cursors[crop] = index + 1
        remaining[crop] -= 1
        pos = cells[index]
        if _confirmed(client, pos, crop):
            return pos, crop


def _confirmed(client, pos, crop):
    x, y, z = pos
    soil = _block_data(client, (x, y - 1, z)) or {}
    plant = _block_data(client, pos) or {}
    if soil.get("loaded") is not True or plant.get("loaded") is not True or plant.get("id") != crop:
        return False
    if crop == WHEAT:
        return soil.get("id") == "minecraft:farmland" and _age(plant) == 7
    return soil.get("id") == "minecraft:grass_block"


def _ready(client, goal, reach):
    here = _settled_safe_position(client)
    if not here or dist(here, goal) > reach:
        return False
    live = _successful_data(client.transport.dispatch("get_state", {})) or {}
    return (live.get("health", 0) >= 16 and live.get("food_level", 0) >= 12
            and live.get("world_time", -1) % 24000 < 11500
            and free_inventory_slots(client) >= 2 and not _hostile_close(client, live))


@protect_home_route(surface_work=True, safe_movement=True)
def _collect(client, x, y, z, pos, crop, middle):
    # Use the home height for the surface guard, including on sloping ground.
    if not farm_goto(client, *pos, timeout=35, tolerance=1.0, radius=1):
        return False
    if not _ready(client, pos, 1.0) or not _confirmed(client, pos, crop):
        return False
    client.transport.dispatch("attack_block", dict(zip("xyz", pos)))
    for _ in range(8):
        time.sleep(.2)
        if count_item(client, SEEDS) > 0:
            mx, my, mz = middle
            return farm_goto(client, mx, my + 1, mz, timeout=40, tolerance=3.0, radius=2)
    return False


def starter_seeds(client, state, middle):
    """One bounded pickup. Only actual inventory can authorize planting."""
    from .food_supply import _base_anchor

    try:
        if count_item(client, SEEDS) > 0:
            return True
        home = _base_anchor(state)
        if (not home or getattr(client, "_protected_home_anchor", None) != home
                or dist(home[::2], middle[::2]) > HOME_RADIUS or farm_site_fenced(state, middle)):
            return False
        if not stock_home_seeds(client, state, 8):
            return False
        if count_item(client, SEEDS) > 0:
            return True
        if not _ready(client, home, 36):
            return False
        source = _source(client, state, home, middle)
        if not source:
            return False
        pos, crop = source
        # A failed seed pickup must never request a home tunnel.
        previous = getattr(client, "_below_home_egress_after", 0.0)
        client._below_home_egress_after = float("inf")
        try:
            picked = _collect(client, *home, pos, crop, middle)
        finally:
            client._below_home_egress_after = previous
        print(f"FARM PLOT: seed source {crop} at {pos}, returned with seeds={bool(picked)}")
        return bool(picked)
    except (PlayerDeathDetected, SurvivalRecoveryRequired):
        raise
    except Exception as exc:
        print(f"FARM PLOT: seed recovery deferred ({exc})")
        return False
