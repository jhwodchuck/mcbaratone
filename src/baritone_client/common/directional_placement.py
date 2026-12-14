"""Single-attempt directional placement from a caller-selected safe stand."""

from collections.abc import Mapping
import math
import time

from ..inventory_evidence import observed_free_slots
from .combat_action import exclusive_combat_action
from .inventory import select_item
from .tasks import PlayerDeathDetected, SurvivalRecoveryRequired
from .utility_interactions import _call, _pos

_HORIZONTAL = {"north": "south", "south": "north", "east": "west", "west": "east"}
_NORMAL = {"north": (0, 0, -1), "south": (0, 0, 1), "east": (1, 0, 0),
           "west": (-1, 0, 0), "up": (0, 1, 0)}
_BLOCKS = {"minecraft:piston", "minecraft:sticky_piston", "minecraft:observer",
           "minecraft:crafter", "minecraft:hopper", "minecraft:stone_button"}
_AIR = {"minecraft:air", "minecraft:cave_air"}


def directional_available(client):
    """Older placement routes can silently ignore a facing parameter."""
    try:
        return _call(client, "get_version").get("capabilities", {}).get("directional_placement_v1") is True
    except (PlayerDeathDetected, SurvivalRecoveryRequired):
        raise
    except Exception:
        return False


def _spec(position, item, facing, properties):
    if not isinstance(position, (tuple, list)) or item not in _BLOCKS:
        raise ValueError("Invalid placement request")
    pos = _pos(position)
    if facing not in _HORIZONTAL and not (facing == "down" and item == "minecraft:hopper"):
        raise ValueError("Unsupported direction")
    face = "up"
    expected = {"facing": facing}
    if item == "minecraft:crafter":
        expected = {"orientation": facing + "_up"}
    elif item == "minecraft:hopper" and facing != "down":
        face = _HORIZONTAL[facing]
    elif item == "minecraft:stone_button":
        expected["face"] = "wall"
        face = facing
    if properties is not None:
        if not isinstance(properties, Mapping):
            raise ValueError("Invalid block properties")
        for key, value in properties.items():
            if (not isinstance(key, str) or not isinstance(value, str)
                    or expected.get(key, value) != value
                    or (key in {"orientation", "face", "facing"} and key not in expected)):
                raise ValueError("Invalid or conflicting block property")
            expected[key] = value
    return pos, face, expected


def _read(client, pos):
    result = _call(client, "get_block", **pos)
    if (result.get("loaded") is not True or not isinstance(result.get("state"), dict)
            or not isinstance(result.get("id"), str) or not result["id"].startswith("minecraft:")
            or result["id"] == "minecraft:void_air"):
        raise ValueError("Incomplete placement evidence")
    return result


def _matches(block, item, expected):
    return block["id"] == item and all(block["state"].get(k) == v for k, v in expected.items())


def matches_directional(client, position, item_id, facing, *, properties=None):
    """Read exact orientation for a resumable build, without selecting anything."""
    try:
        pos, _, expected = _spec(position, item_id, facing, properties)
        return _matches(_read(client, pos), item_id, expected)
    except (PlayerDeathDetected, SurvivalRecoveryRequired):
        raise
    except Exception:
        return False


def _ready(client):
    live = _call(client, "get_state")
    if live.get("is_dead") is True or (type(live.get("health")) in (int, float) and live["health"] <= 0):
        raise PlayerDeathDetected("Death during directional placement")
    health = live.get("health")
    return (live.get("dimension") == "minecraft:overworld" and live.get("game_mode") == "survival"
            and live.get("is_dead") is False and type(health) in (int, float)
            and math.isfinite(health) and health >= 12 and live.get("is_on_ground") is True
            and live.get("is_pathing") is False and live.get("path_calculating") is False
            and live.get("on_fire") is False and live.get("eyes_in_water") is False)


def _held_count(client, item):
    inv = _call(client, "get_inventory")
    if observed_free_slots(inv) is None:
        raise ValueError("Incomplete inventory evidence")
    selected = inv.get("selected_slot")
    if type(selected) is not int or not 0 <= selected <= 8:
        raise ValueError("Missing selected slot")
    held = next(s for s in inv["inventory"] if s["slot"] == selected)
    return held["count"] if held["id"] == item else 0


def place_directional(client, position, item_id, facing, *, properties=None, require_air=False):
    """Place once, verify the receipt and observe the exact new state.

    The caller owns approach and machine-specific safety. This operation never
    walks, breaks blocks, retries a click or falls back to generic placement.
    """
    try:
        pos, face, expected = _spec(position, item_id, facing, properties)
        if not directional_available(client):
            return False
        with exclusive_combat_action(client, blocking=False) as acquired:
            if not acquired or not _ready(client):
                return False
            target = _read(client, pos)
            if target["id"] not in _AIR:
                return not require_air and _matches(target, item_id, expected)
            support = {k: pos[k] - n for k, n in zip("xyz", _NORMAL[face])}
            below = _read(client, support)
            if below["id"] in _AIR | {"minecraft:water", "minecraft:lava"}:
                return False
            screen = _call(client, "get_screen")
            if (type(screen.get("sync_id")) is not int or screen["sync_id"] != 0
                    or screen.get("cursor_empty") is not True):
                return False
            if _held_count(client, item_id) < 1 and (
                    not select_item(client, item_id, allow_swap=True) or _held_count(client, item_id) < 1):
                return False
            current = _read(client, support)
            if (current["id"] != below["id"] or current["state"] != below["state"]
                    or _read(client, pos)["id"] not in _AIR or not _ready(client)):
                return False
            receipt = _call(client, "place_block", **pos, block=item_id, expected_item=item_id,
                            expected_placed_block=item_id, support_face=face, facing=facing)
            if (receipt.get("placed") is not True or receipt.get("postcondition_verified") is not True
                    or receipt.get("expected_block") != item_id or receipt.get("observed_block") != item_id
                    or receipt.get("facing") != facing
                    or any(type(receipt.get(k)) is not int or receipt[k] != v for k, v in pos.items())):
                return False
            # An observer can briefly pulse after placement. Only poll reads.
            for attempt in range(6):
                if attempt:
                    time.sleep(0.1)
                observed = _read(client, pos)
                if observed["id"] != item_id:
                    return False
                if _matches(observed, item_id, expected):
                    return True
            return False
    except (PlayerDeathDetected, SurvivalRecoveryRequired):
        raise
    except Exception:
        return False
