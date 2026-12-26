"""Require positive placement evidence before giving cleanup authority over a station."""

from math import hypot, isfinite
from time import sleep

from ..observability import emit_diagnostic
from .crafting_grid import response_data
from .tasks import PlayerDeathDetected, SurvivalRecoveryRequired

TABLE = "minecraft:crafting_table"
AIR = {"minecraft:air", "minecraft:cave_air"}


def _snapshot(client):
    live = response_data(client.transport.dispatch("get_state", {}))
    pos = live.get("block_position", live.get("position"))
    if live.get("is_dead") or not isinstance(pos, dict):
        return None, None
    xyz = tuple(pos.get(axis) for axis in "xyz")
    if not all(type(n) in (float, int) and isfinite(n) for n in xyz):
        return None, None
    return live.get("dimension"), xyz


def home_center(client):
    """Return a nearby anchor, None when away, or False on an unreadable anchored position."""
    from .food_supply import _base_anchor

    anchor = _base_anchor(getattr(client, "_automation_state", None))
    if anchor:
        dimension, pos = _snapshot(client)
        if not dimension or not pos:
            return False
        if (dimension == "minecraft:overworld" and abs(pos[1] - anchor[1]) <= 8
                and hypot(pos[0] - anchor[0], pos[2] - anchor[2]) <= 32):
            return anchor
    return None


def near_home(client):
    # An unknown location must not bypass the home gate into mine placement.
    return home_center(client) is not None


def usable_floor(client, target):
    """A lid, bed, or other workstation is never a foundation for a new one."""
    from .automation_utils import _block_at, has_placement_support

    x, y, z = target
    floor = _block_at(client, x, y - 1, z)
    return (not floor.endswith(("chest", "barrel", "shulker_box", "hopper", "bed", "furnace",
                                "smoker", "crafting_table", "crafter", "farmland", "composter"))
            and has_placement_support(client, [target]))


def place_temporary(client, target):
    """Try exactly once. A table found after an uncertain response is usable but unowned."""
    from .automation_utils import _block_at
    from .inventory import count_item, select_item

    dimension, pos = _snapshot(client)
    if not pos or not dimension or not usable_floor(client, target):
        return False
    before = count_item(client, TABLE)
    if before < 1 or not select_item(client, TABLE, allow_swap=True):
        return False
    sleep(0.2)
    if _snapshot(client)[0] != dimension or _block_at(client, *target) not in AIR:
        return False
    xyz = dict(zip("xyz", target))
    try:
        result = response_data(client.transport.dispatch(
            "place_block", {**xyz, "block": TABLE, "support_face": "up"}))
    except (PlayerDeathDetected, SurvivalRecoveryRequired):
        raise
    except Exception:
        result = {}
    if _snapshot(client)[0] != dimension or _block_at(client, *target) != TABLE:
        return False
    custom = getattr(getattr(client, "_automation_state", None), "custom_data", None)
    if (isinstance(custom, dict) and result.get("placed") is True
            and result.get("accepted") is True and result.get("observed_block") == TABLE
            and result.get("item") == TABLE and result.get("expected_block") == TABLE
            and all(result.get(k) == v for k, v in xyz.items())
            and count_item(client, TABLE) == before - 1):
        row = dict(**xyz, dimension=dimension, block=TABLE)
        ledger = custom.setdefault("temporary_workstations", [])
        if isinstance(ledger, list) and row not in ledger:
            ledger.append(row)
            emit_diagnostic("temporary_workstation", position=target, dimension=dimension, block=TABLE)
    return True
