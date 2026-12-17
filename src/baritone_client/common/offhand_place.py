"""Place simple blocks from the offhand on a verified, visible top face."""

from __future__ import annotations

import time
from math import dist

from . import offhand
from .tasks import PlayerDeathDetected, SurvivalRecoveryRequired

_TORCH = "minecraft:torch"
_AIR = {"minecraft:air", "minecraft:cave_air"}
_BULK = {"minecraft:" + name for name in (
    "stone", "cobblestone", "cobbled_deepslate", "stone_bricks", "polished_deepslate",
    "polished_andesite", "polished_diorite", "polished_granite",
    "oak_planks", "birch_planks", "spruce_planks", "jungle_planks", "acacia_planks",
    "dark_oak_planks", "mangrove_planks", "cherry_planks", "pale_oak_planks",
)}
_SUPPORT = _BULK | {"minecraft:" + name for name in (
    "dirt", "grass_block", "coarse_dirt", "deepslate", "tuff", "andesite",
    "diorite", "granite", "sandstone",
)}


def _block(client, x, y, z):
    b = client.transport.dispatch("get_block", dict(x=x, y=y, z=z))
    if b.get("loaded") is not True or b.get("error") or b.get("success") is False:
        raise ValueError("unverified block")
    return b["id"]


def try_place(client, cell, item, *, guard=None):
    """Only None permits conventional placement. No mining, turning or walking."""
    if (item != _TORCH and item not in _BULK) or not offhand.enabled():
        return None
    x, y, z = cell
    try:
        state = client.transport.dispatch("get_state", {})
        pos = state["position"]
        eye = (pos["x"], pos["y"] + 1.62, pos["z"])
        if state.get("dimension") != "minecraft:overworld" or not (
            eye[1] > y and dist(eye, (x + 0.5, y, z + 0.5)) <= 4.25
        ):
            return None
        floor = _block(client, x, y - 1, z)
        if floor not in _SUPPORT or _block(client, x, y, z) not in _AIR:
            return None
    except (PlayerDeathDetected, SurvivalRecoveryRequired):
        raise
    except Exception:
        return None

    def use():
        if guard is not None and not guard():
            return False
        if _block(client, x, y - 1, z) != floor or _block(client, x, y, z) not in _AIR:
            return False
        try:
            client.transport.dispatch("interact_block", {
                "x": x, "y": y - 1, "z": z, "hand": "OFF_HAND",
                "face": "up", "hit_x": 0.5, "hit_y": 1.0, "hit_z": 0.5,
                "expected_dimension": "minecraft:overworld", "expected_block": floor,
                "expected_item": item,
            })
        except (PlayerDeathDetected, SurvivalRecoveryRequired):
            raise
        except Exception:
            # A lost acknowledgement can still have applied. Never repeat the click.
            pass
        for _ in range(5):
            time.sleep(0.1)
            actual = _block(client, x, y, z)
            if actual not in _AIR:
                return actual == item
        return False

    # The shared helper also requires exact one-item use and hand restoration.
    return offhand.try_offhand(client, item, "torch" if item == _TORCH else "build", use)
