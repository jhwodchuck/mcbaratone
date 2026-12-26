"""Opt-in survival sugar cane cell, with a physically verified output chest.

Origin is existing soil with a water source to the east. North is collection,
south is the mechanism. The raised rear step permits a real top-face ray onto
the piston. A growing third stalk pulses the observer into dust on the solid
block behind the piston, breaking only the upper stalks.
"""
from collections import Counter
import math
import time

from ..common import directional_placement as directional
from ..common.chest_pairs import complete_screen
from ..common.combat_action import exclusive_combat_action
from ..common.container_reads import _safe_stand, _walk_to_stand, open_verified_container
from ..common.food_supply import _base_anchor, _plots
from ..common.food_workstation import _fresh_safe_position
from ..common.harness_ops import close_container
from ..common.inventory import count_item, select_item
from ..common.storage_catalog import catalog_for
from ..common.tasks import PlayerDeathDetected, SurvivalRecoveryRequired
from ..common.utility_circuits import _place_wire, _read
from ..common.utility_interactions import _call
from ..common.warehouse_planner import _player_sites
from ..observability import emit_diagnostic
from . import blueprint
from .house_upkeep import _house_origin

KEY = "cane_machine"
AIR = {"minecraft:air", "minecraft:cave_air"}
SOIL = {"minecraft:dirt", "minecraft:grass_block", "minecraft:sand"}
FLOOR = SOIL | {"minecraft:stone", "minecraft:cobblestone", "minecraft:stone_bricks", "minecraft:polished_andesite"}
CANE = "minecraft:sugar_cane"
REAR = (0, 2, 3)
CHEST = (0, 1, -2)
# Offset, item, stance. Keep the sight lines clear until each click is done.
PLAN = (
    ((0, 1, 1), "cobblestone", (-1, 1, 1)),
    ((0, 2, 1), "piston", (0, 1, -1)),
    ((0, 1, 3), "cobblestone", (-1, 1, 3)),
    ((0, 3, 1), "observer", REAR),
    ((0, 1, 2), "cobblestone", (-1, 1, 2)),
    ((0, 2, 2), "cobblestone", (-1, 1, 2)),
    ((0, 3, 2), "redstone", REAR),
    (CHEST, "chest", (-1, 1, -2)),
    ((0, 1, -1), "hopper", (0, 1, 0)),
    ((0, 1, 0), "sugar_cane", (-1, 1, 0)),
)
PROPERTIES = {
    "piston": {"facing": "north", "extended": "false"},
    "observer": {"facing": "north", "powered": "false"},
    "hopper": {"facing": "north", "enabled": "true"},
    "chest": {"type": "single", "waterlogged": "false"},
    "redstone": {"power": "0"},
}


def _at(origin, offset):
    return tuple(a + b for a, b in zip(origin, offset))


def _site(state):
    record = (getattr(state, "custom_data", None) or {}).get(KEY)
    if not isinstance(record, dict) or record.get("enabled") is not True:
        return None
    raw = record.get("origin")
    if (not isinstance(raw, (list, tuple)) or len(raw) != 3
            or any(type(v) is not int for v in raw)):
        return None
    x, y, z = raw
    home = _base_anchor(state) or _house_origin(state)
    if not home or abs(home[1] - y) > 3 or math.hypot(x - home[0], z - home[2]) > 24:
        return None
    excluded = blueprint.keep_out_of(state, _house_origin(state) or home, KEY)
    excluded.extend((px - 4, pz - 4, px + 4, pz + 4) for px, _, pz in _plots(state))
    if any(x + 1 >= lo and x - 1 <= hi and z + 3 >= near and z - 2 <= far
           for lo, near, hi, far in excluded):
        return None
    return tuple(raw)


def select(state, signals, cooldown_ready, now=None):
    from .local_opportunity import LocalOpportunity, OpportunityKind

    if not cooldown_ready or not getattr(signals, "safe_for_local_work", False):
        return None
    origin = _site(state)
    if origin and blueprint.due(state, KEY, now=now):
        return LocalOpportunity(OpportunityKind.CANE_MACHINE, 74, "build or check cane collector", location=origin)
    return None


def _matches(block, item):
    expected = "minecraft:" + ("redstone_wire" if item == "redstone" else item)
    return block["id"] == expected and all(
        block["state"].get(k) == v for k, v in PROPERTIES.get(item, {}).items())


def _survey(client, state, origin, count, *, core_only=False):
    x, y, z = origin
    rows = catalog_for(client, state).list_containers()
    if any(abs(px - x) <= 1 and z - 2 <= pz <= z + 3 and y <= py <= y + 3
           for _, (px, py, pz) in _player_sites(rows)):
        raise ValueError("protected container near machine")
    owned = {offset: item for offset, item, _ in PLAN[:count]}
    for dx in ((0, 1) if core_only else range(-1, 2)):
        for dz in range(-2, 4):
            if core_only and dx and dz:
                continue
            floor = _read(client, (x + dx, y, z + dz))
            if (dx, dz) == (1, 0):
                if floor["id"] != "minecraft:water" or floor["state"].get("level") != "0":
                    raise ValueError("missing source water east of cane")
            elif floor["id"] not in (SOIL if (dx, dz) == (0, 0) else FLOOR):
                raise ValueError(f"unsuitable ground at offset {(dx, dz)}")
            if core_only and dx:
                continue
            for dy in range(1, 4):
                offset = dx, dy, dz
                pos = _at(origin, offset)
                block = _read(client, pos)
                if offset in owned:
                    if not _matches(block, owned[offset]):
                        raise ValueError(f"changed {owned[offset]} at {pos}")
                elif count == len(PLAN) and dx == dz == 0 and block["id"] == CANE:
                    continue
                elif block["id"] not in AIR:
                    raise ValueError(f"occupied at {pos}")
    for dx, dz in ((0, -3), (1, -2), (-1, -2)):
        if _read(client, (x + dx, y + 1, z + dz))["id"] not in AIR:
            raise ValueError("output chest needs clearance")


def _position(client):
    here = _fresh_safe_position(client, require_grounded=True)
    if not here or not directional._ready(client):
        raise ValueError("unsafe or unverified survival state")
    return tuple(map(math.floor, here))


def _approach(client, stand):
    here = _position(client)
    if (not _safe_stand(client, stand) or math.dist(here, stand) > 40
            or (here != stand and not _walk_to_stand(client, stand, math.dist(here, stand)))
            or _position(client) != stand or not _safe_stand(client, stand)):
        raise ValueError(f"could not verify safe stand at {stand}")


def _place(client, pos, item):
    held = "minecraft:" + item
    if item in ("piston", "observer", "hopper"):
        return directional.place_directional(client, pos, held, "north", properties=PROPERTIES[item], require_air=True)
    screen = _call(client, "get_screen")
    if (screen.get("sync_id") != 0 or screen.get("cursor_empty") is not True
            or not select_item(client, held, allow_swap=True)
            or directional._held_count(client, held) < 1 or not directional._ready(client)
            or _read(client, pos)["id"] not in AIR):
        return False
    if item == "redstone":
        _place_wire(client, pos)
        return True
    reply = _call(client, "place_block", **dict(zip("xyz", pos)), block=held,
                  expected_item=held, expected_placed_block=held, support_face="up")
    return reply.get("placed") is True and reply.get("postcondition_verified") is True


def _output(client, origin):
    chest = _at(origin, CHEST)
    screen = open_verified_container(client, chest, attempts=1, allow_recovery_access=False)
    if screen is None:
        raise ValueError("output unavailable")
    try:
        slots = complete_screen(screen, 27)["slots"]
        if not _matches(_read(client, chest), "chest"):
            raise ValueError("output chest changed")
        return sum(s["count"] for s in slots if s["slot"] < 27 and s["id"] == CANE)
    finally:
        close_container(client)


def _starter_cane(client, state, origin, needed):
    """Nothing else gathers cane: take the starter stalk from a wild patch.

    Skip when the pack or one managed home chest can already supply it.
    """
    from . import starter_cane
    from .machine_materials import managed_count

    if CANE not in needed or count_item(client, CANE) >= needed[CANE] or managed_count(state, CANE) >= needed[CANE]:
        return
    x, _, z = origin
    ok, reason = starter_cane.fetch(client, _base_anchor(state) or origin, keep_out=[(x - 1, z - 2, x + 1, z + 3)])
    if not ok:
        raise ValueError(f"no starter cane: {reason}")


def run(client, state):
    from .machine_materials import supply

    origin = _site(state)
    if not origin:
        return False, "no designated safe cane site", 0, 0
    record = state.custom_data[KEY]
    record["next_check"] = time.time() + 1200
    start = count = record.get("placed", 0)
    try:
        if (type(count) is not int or not 0 <= count <= len(PLAN)
                or (count and record.get("bound_origin") != list(origin))):
            raise ValueError("invalid or relocated machine record")
        _position(client)
        _survey(client, state, origin, count)
        if count < len(PLAN):
            if not directional.directional_available(client):
                raise ValueError("directional placement unavailable")
            if _call(client, "get_version").get("capabilities", {}).get("utility_blocks_v1") is not True:
                raise ValueError("guarded block placement unavailable")
            needed = Counter("minecraft:" + item for _, item, _ in PLAN[count:])
            _starter_cane(client, state, origin, needed)
            if not supply(client, state, needed):
                raise ValueError("missing machine materials")
        for offset, item, stance in PLAN[count:]:
            pos = _at(origin, offset)
            _approach(client, _at(origin, stance))
            _survey(client, state, origin, count, core_only=count > start)
            with exclusive_combat_action(client, blocking=False) as acquired:
                if not acquired:
                    raise ValueError("busy with defence")
                if (_position(client) != _at(origin, stance) or _read(client, pos)["id"] not in AIR
                        or not _place(client, pos, item) or not _matches(_read(client, pos), item)):
                    raise ValueError(f"unverified {item} at {pos}")
                count += 1
                record.update(placed=count, bound_origin=list(origin))
        if count > start:
            _survey(client, state, origin, count)
        total = _output(client, origin)
        last = record.get("output_cane")
        gain = max(0, total - last) if type(last) is int and last >= 0 and start == count else 0
        record.update(verified_at=time.time(), output_cane=total, last_gain=gain)
        if gain:
            record["last_yield_at"] = time.time()
        detail = f"verified cane machine, chest {total}, increase {gain}"
        emit_diagnostic("cane_machine", origin=origin, placed=count - start, output=total, gain=gain)
        return count > start or gain > 0, detail, 0, count - start + gain
    except (PlayerDeathDetected, SurvivalRecoveryRequired):
        raise
    except Exception as exc:
        emit_diagnostic("cane_machine", origin=origin, step=count, error=str(exc))
        return False, f"cane machine stopped at step {count}: {exc}", 0, count - start if type(count) is int else 0
