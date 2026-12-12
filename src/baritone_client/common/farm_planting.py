"""Bounded, close-range planting without weakening block visibility checks."""

from .tasks import PlayerDeathDetected, SurvivalRecoveryRequired
from math import dist, isfinite


def _within_block_reach(client, x, y, z):
    """Prefer a nearby standing point; the bridge still verifies the real ray."""
    try:
        live = client.transport.dispatch("get_state", {})
        position = live["position"]
        eyes = (float(position["x"]), float(position["y"]) + 1.62, float(position["z"]))
        return (live.get("is_dead") is False and float(live["health"]) >= 14
                and all(isfinite(value) for value in eyes)
                and dist(eyes, (x + .5, y + .5, z + .5)) <= 4.0)
    except (PlayerDeathDetected, SurvivalRecoveryRequired):
        raise
    except Exception:
        return False


TILLABLE = frozenset({"minecraft:dirt", "minecraft:coarse_dirt", "minecraft:grass_block", "minecraft:farmland"})
_AIR = {"minecraft:air", "minecraft:cave_air"}


def prepare_farmland(client, x, y, z):
    """Observe each soil transition before spending a seed or another hoe use."""
    from . import farming
    from .farm_plot_evidence import _block_data

    def read(height):
        return (_block_data(client, (x, height, z)) or {}).get("id")

    soil = read(y)
    if soil == "minecraft:farmland":
        return True
    if soil not in TILLABLE or read(y + 1) not in _AIR:
        return False
    hoe = "minecraft:wooden_hoe"
    if not farming.count_item(client, hoe) and not farming.craft(client, hoe, 1):
        return False
    if not farming.select_item(client, hoe, allow_swap=True):
        return False
    for _ in range(2 if soil == "minecraft:coarse_dirt" else 1):
        if read(y) != soil or read(y + 1) not in _AIR:
            return False
        client.transport.dispatch("look_at", {"x": x + .5, "y": y + 1.0, "z": z + .5})
        farming.time.sleep(.15)
        client.transport.dispatch("interact_block", {"x": x, "y": y, "z": z})
        for _ in range(4):
            farming.time.sleep(.1)
            current = read(y)
            if current != soil:
                break
        if current == "minecraft:farmland":
            return True
        if soil != "minecraft:coarse_dirt" or current != "minecraft:dirt":
            return False
        soil = current
    return False


def repair_plot_gap(client, origin, gaps):
    """Patch at most one supported, reachable hole inside an irrigated farm."""
    from . import farming, harness_ops
    from .farm_plot_evidence import _block_data

    def read(pos):
        return (_block_data(client, pos) or {}).get("id")

    if not farming.farm_surface_safe(client):
        return
    center = _block_data(client, origin) or {}
    water_state = center.get("state")
    if (center.get("id") != "minecraft:water" or not isinstance(water_state, dict)
            or str(water_state.get("level")) != "0"):
        return
    for x, y, z in gaps:
        if y != origin[1] or max(abs(x - origin[0]), abs(z - origin[2])) > 2:
            continue
        if read((x, y, z)) not in _AIR or read((x, y + 1, z)) not in _AIR:
            continue
        if read((x, y - 1, z)) not in {"minecraft:dirt", "minecraft:stone", "minecraft:grass_block"}:
            continue
        adjacent = [(x + dx, y, z + dz) for dx, dz in ((1, 0), (-1, 0), (0, 1), (0, -1))]
        if sum(max(abs(px - origin[0]), abs(pz - origin[2])) <= 2
               and read((px, y, pz)) == "minecraft:farmland" for px, _, pz in adjacent) < 2:
            continue
        if not _within_block_reach(client, x, y, z) or not farming.farm_surface_safe(client):
            continue
        material = next((i for i in farming._FARM_SOIL_ITEMS if farming.count_item(client, i)), None)
        if not material or read((x, y, z)) not in _AIR or read((x, y + 1, z)) not in _AIR:
            return
        # Planting re-reads the surface independently. Never clear a new obstruction.
        try:
            harness_ops.place_block_exact(client, x, y, z, material, allow_break=False)
        except (PlayerDeathDetected, SurvivalRecoveryRequired):
            raise
        except Exception as exc:
            print(f"Farm soil repair deferred at {(x, y, z)} ({type(exc).__name__})")
        return


def _plant_non_wheat_crop(client, x, y, z, crop_item):
    """Plant one observed crop type on empty tillable soil."""
    from . import farming
    from .inventory import count_item, select_item

    if farming._block_id(client, x, y + 1, z) not in {"minecraft:air", "minecraft:cave_air"}:
        return False
    if (not prepare_farmland(client, x, y, z) or count_item(client, crop_item) < 1
            or farming._block_id(client, x, y + 1, z) not in _AIR):
        return False
    if not select_item(client, crop_item, allow_swap=True):
        return False
    client.transport.dispatch("look_at", {"x": x + .5, "y": y + 1.0, "z": z + .5})
    client.transport.dispatch("interact_block", {"x": x, "y": y, "z": z})
    expected_crop = {
        "minecraft:carrot": "minecraft:carrots",
        "minecraft:potato": "minecraft:potatoes",
        "minecraft:beetroot_seeds": "minecraft:beetroots",
    }[crop_item]
    for _ in range(4):
        if farming._block_id(client, x, y + 1, z) == expected_crop:
            return True
        farming.time.sleep(0.1)
    return False


def plant_farm_tiles(client, tiles, *, crop_item="minecraft:wheat_seeds"):
    """Plant from a reachable stand first, avoiding needless crop trampling.

    Wheat remains the default for existing callers. Maintenance may pass a
    directly observed carrot, potato, or beetroot crop's planting item.
    """
    from . import farming

    if crop_item not in {
        "minecraft:wheat_seeds", "minecraft:carrot", "minecraft:potato",
        "minecraft:beetroot_seeds",
    }:
        return 0
    planted = 0
    for x, y, z in tiles:
        if farming.count_item(client, crop_item) < 1:
            break
        try:
            plant = (
                (lambda: farming._till_and_plant_tile(client, x, y, z))
                if crop_item == "minecraft:wheat_seeds"
                else (lambda: _plant_non_wheat_crop(client, x, y, z, crop_item))
            )
            if _within_block_reach(client, x, y, z) and plant():
                planted += 1
                continue
            if not farming.goto(client, x, y + 1, z, timeout=15,
                                tolerance=1.5, radius=1):
                continue
            if plant():
                planted += 1
        except (PlayerDeathDetected, SurvivalRecoveryRequired):
            raise
        except Exception as exc:
            print(f"  Farm planting skipped {(x, y, z)}: {exc}")
    return planted
