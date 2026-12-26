"""Select a short uphill goal for supervised egress, never issue movement here."""

from collections import Counter
import math

from ..inventory_evidence import observed_free_slots
from ..observability import emit_diagnostic
from . import crafting_grid, crafting_workstation, inventory, pearl_recovery, pearl_shelter
from . import resources, workstation_ledger
from .combat_action import exclusive_combat_action
from .path_lighting import _read
from .water_hazards import fenced_hazard

STONE = "minecraft:stone_pickaxe"
COBBLE = "minecraft:cobblestone"
STICK = "minecraft:stick"
TABLE = workstation_ledger.TABLE
ROCK = pearl_recovery.GROUND | {COBBLE, "minecraft:cobbled_deepslate",
                               "minecraft:coal_ore", "minecraft:iron_ore", "minecraft:copper_ore",
                               "minecraft:lapis_ore"}
DRY = ROCK | pearl_recovery.AIR
LEG = 5
SIDE = (2, 3, 4)
REPLACE = 32
MINIMUM = 10
# Baritone's default acceptableThrowawayItems. With allowInventory false it
# pillars only with a stack already in the hotbar.
THROWAWAY = ("minecraft:cobblestone", "minecraft:dirt", "minecraft:stone", "minecraft:netherrack")
KEEP = ("_pickaxe", "_sword", "_axe", "minecraft:bow", "minecraft:crossbow", "minecraft:shield",
        "minecraft:water_bucket", "minecraft:ender_pearl")
ARMOR = ("_helmet", "_chestplate", "_leggings", "_boots")


def _record(reason, **fields):
    emit_diagnostic("pearl_ascent", reason=reason, **fields)


def _pack(client):
    raw = _read(client, "get_inventory")
    free = observed_free_slots(raw)
    if free is None:
        raise ValueError("unverified_ascent_pack")
    counts = Counter()
    picks = []
    for row in raw["inventory"]:
        item = row["id"]
        counts[item] += row["count"]
        if item in resources.PICKAXE_ITEMS and row["count"]:
            damage = row.get("damage")
            maximum = row.get("max_damage", resources.PICKAXE_MAX_DAMAGE[item])
            if (type(damage) is not int or type(maximum) is not int
                    or not 0 <= damage <= maximum or row["count"] != 1):
                raise ValueError("unverified_pick_wear")
            picks.append((maximum - damage, item, row["slot"]))
    return free, counts, max(picks, default=(0, None, None))


def _table(client, start, carried):
    x, y, z = start
    blocks = pearl_recovery._view(client, start, 3)
    existing = [p for p, block in blocks.items() if block == TABLE]
    if existing:
        return min(existing, key=lambda p: math.dist(start, p))
    if not carried or workstation_ledger.near_home(client):
        return None
    live = _read(client, "get_state")
    pos = live["position"]
    px, py, pz = (pos[k] for k in "xyz")
    if (any(type(n) not in (int, float) or not math.isfinite(n) for n in (px, py, pz))
            or tuple(map(math.floor, (px, py, pz))) != start):
        raise ValueError("invalid_table_stance")
    for radius in (1, 2):
        for i, j in pearl_recovery.SIDES:
            dx, dz = radius * i, radius * j
            target = x + dx, y, z + dz
            # The player's bounding box can cross the next block boundary.
            if abs(px - target[0] - .5) < .82 and abs(pz - target[2] - .5) < .82:
                continue
            if radius == 2 and any(pearl_recovery._block(client, (x + i, h, z + j))
                                   not in pearl_recovery.AIR for h in (y, y + 1)):
                continue
            if (pearl_recovery._block(client, target) in pearl_recovery.AIR
                    and pearl_recovery._block(client, (x + dx, y - 1, z + dz)) in ROCK
                    and pearl_recovery._block(client, (x + dx, y + 1, z + dz)) in pearl_recovery.AIR
                    and pearl_shelter._safe(client, start)):
                if not workstation_ledger.place_temporary(client, target):
                    _record("placement_unverified", table=target)
                    raise ValueError("unverified_ascent_table")
                return target
    return None


def _stock_hotbar(client):
    """Swap a throwaway stack into a spare hotbar slot. Keep the selected slot.

    Live A1 2026-12-18: 37 cobblestone sat in slot 9 behind a full hotbar,
    so every pillar route was impossible and Baritone searched 13 million
    moves for each 5-block leg before failing, for ten hours.
    """
    raw = _read(client, "get_inventory")
    rows = {row["slot"]: row for row in raw["inventory"] if type(row.get("slot")) is int}
    held = raw.get("selected_slot")
    filled = lambda row: row and row.get("count") and row.get("id") not in pearl_recovery.AIR
    hotbar = [rows.get(i) for i in range(9)]
    if any(filled(row) and row["id"] in THROWAWAY for row in hotbar):
        return True
    stock = [row for slot, row in rows.items() if 9 <= slot <= 35
             and filled(row) and row["id"] in THROWAWAY]
    if not stock:
        _record("no_throwaway")
        return True  # A staircase through rock may still work.
    source = max(stock, key=lambda row: row["count"])

    def rank(slot):
        row = hotbar[slot]
        if not filled(row):
            return 0
        return 1 if row["id"].endswith(ARMOR) else 2

    spare = [slot for slot in range(9) if slot != held
             and not (filled(hotbar[slot]) and hotbar[slot]["id"].endswith(KEEP))]
    if not spare:
        _record("no_spare_hotbar")
        return True
    target = min(spare, key=lambda slot: (rank(slot), slot))
    client.transport.dispatch("close_screen", {})
    client.transport.dispatch("inventory_click", {"slot": source["slot"], "type": "SWAP", "button": target})
    after = {row["slot"]: row for row in _read(client, "get_inventory")["inventory"]}
    moved = after.get(target, {})
    if moved.get("id") != source["id"] or moved.get("count") != source["count"]:
        _record("throwaway_swap_unverified", source=source["slot"], target=target)
        return False
    _record("throwaway_stocked", item=source["id"], target=target)
    return True


def _craft_recovery_sticks(client, counts):
    """Craft one batch from carried plain planks in the player grid."""
    from .crafting_engine import manual_spec

    if sum(count for item, count in counts.items() if item.endswith("_planks")) < 2:
        return False
    if not crafting_grid.open_player_grid(client):
        return False
    menu = crafting_grid.read_menu(client, player=True)
    if menu is None:
        return False
    planks = {item: count for item, count in
              crafting_grid._counts(menu, menu.ingredients).items()
              if item.endswith("_planks")}
    recipe = manual_spec(STICK, planks)
    if recipe is None:
        return False
    # The catalog describes table slots. This two-cell recipe also fits the
    # player grid, where the second row begins at slot 3 instead of slot 4.
    placements = [(item, slot - (slot - 1) // 3) for item, slot in recipe["placements"]]
    return crafting_grid.craft_recipe(
        client, STICK, placements, output_per_recipe=recipe["output"], player=True,
    )


def prepare_pick(client) -> bool:
    """Prefer an intact pick by slot. Make at most one with carried inputs."""
    from .pearl_egress import _cell, _fit, _stopped

    with exclusive_combat_action(client, blocking=False, wait_seconds=.35) as owned:
        if not owned or pearl_recovery._pending(client):
            _record("controls_busy")
            return False
        live = _read(client, "get_state")
        if not _fit(live) or not _stopped(live) or live.get("is_on_ground") is not True:
            return False
        start = _cell(live)
        free, counts, best = _pack(client)
        if best[0] < REPLACE and free and counts[COBBLE] >= 3:
            if counts[STICK] < 2 and free >= 2:
                if not pearl_shelter._safe(client, start):
                    return False
                old_sticks = counts[STICK]
                crafted = _craft_recovery_sticks(client, counts)
                free, counts, best = _pack(client)
                if crafted:
                    if counts[STICK] != old_sticks + 4:
                        _record("stick_delta_missing")
                        return False
                    _record("sticks_crafted")
                elif counts[STICK] != old_sticks:
                    _record("stick_craft_unverified")
                    return False
            table = None
            if free and counts[STICK] >= 2 and counts[COBBLE] >= 3:
                if not pearl_shelter._safe(client, start):
                    return False
                table = _table(client, start, counts[TABLE])
            if table:
                if not pearl_shelter._safe(client, start):
                    return False
                try:
                    if not (crafting_workstation._interact_with_table(client, table)
                            and crafting_grid.craft_catalog_recipe(client, STONE)):
                        _record("pick_craft_unverified", table=table)
                        return False
                finally:
                    inventory._safe_close_screen(client, "ascent pick")
                _, after, best = _pack(client)
                if after[STONE] != counts[STONE] + 1 or best[0] < REPLACE:
                    _record("pick_delta_missing", table=table)
                    return False
                _record("pick_replaced", table=table, uses=best[0])
        uses, item, slot = best
        if uses < MINIMUM:
            _record("insufficient_pick", uses=uses, minimum=MINIMUM, free=free,
                    sticks=counts[STICK], cobblestone=counts[COBBLE], tables=counts[TABLE],
                    planks=sum(n for name, n in counts.items() if name.endswith("_planks")))
            return False
        return (inventory.select_item(client, item, slot=slot, allow_swap=True)
                and _stock_hotbar(client))


def _dry_column(client, start, goal, view):
    x, _, z = goal
    # A view omits air. Verify every block in the shaft individually, including
    # the cap above head height. A loaded probe in each adjacent column also
    # verifies the chunks supplying the surrounding view at chunk boundaries.
    for h in range(start[1], goal[1] + 3):
        if pearl_recovery._block(client, (x, h, z)) not in DRY:
            return False
        for dx, dz in pearl_recovery.SIDES:
            neighbor = x + dx, h, z + dz
            if h == start[1]:
                if pearl_recovery._block(client, neighbor) not in DRY | {TABLE}:
                    return False
            elif view.get(neighbor, "minecraft:air") not in DRY:
                return False
    return True


def _lava_columns(client, start):
    """Reject a shaft beside lava through the next two climbs, including both caps."""
    x, y, z = start
    radius = LEG + 1
    center = dict(x=x, y=y + radius, z=z)
    scan = _read(client, "find_blocks", blocks=["minecraft:lava"], center=center,
                 radius=radius, limit=4096)
    rows = scan.get("found")
    if (scan.get("complete") is not True or scan.get("center") != center
            or scan.get("dimension") != "minecraft:overworld" or not isinstance(rows, list)
            or type(scan.get("count")) is not int or len(rows) != scan["count"] or len(rows) >= 4096):
        raise ValueError("invalid lava scan")
    blocked = set()
    for row in rows:
        if (not isinstance(row, dict) or row.get("block") != "minecraft:lava"
                or any(type(row.get(k)) is not int or abs(row[k] - v) > radius
                       for k, v in center.items())):
            raise ValueError("invalid lava position")
        blocked.update((row["x"] + i, row["z"] + j) for i, j in ((0, 0), *pearl_recovery.SIDES))
    if (x, z) in blocked:
        _record("lava_overhead", position=start, nearest_y=min(r["y"] for r in rows
                if abs(r["x"] - x) + abs(r["z"] - z) <= 1))
    return blocked


def next_leg(client, start, anchor, bounds, landing=None):
    """Return a verified intermediate goal only. The caller owns route safety."""
    from .pearl_egress import _cell, _outside

    x, y, z = start
    top = landing[1] if landing else min(anchor[1], bounds[4]) - 10
    if top <= y + LEG or not _outside(start, anchor, bounds) or fenced_hazard(client, x, z):
        return None
    if _cell(_read(client, "get_state")) != start or not prepare_pick(client):
        _record("pick_not_ready", position=start)
        return None
    try:
        blocked = _lava_columns(client, start)
    except ValueError:
        _record("lava_scan_unverified", position=start)
        return None
    view = pearl_recovery._view(client, start, LEG + 2)
    previous = getattr(client, "_pearl_egress_last", None)
    goals = [(x + i, y + LEG, z + j) for i, j in ((0, 0), *pearl_recovery.SIDES)]
    goals.sort(key=lambda p: (p == previous, p[::2] != start[::2],
                              math.dist(p, landing) if landing else 0))
    for goal in goals:
        if (goal[::2] in blocked or not _outside(goal, anchor, bounds)
                or fenced_hazard(client, goal[0], goal[2])):
            continue
        if _dry_column(client, start, goal, view) and _cell(_read(client, "get_state")) == start:
            _record("dry_leg", position=start, target=goal)
            return goal
    goal = _side_leg(client, start, anchor, bounds, landing, blocked)
    if goal and _cell(_read(client, "get_state")) == start:
        client._pearl_side_from = start
        _record("side_leg", position=start, target=goal)
        return goal
    _record("no_dry_leg", position=start)
    return None


def _dry(client, cells):
    try:
        return all(pearl_recovery._block(client, cell) in DRY for cell in cells)
    except ValueError as exc:
        if str(exc) in ("wet block", "unloaded block"):
            return False
        raise


def _side_leg(client, start, anchor, bounds, landing, blocked):
    """Tunnel a few blocks sideways in dry rock to a column with a dry shaft.

    Live A1 2026-12-18: a lake sat four blocks above the climb, in every
    adjacent column too, so no vertical leg was dry and the hunter waited.
    """
    from .pearl_egress import _outside

    x, y, z = start
    back = getattr(client, "_pearl_side_from", None)
    sides = sorted(pearl_recovery.SIDES, key=lambda d: math.dist(
        (x + d[0] * SIDE[-1], z + d[1] * SIDE[-1]), landing[::2]) if landing else 0)
    for i, j in sides:
        for k in range(1, SIDE[-1] + 1):
            cx, cz = x + i * k, z + j * k
            # Tunnel cell, its cap, and the walls on both sides of the bore.
            walls = [(cx + j * s, h, cz + i * s) for s in (-1, 1) for h in (y, y + 1)]
            if (not _dry(client, [(cx, h, cz) for h in (y - 1, y, y + 1, y + 2)] + walls)
                    or pearl_recovery._block(client, (cx, y - 1, cz)) not in ROCK):
                break
            goal = (cx, y, cz)
            if (k not in SIDE or (cx, cz) in blocked or not _outside(goal, anchor, bounds)
                    or fenced_hazard(client, cx, cz)
                    or (back and math.dist(goal, back) < math.dist(start, back))):
                continue
            shaft = [(cx + a, h, cz + b) for h in range(y + 2, y + LEG + 3)
                     for a, b in ((0, 0), *pearl_recovery.SIDES)]
            # Removing the last tunnel block also exposes its forward face.
            front = [(cx + i, h, cz + j) for h in (y, y + 1)]
            if _dry(client, front) and _dry(client, shaft):
                return goal
    return None
