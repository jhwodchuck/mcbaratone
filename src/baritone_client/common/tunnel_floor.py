"""Restore shallow holes on a miner's saved way home without digging or moving."""

import time

from ..observability import emit_diagnostic
from . import home_surface, inventory, pearl_shelter
from .combat_action import exclusive_combat_action
from .path_lighting import INTERRUPTS, _read
from .tunnel_travel_defense import TARGET_UNSUPPORTED, _supported_open_cell, _valid_step

COBBLE = "minecraft:cobblestone"
AIR = {"minecraft:air", "minecraft:cave_air"}


def repair(miner, step, deadline):
    """Allow a single verified placement, only over a solid stone foundation."""
    from .tunnel_miner import MineAbort

    client, here, target = miner.client, step.origin, step.target
    if (step.abort_reason != TARGET_UNSUPPORTED or not _valid_step(here, target)
            or target not in miner.trail or here not in miner.trail):
        return False
    x, y, z = target
    gap = x, y - 1, z

    def block(cell):
        return pearl_shelter._block(client, cell)

    def safe():
        live = miner.state()
        return (live["cell"] == here and live["dimension"] == "minecraft:overworld"
                and home_surface._read_break_setting(client) == "false"
                and _supported_open_cell(here, block)
                and block((x, y - 2, z)) in {"minecraft:stone", "minecraft:deepslate", COBBLE}
                and all(block((x, y + dy, z)) in AIR for dy in (-1, 0, 1))
                and pearl_shelter._safe(client, here)
                and deadline is not None and time.monotonic() < deadline)

    def report(reason):
        emit_diagnostic("tunnel_floor_repair", position=here, target=gap, reason=reason)

    try:
        with exclusive_combat_action(client, blocking=False, wait_seconds=.75) as owned:
            if not owned:
                raise MineAbort("tunnel floor controls busy")
            if not safe() or miner._count(COBBLE) <= 32:
                report("unsafe_or_short")
                return False
            if not inventory.select_item(client, COBBLE, allow_swap=True) or not safe():
                report("selection_or_safety_changed")
                return False
            _read(client, "place_block", x=x, y=y - 1, z=z, block=COBBLE,
                  expected_item=COBBLE, support_face="up")
            if block(gap) != COBBLE or miner.cell() != here:
                report("unverified")
                return False
            report("verified")
            return step.preflight()
    except INTERRUPTS:
        raise
    except MineAbort:
        raise
    except Exception as exc:
        report(type(exc).__name__)
        return False
