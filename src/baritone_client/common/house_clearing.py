"""Clear wrong blocks, scaffolding and standing water out of the starter house.

Live A1 (2026-12-05): 21 of the 25 interior cells at head height held
cobblestone or dirt. Every chest had a solid block on its lid, and Minecraft
never opens a chest under one. The furnace sat in a sealed pocket, and no
crafting table had a free stand beside it, so the bot could not bank, cook,
smelt or bake at home. A water source inside had also flooded the doorway, a
floor cell and two wall cells, and repair kept asking ``break_block`` to remove
water, which it cannot.

Block reads, placement and inventory go through ``base`` at call time, so the
house code and its tests share one implementation of each.
"""

from __future__ import annotations

import contextlib
import time
from typing import Optional

#: Water needs no clearing before a placement: Minecraft replaces it with the
#: placed block or door, and the placement harness already skips the break for
#: liquids. Treating it as a wrong block blocked floor, wall and doorway
#: repairs for days with "exact wrong target ... remained minecraft:water".
HOUSE_REPLACEABLE_WATER = frozenset({"minecraft:water", "minecraft:flowing_water"})
HOUSE_AIR = frozenset({"", "minecraft:air", "minecraft:cave_air", "minecraft:void_air"})
#: Stone that counts as a sound wall or roof block (see automator.stone_house):
#: the re-clad places it and house repair must never swap planks back in.
STONE_SHELL_BLOCKS = frozenset({
    "minecraft:cobblestone", "minecraft:cobbled_deepslate", "minecraft:mossy_cobblestone",
    "minecraft:stone", "minecraft:smooth_stone", "minecraft:stone_bricks",
    "minecraft:deepslate", "minecraft:deepslate_bricks", "minecraft:tuff",
    "minecraft:andesite", "minecraft:diorite", "minecraft:granite",
    "minecraft:polished_andesite", "minecraft:polished_diorite", "minecraft:polished_granite",
    "minecraft:polished_deepslate",
})

#: Throwaway and natural blocks that never belong inside the starter house.
#: Furnishings are deliberately absent: clearing may remove scaffolding, never
#: storage, workstations, beds or lights.
INTERIOR_CLUTTER = frozenset({
    "minecraft:cobblestone", "minecraft:cobbled_deepslate", "minecraft:dirt",
    "minecraft:coarse_dirt", "minecraft:grass_block", "minecraft:gravel",
    "minecraft:sand", "minecraft:netherrack", "minecraft:stone",
    "minecraft:deepslate", "minecraft:andesite", "minecraft:diorite",
    "minecraft:granite", "minecraft:tuff",
})
#: Blocks used to displace a water source before it is broken out again.
WATER_FILLERS = (
    "minecraft:cobblestone", "minecraft:cobbled_deepslate", "minecraft:dirt",
    "minecraft:netherrack",
)
#: Cells cleared per pass, keeping one pass inside the command budget.
INTERIOR_BATCH = 16


def _block_id(client, x: int, y: int, z: int) -> str:
    from . import base

    return base._house_block_id(client, x, y, z)


def break_house_block(client, x: int, y: int, z: int, current: Optional[str] = None) -> bool:
    """Break one exact block with digging enabled only for that block.

    Leaves ``allowBreak false``: callers run inside a guard that holds
    breaking off and restores it when the whole batch is done.
    """
    if current is None:
        current = _block_id(client, x, y, z)
    if current in HOUSE_AIR:
        return True
    # Breaking is mining: make the same tool guarantee gather_stone and
    # stone_descent make. A bare hand cannot clear deepslate inside the 12s
    # deadline, so live A1 looped ~70s forever on one cobbled_deepslate tile.
    from .resources import _ensure_mining_pickaxe
    _ensure_mining_pickaxe(client)
    client.transport.dispatch("chat", {"message": "#set allowBreak true"})
    try:
        client.transport.dispatch(
            "break_block", {"x": int(x), "y": int(y), "z": int(z)}
        )
        deadline = time.monotonic() + 12.0
        while time.monotonic() < deadline:
            if _block_id(client, x, y, z) in HOUSE_AIR:
                return True
            time.sleep(0.2)
        print(
            "Good house repair blocked: exact wrong target "
            f"{(x, y, z)} remained {current}"
        )
        return False
    finally:
        client.transport.dispatch("cancel", {})
        client.transport.dispatch("chat", {"message": "#set allowBreak false"})


def interior_cells(x: int, y: int, z: int, size: int = 7, height: int = 4):
    """Interior cells of the starter house, nearest the north doorway first.

    Clearing in this order grows the open space inward from the door, so
    each next block is beside space already cleared and the route to it
    never has to cut through the shell.
    """
    door = (x + size // 2, y + 1, z + 1)
    cells = [
        (x + dx, y + dy, z + dz)
        for dx in range(1, size - 1)
        for dy in range(1, height)
        for dz in range(1, size - 1)
    ]
    return sorted(cells, key=lambda cell: (
        sum(abs(cell[axis] - door[axis]) for axis in range(3)), cell[1], cell[0], cell[2],
    ))


def house_interior_clutter(client, x: int, y: int, z: int):
    """Return ``((x, y, z), block)`` for interior clutter and water, door first."""
    found = []
    for cell in interior_cells(x, y, z):
        block = _block_id(client, *cell)
        if block in INTERIOR_CLUTTER or block in HOUSE_REPLACEABLE_WATER:
            found.append((cell, block))
    return found


def _water_source(client, x: int, y: int, z: int) -> bool:
    """Whether water here is a source; a bridge without state counts as one."""
    try:
        data = client.transport.dispatch(
            "get_block", {"x": int(x), "y": int(y), "z": int(z)}
        )
    except Exception:
        return False
    state = data.get("state") if isinstance(data, dict) else None
    return not isinstance(state, dict) or str(state.get("level", "0")) == "0"


@contextlib.contextmanager
def _breaking_guard(client):
    """Hold breaking off between cells and hand it back on when done.

    Matches the house's other guards: ``break_house_block`` leaves
    ``allowBreak false``, and without this restore every task after a
    clearing pass would have run with mining disabled.
    """
    client.transport.dispatch("chat", {"message": "#set allowBreak false"})
    try:
        yield
    finally:
        client.transport.dispatch("cancel", {})
        client.transport.dispatch("chat", {"message": "#set allowBreak true"})


def clear_house_interior(client, x: int, y: int, z: int,
                         budget: int = INTERIOR_BATCH) -> bool:
    """Dig throwaway clutter and standing water out of the house interior.

    True only when a fresh survey finds the interior clear. One call works on
    at most ``budget`` cells, doorway first. A water source is displaced with
    a throwaway block that is then broken. Flowing water drains on its own
    once no source feeds it, so it is left for the next survey.
    """
    from . import base

    clutter = house_interior_clutter(client, x, y, z)
    if not clutter:
        return True
    print(f"Good house interior: {len(clutter)} cluttered cell(s); clearing up to {budget}")
    worked = 0
    with _breaking_guard(client):
        for (cx, cy, cz), block in clutter:
            if worked >= budget:
                break
            if block in HOUSE_REPLACEABLE_WATER:
                if not _water_source(client, cx, cy, cz):
                    continue
                filler = base.first_available_item(client, WATER_FILLERS)
                if filler is None:
                    print("Good house interior: no throwaway block to displace standing water")
                    continue
                worked += 1
                if not base.robust_place(client, cx, cy, cz, filler):
                    continue
                break_house_block(client, cx, cy, cz)  # now holds the filler
            else:
                worked += 1
                break_house_block(client, cx, cy, cz, block)
    remaining = house_interior_clutter(client, x, y, z)
    print(f"Good house interior: {len(remaining)} cluttered cell(s) remain")
    return not remaining


__all__ = [
    "HOUSE_AIR",
    "HOUSE_REPLACEABLE_WATER",
    "STONE_SHELL_BLOCKS",
    "break_house_block",
    "clear_house_interior",
    "house_interior_clutter",
    "interior_cells",
]
