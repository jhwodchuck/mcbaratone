"""Opt-in home XP from charcoal. A load is work in progress, never XP.

The kiln has its own footprint and is never part of a furnace bank.
Other generic smelters may find it. A changed batch is left untouched.
"""

import time

from ..common.chest_pairs import _data
from ..common.food_supply import _base_anchor
from ..common.resources import LOG_TO_PLANKS
from ..common.tasks import PlayerDeathDetected, SurvivalRecoveryRequired
from ..observability import emit_diagnostic
from . import blueprint, furnace_bank, xp_farm_kiln as kiln
from .charcoal_wood import _travel, gather_charcoal_logs
from .end_readiness import prepared_food_reserve
from .food_opportunity import BALANCED_PREPARED_FOOD_TARGET
from .gear_recycling import _inventory
from .house_upkeep import _house_origin
from .iron_stockpile import ROOM_WANTED
from .local_opportunity import LocalOpportunity, OpportunityKind
from .pack_upkeep import _at_home
from .station_jobs import require, safe

KEY = "xp_farm"
KILN = blueprint.register(blueprint.Blueprint(
    key="xp_kiln", name="charcoal XP kiln", width=1, depth=1, height=2, approach_dx=0,
    blocks=((0, 1, 0, furnace_bank.FURNACE),), max_earthwork=0, supply=furnace_bank.supply_furnaces,
))
FUEL_RESERVE = 8
LOG_RESERVE = 4
RETRY = 900


def _config(state):
    config = (getattr(state, "custom_data", None) or {}).get(KEY)
    if isinstance(config, dict) and config.get("enabled") is True:
        target = config.get("target_level", 33)
        if type(target) is int and 1 <= target <= 33:
            return config, target
    return None, None


def select(state, signals, cooldown_ready, now=None):
    config, target = _config(state)
    anchor = _base_anchor(state)
    if (not config or not cooldown_ready or not anchor or not _house_origin(state)
            or not blueprint.due(state, KEY, now=now) or not blueprint.due(state, KILN.key, now=now)
            or not getattr(signals, "safe_for_local_work", False)
            or signals.dimension != "minecraft:overworld" or not _at_home(signals.position, anchor)
            or signals.world_time % 24000 >= 11000 or type(signals.experience_level) is not int
            or not 0 <= signals.experience_level < target
            or (signals.free_pack_slots or 0) < ROOM_WANTED + 1
            or prepared_food_reserve(signals.count) < BALANCED_PREPARED_FOOD_TARGET):
        return None
    pending = bool(config.get("pending"))
    return LocalOpportunity(OpportunityKind.XP_FARM, 124 if pending else 103,
                            f"{'collect' if pending else 'prepare'} charcoal XP at level "
                            f"{signals.experience_level}/{target}", location=anchor)


def _xp(client):
    live = _data(client.transport.dispatch("get_state", {}))
    level, total = live.get("experience_level"), live.get("experience_total")
    require(type(level) is int and level >= 0 and type(total) is int and total >= 0
            and live.get("dimension") == "minecraft:overworld" and live.get("is_dead") is False,
            "XP unknown")
    return level, total


def _count(pack, item):
    return sum(row["count"] for row in pack if row["id"] == item)


def _reserves(pack):
    require(sum(not s["count"] for s in pack) > ROOM_WANTED, "mining space reserve")
    require(prepared_food_reserve(lambda item: _count(pack, item)) >= BALANCED_PREPARED_FOOD_TARGET,
            "food reserve")


def _pack(client):
    pack = _inventory(client)[9:45]
    _reserves(pack)
    return pack


def _fuel(pack):
    return sum(_count(pack, fuel) for fuel in furnace_bank.FUELS)


def _wood(pack):
    # Do not spend the last crafting wood. Planks count toward this reserve.
    planks = sum(_count(pack, item) for item in LOG_TO_PLANKS.values())
    logs = sum(_count(pack, item) for item in LOG_TO_PLANKS)
    biggest = max((row for row in pack if row["id"] in LOG_TO_PLANKS),
                  key=lambda row: row["count"], default=None)
    if biggest:
        n = min(8, biggest["count"], logs + planks // 4 - LOG_RESERVE)
        if n >= 3:
            return biggest["id"], n
    return None


def _choose(pack):
    _reserves(pack)
    require(_fuel(pack) > FUEL_RESERVE, "fuel reserve")
    wood = _wood(pack)
    require(wood, "crafting wood reserve")
    return *wood, next(item for item in reversed(furnace_bank.FUELS) if _count(pack, item))


def _top_up(client, state, anchor, pack, item, wanted):
    from ..common.container_transfer import withdraw_bounded_items
    from ..common.storage_access import unavailable
    from ..common.storage_organizer import _fleet_managed
    from .spent_gear import _home_rows, reserved_home_cells
    from .station_supplies import _Stock

    missing = wanted - _count(pack, item)
    if missing <= 0 or not getattr(state, "checkpoint_dir", None):
        return pack
    catalog = _Stock(state)
    allowed = {pos for pos, row, _ in _home_rows(catalog, anchor)
               if row.get("container_type") == "minecraft:chest" and _fleet_managed(row)
               and row.get("capacity_slots") in (27, 54)}
    allowed -= reserved_home_cells(catalog, [item]) | unavailable(state)
    for row in catalog.find_item(item):
        pos = tuple(row[k] for k in "xyz")
        if pos in allowed and row["dimension"] == "minecraft:overworld" and row["count"] >= missing:
            safe(client, anchor)
            require(withdraw_bounded_items(client, pos, [item], target_total=wanted, open_attempts=1,
                                           allow_recovery_access=False) == missing, "withdrawal unverified")
            pack = _pack(client)
            require(_count(pack, item) == wanted, "withdrawal delta")
            break
    return pack


def _prepare(client, state, anchor, pack):
    for item in reversed(furnace_bank.FUELS):
        if _fuel(pack) > FUEL_RESERVE:
            break
        pack = _top_up(client, state, anchor, pack, item, _count(pack, item) + FUEL_RESERVE + 1 - _fuel(pack))
    require(_fuel(pack) > FUEL_RESERVE, "fuel reserve")
    for _ in range(2):
        if _wood(pack):
            break
        safe(client, anchor)
        if not gather_charcoal_logs(client, state, 6, anchor):
            break
        pack = _pack(client)
    _choose(pack)


def _position(state, anchor):
    origin = blueprint.origin_of(state, KILN.key)
    require(origin and _at_home(origin, anchor), "no home kiln")
    position = blueprint.cells_of(KILN, origin)[0]
    bank = blueprint.origin_of(state, furnace_bank.KEY)
    require(not bank or position not in furnace_bank.furnaces(bank), "overlaps furnace bank")
    return position


def _visit(client, state, config, target, anchor):
    safe(client, anchor)
    level, xp = _xp(client)
    require(level < target, "target reached")
    pack = _pack(client)
    record = blueprint.record_of(state, KILN.key)
    pending = config.get("pending")
    if not pending:
        _prepare(client, state, anchor, pack)
    if record.get("finished") is not True:
        require(not pending, "missing kiln record")
        pack = _pack(client)
        if not _count(pack, furnace_bank.FURNACE):
            pack = _top_up(client, state, anchor, pack, furnace_bank.COBBLESTONE, 72)
            require(_count(pack, furnace_bank.COBBLESTONE) >= 72, "building material reserve")
        safe(client, anchor)
        _, detail, _, _ = blueprint.run(client, state, KILN)
        require(record.get("finished") is True, detail)
    position = _position(state, anchor)
    if pending:
        require(isinstance(pending, dict) and pending.get("position") == list(position)
                and pending.get("log") in LOG_TO_PLANKS and type(pending.get("count")) is int
                and 3 <= pending["count"] <= 8, "invalid saved batch")
    safe(client, anchor)
    x, y, z = position
    require(_travel(client, x, y, z - 1), "kiln approach blocked")
    safe(client, anchor)
    block = _data(client.transport.dispatch("get_block", dict(zip("xyz", position))))
    require(block.get("id") == furnace_bank.FURNACE and block.get("loaded") is True,
            "kiln changed or unloaded")
    if not pending:
        # A short batch may finish before its coal burns out. Another coal
        # would remain in slot 1 and invalidate the next collection.
        lit = (block.get("state") or {}).get("lit")
        if lit == "true":
            return "waiting for kiln to cool", xp, xp, 90
        require(lit == "false", "kiln burn state unknown")
    _pack(client)
    level, xp = _xp(client)
    require(level < target, "target reached")
    if not pending:
        batch = kiln.load(client, position, _choose, lambda: safe(client, anchor))
        config["pending"] = batch
        return f"loaded {batch['count']} logs", xp, xp, 90
    collected = kiln.collect(client, position, pending, lambda: safe(client, anchor))
    if collected is None:
        config.pop("pending")
        return "kiln empty, previous batch not observed", xp, xp, RETRY
    if not collected:
        return "still smelting", xp, xp, 120
    config.pop("pending")
    for _ in range(10):
        time.sleep(0.2)
        _, after = _xp(client)
        if after > xp:
            return f"collected {pending['count']} charcoal", xp, after, 90
    return "collected charcoal without observed XP gain", xp, after, RETRY


def run(client, state):
    config, target = _config(state)
    anchor = _base_anchor(state)
    if not config or not anchor or not _house_origin(state):
        return False, "XP farm disabled or missing home", 0, 0
    now = time.time()
    if not blueprint.due(state, KEY, now=now) or not blueprint.due(state, KILN.key, now=now):
        return False, "XP farm not due", 0, 0
    try:
        detail, before, after, delay = _visit(client, state, config, target, anchor)
    except (PlayerDeathDetected, SurvivalRecoveryRequired):
        raise
    except Exception as exc:
        detail, before, after, delay = str(exc), 0, 0, RETRY
    config.update(next_check=time.time() + delay, last_result=detail, last_gain=max(0, after - before))
    emit_diagnostic("xp_farm", reason=detail, xp_before=before, xp_after=after, gain=config["last_gain"],
                    pending=config.get("pending"), next_check=config["next_check"])
    return after > before, f"XP kiln: {detail} (XP {before} -> {after})", before, after
