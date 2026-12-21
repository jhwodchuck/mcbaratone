"""Inspect a completed pen from outside before descending into its yard."""

from math import dist, hypot

from ..common import inventory, navigation, pearl_shelter
from ..common.combat_action import exclusive_combat_action
from ..common.path_lighting import AIR, INTERRUPTS, _read
from ..common.site_selection import _NATURAL_GROUND
from ..common.tunnel_travel_defense import _snapshot_failure
from . import animal_pen as pen, pen_herd
from .pack_upkeep import WOODS

GROUND = (_NATURAL_GROUND | pen.DIGGABLE_ROCK | pearl_shelter.SOLID) - {"minecraft:mud"}
RAILS = {f"minecraft:{wood}_fence" for wood in WOODS} | {
    "minecraft:cobblestone_wall", "minecraft:cobbled_deepslate_wall", "minecraft:stone_brick_wall"}
STEPS = {"minecraft:polished_andesite_stairs", "minecraft:stone_stairs",
         "minecraft:cobblestone_stairs", "minecraft:stone_brick_stairs"}


def _at(client, point):
    row = _read(client, "get_block", **dict(zip("xyz", point)))
    if (row.get("loaded") is not True or not isinstance(row.get("id"), str)
            or not isinstance(row.get("state"), dict)
            or str(row["state"].get("waterlogged", "false")).lower() != "false"):
        raise ValueError(f"unverified pen block at {point}")
    return row


def _survey(client, origin):
    # All 11 cubed cells fit the limit, including the highest rim. Sparse
    # results prove presence only. Confirm proposed repairs with get_block.
    x, y, z = origin
    center = (x + 3, y + 1, z + 2)
    point = dict(zip("xyz", center))
    data = _read(client, "find_blocks", center=point, radius=5, blocks=sorted(GROUND | RAILS), limit=1500)
    rows = data["found"]
    if (data.get("complete") is not True or data.get("center") != point
            or data.get("dimension") != "minecraft:overworld"
            or not isinstance(rows, list) or data.get("count") != len(rows)):
        raise ValueError("incomplete pen survey")
    blocks = {}
    for row in rows:
        if not isinstance(row, dict):
            raise ValueError("invalid pen survey row")
        cell = tuple(row[k] for k in "xyz")
        if (row["block"] not in GROUND | RAILS or cell in blocks or row.get("loaded") is False
                or any(type(i) is not int or abs(i - j) > 5 for i, j in zip(cell, center))):
            raise ValueError("invalid pen survey")
        blocks[cell] = row["block"]
    return blocks


def _rim(blocks, origin):
    # A fence below an elevated walkway cannot stop a mob dropping in.
    # Inspect the ledge one row behind the landing too, excluding the stairs.
    x, y, z = origin
    columns = [(i, j) for i, j in pen._margin(x, z)
               if x <= i < x + pen.SIZE or z - 1 <= j < z + pen.SIZE]
    columns.extend((i, z - 2) for i in range(x, x + pen.SIZE))
    for i, j in columns:
        for h in range(y + pen.MAX_RISE, y, -1):
            if blocks.get((i, h, j)) in GROUND:
                if blocks.get((i, h + 1, j)) not in RAILS:
                    raise ValueError(f"open elevated pen rim at {(i, h + 1, j)}")
                break


def _exit(client, gate, grade):
    """Verify a landing and reversible steps all the way back to street height."""
    x, feet, z = gate
    level = feet - 1
    if abs(level - grade) > pen.MAX_RISE:
        raise ValueError("pen outside expected grade")
    for offset in range(1, pen.MAX_RISE + 4):
        j = z - offset
        previous = level
        for h in range(previous + 1, previous - 2, -1):
            block = _at(client, (x, h, j))
            if block["id"] in AIR:
                continue
            stairs = block["id"] in STEPS
            props = block.get("state", {})
            if stairs and (props.get("half") != "bottom" or props.get("facing") != "north"
                           or props.get("shape") != "straight"):
                raise ValueError(f"unsafe pen stairs at {(x, h, j)}")
            if not stairs and block["id"] not in GROUND:
                raise ValueError(f"blocked pen return at {(x, h, j)}")
            if offset == 1 and (stairs or h != previous):
                raise ValueError(f"uneven pen landing at {(x, h, j)}")
            level = h
            break
        else:
            raise ValueError(f"missing pen step near {(x, previous, j)}")
        if any(_at(client, (x, h, j))["id"] not in AIR for h in range(level + 1, level + 4)):
            raise ValueError(f"blocked pen headroom near {(x, level, j)}")
        if offset >= 2 and not stairs and level == grade:
            return
    raise ValueError("pen return does not reach street")


def _inspect(client, origin, grade):
    blocks = _survey(client, origin)
    gate = pen.gate_cell(origin)
    _exit(client, gate, grade)
    _rim(blocks, origin)
    holes = [cell for cell, role in pen.pen_plan(origin)
             if role == "floor" and blocks.get(cell) not in GROUND]
    if len(holes) > 1:
        raise ValueError(f"pen floor damaged at {holes[0]} ({len(holes)} cells)")
    if holes:
        x, y, z = holes[0]
        if (_at(client, holes[0])["id"] not in AIR or _at(client, (x, y - 1, z))["id"] not in GROUND
                or _at(client, (x, y + 1, z))["id"] not in AIR):
            raise ValueError(f"unsupported or obstructed pen floor at {holes[0]}")
    block = _at(client, gate)
    if block["id"] in AIR:
        return holes[0] if holes else gate
    if not block["id"].endswith("_fence_gate") or block.get("state", {}).get("facing") not in ("north", "south"):
        raise ValueError(f"unexpected pen gate at {gate}")
    return holes[0] if holes else None


def _clear(client, stand, cell):
    frame = _read(client, "get_combat_snapshot", radius=12)
    if (frame.get("radius") != 12 or frame.get("serialization_errors")
            or _snapshot_failure(frame, stand, stand, None)):
        return False
    for entity in frame["entities"]:
        p = entity["position"]
        if hypot(p["x"] - cell[0] - .5, p["z"] - cell[2] - .5) < 1.5:
            return False
    return True


def _place(client, stand, cell, item, gate):
    x, y, z = cell
    with exclusive_combat_action(client, blocking=False) as owned:
        if not owned or not pearl_shelter._safe(client, stand) or not inventory.select_item(client, item, allow_swap=True):
            return False
        if gate:
            _read(client, "look", yaw=0.0, pitch=35.0)
        if (_at(client, cell)["id"] not in AIR or _at(client, (x, y - 1, z))["id"] not in GROUND
                or not _clear(client, stand, cell) or not pearl_shelter._safe(client, stand)):
            return False
        _read(client, "place_block", x=x, y=y, z=z, block=item, expected_item=item, support_face="up")
        return _at(client, cell)["id"] == item and (not gate or (
            pen._gate_hung(client, cell) and pen_herd._gate_open(client, cell) is False))


def secure(client, state, origin, grade):
    """Return a job result when stopped or after one repair, otherwise allow panel checks."""
    gate = pen.gate_cell(origin)
    stand = (gate[0], gate[1], gate[2] - 1)
    try:
        here = pearl_shelter._here(client)
        if here is None or not pearl_shelter._safe(client, here):
            raise ValueError("unsafe before pen inspection")
        target = _inspect(client, origin, grade)
        if target:
            if dist(stand, target) > 3:
                raise ValueError(f"pen floor out of reach from entry at {target}")
            item = pen._gate_item(client, state) if target == gate else next(iter(pen._carried_fill(client)), None)
            if not item or _inspect(client, origin, grade) != target:
                raise ValueError(f"pen repair materials or target changed at {target}")
        with pearl_shelter.movement_guard(client):
            if (not navigation.goto(client, *stand, timeout=40, tolerance=.1, check_interval=.25)
                    or pearl_shelter._here(client) != stand or not pearl_shelter._safe(client, stand)):
                raise ValueError(f"could not verify pen landing at {stand}")
        if _inspect(client, origin, grade) != target:
            raise ValueError("pen changed during approach")
        if target:
            if not _place(client, stand, target, item, target == gate):
                raise ValueError(f"pen repair unverified at {target}")
            kind = "gate" if target == gate else "floor"
            return True, f"restored pen {kind} at {target}", 0, 1
        if not pearl_shelter._safe(client, stand) or not pen_herd.set_gate(client, gate, False):
            raise ValueError(f"could not secure pen gate at {gate}")
    except INTERRUPTS:
        raise
    except (KeyError, TypeError, ValueError, RuntimeError, OSError) as exc:
        return False, f"pen inspection deferred: {exc}", 0, 0
