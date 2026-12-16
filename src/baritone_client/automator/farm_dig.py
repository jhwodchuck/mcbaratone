"""Single-cell farm earthwork from a verified stand beside exposed rock."""

import time

from ..common.combat_action import exclusive_combat_action
from ..common.navigation import goto
from ..common.tasks import PlayerDeathDetected, SurvivalRecoveryRequired
from ..common.tunnel_miner import MineAbort, TunnelMiner
from ..common.tunnel_planner import DIRS, FLUIDS, HAZARDS, STONE

ROCK = frozenset("minecraft:" + name for name in (
    "stone", "deepslate", "andesite", "diorite", "granite", "tuff", "calcite",
))
AIR = {"minecraft:air", "minecraft:cave_air"}


def _read(client, route, **params):
    result = client.transport.dispatch(route, params)
    data = result.get("data", result) if isinstance(result, dict) else None
    for layer in (result, data):
        if (not isinstance(layer, dict) or layer.get("success") is False
                or layer.get("error") or layer.get("status") == "error"):
            raise MineAbort(f"unverified {route}")
    return data


def _block(client, x, y, z):
    row = _read(client, "get_block", x=x, y=y, z=z)
    block = row.get("id")
    if not block or block == "minecraft:void_air" or str(row.get("state", {}).get("waterlogged")).lower() == "true":
        raise MineAbort("unverified or wet cell")
    return block


def _here(client):
    live = _read(client, "get_state")
    pos = live.get("block_position")
    if (live.get("dimension") not in ("minecraft:overworld", "overworld")
            or live.get("is_dead") is not False or live.get("game_mode") != "survival"
            or live.get("is_on_ground") is not True or live.get("is_pathing") is not False
            or live.get("path_calculating") is not False or live.get("on_fire") is not False
            or live.get("eyes_in_water") is not False or not isinstance(pos, dict)
            or any(type(pos.get(axis)) is not int for axis in "xyz")
            or type(live.get("health")) not in (int, float) or not 12 <= live["health"] <= 20
            or type(live.get("food_level")) is not int or not 12 <= live["food_level"] <= 20):
        raise MineAbort("unsafe or moving stand")
    return tuple(pos[a] for a in "xyz")


def _dry(client, stand):
    x, y, z = stand
    return (_block(client, x, y - 1, z) in STONE
            and _block(client, x, y, z) in AIR and _block(client, x, y + 1, z) in AIR)


def _stand(client, cell, keep_off):
    x, y, z = cell
    start = _here(client)
    spots = [(x + dx, y + 1, z + dz) for dx, dz in DIRS if (x + dx, y, z + dz) not in keep_off]
    for spot in sorted(spots, key=lambda s: sum((a-b)**2 for a, b in zip(start, s))):
        if not _dry(client, spot):
            continue
        if start != spot and not goto(client, *spot, timeout=12, radius=0, tolerance=0.1):
            raise MineAbort("could not reach exposed face")
        if _here(client) != spot:
            raise MineAbort("stand not reached")
        return spot
    raise MineAbort("no dry adjacent stand")


def _exposed(client, cell, expected):
    x, y, z = cell
    return (_block(client, x, y+1, z) in AIR and _block(client, x, y+2, z) in AIR
            and _block(client, x, y-1, z) in STONE
            and all(_block(client, x+dx, y, z+dz) not in FLUIDS | HAZARDS for dx, dz in DIRS)
            and _block(client, *cell) == expected)


def _dig(client, cell, expected, keep_off):
    if expected not in ROCK or not _exposed(client, cell, expected):
        raise MineAbort("rock changed, obstructed or unsafe")
    stand = _stand(client, cell, keep_off)
    with exclusive_combat_action(client, blocking=False) as acquired:
        if not acquired:
            raise MineAbort("controls busy")
        # Use the miner's verified hotbar slot and remaining durability checks.
        TunnelMiner(client, surface_y=stand[1], deadline=time.monotonic()+10).equip()
        if not _dry(client, stand) or not _exposed(client, cell, expected) or _here(client) != stand:
            raise MineAbort("stand or target changed")
        xyz = dict(zip("xyz", cell))
        interrupted = False
        try:
            ack = _read(client, "dig_block", **xyz, face="UP", max_ticks=60)
            if ack.get("started") is not True or any(ack.get(k) != v for k, v in xyz.items()):
                raise MineAbort("uncertain dig dispatch")
            for _ in range(15):
                time.sleep(0.2)
                if _here(client) != stand:
                    raise MineAbort("moved during dig")
                block = _block(client, *cell)
                if block in AIR:
                    break
                if block != expected:
                    raise MineAbort("target changed during dig")
            else:
                raise MineAbort("rock remained after dig")
        except (PlayerDeathDetected, SurvivalRecoveryRequired):
            interrupted = True
            raise
        finally:
            try:
                if _read(client, "cancel").get("cancelled") is not True:
                    raise MineAbort("dig stop unconfirmed")
            except Exception:
                if not interrupted:
                    raise
        if _block(client, *cell) not in AIR:
            raise MineAbort("air not confirmed")


def dig_rock(client, cell, expected, keep_off):
    """Return a stop reason on uncertainty. Never retry or queue a builder fallback."""
    try:
        _dig(client, cell, expected, keep_off)
    except (PlayerDeathDetected, SurvivalRecoveryRequired):
        raise
    except MineAbort as exc:
        return exc.reason
    except Exception as exc:
        return f"farm dig unavailable ({type(exc).__name__})"
    return ""
