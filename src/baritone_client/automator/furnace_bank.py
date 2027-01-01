"""A row of furnaces at home that smelt while the bot does other work.

Smelting used to mean standing at the house furnace for ten seconds an item:
five minutes after every iron trip. The bank is the first ``Blueprint``: a
cobblestone floor with ``FURNACES`` furnaces along its back row, all within
reach of one stand on the front row::

    z+2   . F F F F .        F furnace, on the floor
    z+1   . . . . . .        S where the bot stands to tend all four
    z+0   . . S . . .
          ^ approach from the north, two columns out

Tending is one short visit per furnace:
take out what is done, load a carried stack of raw iron, raw gold or raw
food, top the coal up to what that stack needs, and leave. The next visit
is booked for when the first furnace finishes; carrying a batch to smelt
brings it forward.
"""

from __future__ import annotations

import math
import time
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

from . import blueprint
from .blueprint import Blueprint

KEY = "furnace_bank"
FURNACE = "minecraft:furnace"
COBBLESTONE = "minecraft:cobblestone"
FURNACES = 4
COBBLE_PER_FURNACE = 8
#: (raw, product) in loading order: iron for armour and tools first.
SMELTS: Tuple[Tuple[str, str], ...] = (
    ("minecraft:raw_iron", "minecraft:iron_ingot"),
    ("minecraft:raw_gold", "minecraft:gold_ingot"),
    ("minecraft:beef", "minecraft:cooked_beef"),
    ("minecraft:porkchop", "minecraft:cooked_porkchop"),
    ("minecraft:mutton", "minecraft:cooked_mutton"),
    ("minecraft:chicken", "minecraft:cooked_chicken"),
    ("minecraft:potato", "minecraft:baked_potato"),
    ("minecraft:raw_copper", "minecraft:copper_ingot"),
)
FOODS = tuple((raw, product) for raw, product in SMELTS if product.startswith(("minecraft:cooked_", "minecraft:baked_")))
PLANK_RESERVE = 32
FUELS = ("minecraft:coal", "minecraft:charcoal")
#: Carrying this many raw items is worth a visit before the booked one.
MIN_LOAD = 1
#: Raw stock and fuel fetched from home storage on one visit.
FETCH_RAW = 64
FETCH_FUEL = 16
SCORE = 120
IDLE_TEND_SECONDS = 1800.0
#: A visit that could load nothing waits this long before carried stock counts again.
STALLED_SECONDS = 1800.0
MIN_TEND_GAP = 60.0


def _count(client: Any, item: str) -> int:
    from ..common.inventory import count_item

    try:
        return max(0, int(count_item(client, item) or 0))
    except (TypeError, ValueError):
        return 0


def _withdraw(client: Any, state: Any, item: str, wanted: int) -> None:
    from ..common.food_supply import _base_anchor
    from ..common.home_respawn import withdraw_from_home_containers
    from ..common.tasks import PlayerDeathDetected, SurvivalRecoveryRequired
    from .spent_gear import HOME_RADIUS, HOME_VERTICAL

    anchor = _base_anchor(state)
    if anchor is None or wanted <= 0:
        return
    try:
        withdraw_from_home_containers(client, state, item, wanted, origin=anchor, radius=HOME_RADIUS,
                                      max_vertical=HOME_VERTICAL, recovery=True)
    except (PlayerDeathDetected, SurvivalRecoveryRequired):
        raise
    except Exception as exc:
        print(f"FURNACE BANK: could not fetch {item.split(':')[-1]} ({exc})")


def _stored(state: Any, item: str) -> int:
    """How many the storage catalog last saw, or 0 without one."""
    from ..common.storage_catalog import catalog_for

    if not getattr(state, "checkpoint_dir", None):
        return 0
    try:
        return max(0, int(catalog_for(None, state).item_count(item)))
    except Exception:
        return 0


def supply_furnaces(client: Any, state: Any, block: str, wanted: int) -> int:
    """Carry ``wanted`` furnaces, crafting them from home cobblestone at the house table."""
    from ..common.food_supply import _base_anchor
    from ..common.navigation import goto
    from ..common.resources import _craft_with_table

    carried = _count(client, block)
    if block != FURNACE or carried >= wanted:
        return carried
    short = wanted - carried
    cobble = _count(client, COBBLESTONE)
    if cobble < short * COBBLE_PER_FURNACE:
        _withdraw(client, state, COBBLESTONE, short * COBBLE_PER_FURNACE)
        if getattr(client, "_storage_survival_abort", False):
            return carried
    anchor = _base_anchor(state)
    if anchor is not None:
        goto(client, *anchor, timeout=60, tolerance=2.0)  # the house crafting table is beside it
    try:
        _craft_with_table(client, FURNACE, wanted)
    except Exception as exc:
        print(f"FURNACE BANK: could not craft furnaces ({exc})")
    return _count(client, FURNACE)


BANK = blueprint.register(Blueprint(
    key=KEY, name="furnace bank", width=6, depth=3, height=2, approach_dx=2,
    blocks=tuple((dx, 1, 2, FURNACE) for dx in range(1, 1 + FURNACES)),
    supply=supply_furnaces,
))


def furnaces(origin: Tuple[int, int, int]) -> List[Tuple[int, int, int]]:
    return blueprint.cells_of(BANK, origin, FURNACE)


def stand(origin: Tuple[int, int, int]) -> Tuple[int, int, int]:
    return origin[0] + 2, origin[1] + 1, origin[2]


def _record(state: Any) -> dict:
    return blueprint.record_of(state, KEY)


def built(state: Any) -> bool:
    custom = getattr(state, "custom_data", None)
    record = custom.get(KEY) if isinstance(custom, dict) else None
    return isinstance(record, Mapping) and bool(record.get("finished")) and blueprint.origin_of(state, KEY) is not None


def _fuel(client: Any, state: Any) -> Optional[str]:
    for item in FUELS:
        if _count(client, item):
            return item
    for item in FUELS:
        if getattr(client, "_storage_survival_abort", False):
            break
        if _stored(state, item):
            _withdraw(client, state, item, FETCH_FUEL)
            if _count(client, item):
                return item
    return None


def _take_spare_stack(client, state, item, wanted):
    """Verify a local general-storage chest, including the full shift-click cost."""
    from ..common import container_reads, storage_catalog
    from ..common.chest_pairs import complete_screen
    from ..common.food_supply import _base_anchor
    from ..common.storage_diagnostics import _counts, report_transfer
    from ..common.storage_machines import reserved_output
    from ..common.storage_safety import storage_retry_ready
    from ..common.warehouse_planner import _player_sites
    from .spent_gear import HOME_RADIUS, HOME_VERTICAL

    anchor = _base_anchor(state)
    if not anchor or getattr(client, "_storage_survival_abort", False):
        return False
    catalog = storage_catalog.catalog_for(client, state)
    protected = _player_sites(catalog.list_containers())
    dim = "minecraft:overworld"
    candidates = []
    for row in catalog.find_item(item):
        pos = tuple(row[k] for k in "xyz")
        if (row["dimension"] == dim and (dim, pos) not in protected
                and row["count"] >= wanted + PLANK_RESERVE
                and abs(pos[1] - anchor[1]) <= HOME_VERTICAL
                and math.hypot(pos[0] - anchor[0], pos[2] - anchor[2]) <= HOME_RADIUS
                and not reserved_output(client, state, pos) and storage_retry_ready(client, pos)):
            candidates.append((row["count"], pos))
    if not candidates:
        return False
    pos = max(candidates)[1]
    before = _count(client, item)
    screen = container_reads.open_verified_container(client, pos, attempts=1, allow_recovery_access=False)
    if screen is None:
        return False
    try:
        if getattr(client, "_storage_survival_abort", False):
            return False
        live = client.transport.dispatch("get_state", {})
        if live.get("dimension") != dim or live.get("is_dead") is not False:
            return False
        data = complete_screen(screen)
        identity, stored, carried, _ = _counts(screen)
        sync, capacity = identity
        if before != carried[item] or sync <= 0:
            return False
        choices = [(s["count"], s["slot"]) for s in data["slots"]
                   if s["slot"] < capacity and s["id"] == item
                   and wanted <= s["count"] <= min(64, stored[item] - PLANK_RESERVE)]
        if not choices:
            return False
        expected, source = min(choices)
        client.transport.dispatch("inventory_click", dict(slot=source, type="QUICK_MOVE", button=0, sync_id=sync))
        after = client.transport.dispatch("get_screen", {})
        report_transfer("withdraw", pos, screen, after, 1)
        final, remaining, held, _ = _counts(after)
        if (identity != final or stored[item] - remaining[item] != expected
                or held[item] - carried[item] != expected or remaining[item] < PLANK_RESERVE):
            return False
        storage_catalog.observe_open_container(client, pos, after, state=state)
    finally:
        client.transport.dispatch("close_screen", {})
    return not getattr(client, "_storage_survival_abort", False) and _count(client, item) == before + expected


def _food_fuel(client, state, record):
    """Use spare burnable planks only for food when both ordinary fuels ran out."""
    from ..common.resources import FURNACE_FUEL_SMELTS, PLANK_ITEMS

    slots = record.get("furnaces")
    pending = slots.values() if isinstance(slots, dict) else ()
    food = {raw for raw, _ in FOODS}
    batches = [_count(client, raw) for raw, _ in FOODS]
    batches.extend(row["count"] for row in pending if isinstance(row, dict)
                   and row.get("item") in food and type(row.get("count")) is int and row["count"] > 0)
    if not any(batches):
        return None
    # Round each stack separately. Don't take supplies from a player container,
    # use expedition equipment or convert carried crafting logs into fuel.
    stored = {item: _stored(state, item) for item in PLANK_ITEMS}
    for item in sorted(stored, key=stored.get, reverse=True):
        wanted = sum(math.ceil(min(n, 64) / FURNACE_FUEL_SMELTS[item]) for n in batches)
        if stored[item] < PLANK_RESERVE + wanted:
            continue
        before = _count(client, item)
        if _take_spare_stack(client, state, item, wanted):
            return item, before, wanted
        # One bounded supply trip. A stale catalog must not trigger a long search.
        break
    return None


def _stock_up(client: Any, state: Any) -> None:
    """Fetch raw stock home storage holds and the pack does not."""
    for raw, product in SMELTS:
        if getattr(client, "_storage_survival_abort", False):
            return
        if not product.endswith("_ingot"):
            continue
        if not _count(client, raw) and _stored(state, raw):
            _withdraw(client, state, raw, FETCH_RAW)


def _pick(client: Any, held: str, extra: Sequence[Tuple[str, str]] = ()) -> Optional[Tuple[str, str]]:
    """What to load into a furnace: more of what it holds, else the first raw item carried."""
    smelts = SMELTS + tuple(extra)
    for raw, product in smelts:
        if raw == held:
            return (raw, product) if _count(client, raw) else None
    if held:
        return None  # another item is still smelting; leave it be
    return next(((raw, product) for raw, product in smelts if _count(client, raw)), None)


def _supported_air(client, cell):
    from ..common.container_reads import _stand_block

    x, y, z = cell
    return (_stand_block(client, x, y, z) in ("minecraft:air", "minecraft:cave_air")
            and _stand_block(client, x, y - 1, z) in (COBBLESTONE, "minecraft:stone"))


def _replace_missing(client, cell):
    """Place once on a known floor. Never clear a changed cell or build supports."""
    from ..common import combat, inventory
    from ..common.chest_pairs import _data
    from ..common.combat_action import exclusive_combat_action
    from ..common.container_reads import _stand_block
    from ..common.navigation import _verified_navigation_state
    from ..common.storage_safety import storage_travel_safe
    from ..core.exceptions import CommandError, TransportError
    from .storehouse import works_from

    with exclusive_combat_action(client, blocking=False) as acquired:
        if not acquired:
            return "controls busy"
        if not inventory.select_item(client, FURNACE, allow_swap=True):
            return "no spare furnace"
        live = _verified_navigation_state(_data(client.transport.dispatch("get_state", {})))
        here = tuple(int(live["block_position"][a]) for a in "xyz")
        if (live.get("dimension") != "minecraft:overworld" or not storage_travel_safe(live)
                or live.get("is_pathing") is not False or live.get("is_on_ground") is not True
                or live.get("has_gui") or live.get("on_fire") or live.get("eyes_in_water")
                or not works_from(here, cell)):
            return "unsafe or out of reach"
        if combat.scan_for_threats(client, radius=12, raise_on_error=True, player_state=live):
            return "hostile nearby"
        if not _supported_air(client, cell):
            return "cell changed"
        x, y, z = cell
        try:
            client.transport.dispatch("place_block", dict(x=x, y=y, z=z, block=FURNACE,
                                                          expected_item=FURNACE, support_face="up"))
        except (CommandError, TransportError):
            pass  # An uncertain reply still requires a physical read, never a second click.
        return "" if _stand_block(client, *cell) == FURNACE else "placement unverified"


def _approach(client, origin, record):
    """Resolve feet height from live support without moving the saved furnace row."""
    from ..common.container_reads import _safe_stand, _walk_to_stand
    from ..common.food_workstation import _fresh_safe_position
    from ..observability import emit_diagnostic

    x, y, z = primary = stand(origin)
    # A paved apron can be level with the furnace tops. The old feet cells
    # are then solid blocks, even when every furnace is still in place.
    columns = ((x, z), (x - 1, z), (x, z + 1), (x + 1, z + 1))
    options = [(cx, level, cz) for level in (y, y + 1) for cx, cz in columns]
    options.sort(key=lambda cell: list(cell) == record.get("failed_stand"))
    attempts = 0
    for target in options:
        if not _safe_stand(client, target):
            continue
        here = _fresh_safe_position(client, require_grounded=True)
        if here is None or getattr(client, "_storage_survival_abort", False):
            return False
        attempts += 1
        arrived = _walk_to_stand(client, target, math.dist(here, target))
        reason = getattr(client, "_last_navigation_outcome", None)
        if (getattr(client, "_storage_survival_abort", False)
                or getattr(client, "_last_navigation_survival_abort", False)):
            reason = "survival_abort"
        elif arrived:
            if _fresh_safe_position(client, require_grounded=True) == target and _safe_stand(client, target):
                record.pop("failed_stand", None)
                if target != primary:
                    emit_diagnostic("furnace_station", station=target, status="alternate_arrived")
                return True
            reason = "arrival_unverified"
        record["failed_stand"] = list(target)
        emit_diagnostic("furnace_station", station=target, status="bank_unreachable", detail=reason or "unknown")
        if attempts >= 2 or reason not in ("stalled", "timeout"):
            break
    if not attempts:
        emit_diagnostic("furnace_station", station=primary, status="bank_unreachable", detail="no_safe_stand")
    return False


def _repair_bank(client, state, origin, slots):
    from ..common.combat import EntityQueryError
    from ..common.container_reads import _stand_block
    from ..common.navigation import _UnsafeNavigationTelemetry
    from ..core.exceptions import CommandError, TransportError
    from ..observability import emit_diagnostic

    # A finished blueprint is historical. Only rebuild in its original row.
    vacant = []
    for cell in furnaces(origin):
        block = _stand_block(client, *cell)
        if block and block not in (FURNACE, "minecraft:void_air"):
            slots.pop(",".join(map(str, cell)), None)
            if block in ("minecraft:air", "minecraft:cave_air") and _supported_air(client, cell):
                vacant.append(cell)
    if not vacant:
        return True
    if _count(client, FURNACE) < len(vacant):
        supply_furnaces(client, state, FURNACE, len(vacant))
        if getattr(client, "_storage_survival_abort", False) or not _approach(client, origin, _record(state)):
            return False
    vacant.sort(key=lambda cell: abs(cell[0] - stand(origin)[0]), reverse=True)
    for cell in vacant:
        try:
            reason = _replace_missing(client, cell)
        except (CommandError, TransportError, EntityQueryError, _UnsafeNavigationTelemetry, ValueError) as exc:
            reason = type(exc).__name__
        emit_diagnostic("furnace_station", station=cell, status="repair_deferred" if reason else "repaired",
                        detail=reason)
        if reason:
            return reason in ("no spare furnace", "cell changed", "placement unverified")
    return True


def tend_bank(client: Any, state: Any, *, now: Optional[float] = None,
              extra: Sequence[Tuple[str, str]] = ()) -> Tuple[bool, str, int, int]:
    """One visit to every furnace: collect, load, fuel. ``(progressed, detail, before, after)``.

    ``extra`` adds ``(raw, product)`` pairs this visit may load too, after
    the usual ones: logs for charcoal, which are otherwise kept for crafting.
    """
    from ..common.crafting_stations import run_station
    from ..common.container_reads import _stand_block
    from ..observability import emit_diagnostic

    current = time.time() if now is None else float(now)
    origin = blueprint.origin_of(state, KEY)
    if origin is None or not built(state):
        return False, "no furnace bank yet", 0, 0
    record = _record(state)
    if getattr(client, "_storage_survival_abort", False):
        return False, "storage survival stop", 0, 0
    carried_iron = _count(client, "minecraft:raw_iron")
    fuel = _fuel(client, state)
    wood = None if fuel or getattr(client, "_storage_survival_abort", False) else _food_fuel(client, state, record)
    if wood:
        fuel, floor, budget = wood
    if getattr(client, "_storage_survival_abort", False):
        return False, "storage survival stop", 0, 0
    if not wood:
        _stock_up(client, state)
    if getattr(client, "_storage_survival_abort", False) or not _approach(client, origin, record):
        return False, "furnace bank approach failed", 0, 0
    slots = record.get("furnaces") if isinstance(record.get("furnaces"), dict) else {}
    if not _repair_bank(client, state, origin, slots):
        return False, "furnace repair interrupted", 0, 0
    collected: Dict[str, int] = {}
    loaded = 0
    problems: List[str] = []

    def retry(key):
        prior = slots.get(key)
        # Keep old evidence for diagnosis, outside the live pending-iron count.
        if isinstance(prior, dict) and prior.get("unverified"):
            prior = prior.get("last_known")
        slots[key] = {"unverified": True, "last_known": prior, "ready_at": current + MIN_TEND_GAP}

    for position in furnaces(origin):
        key = ",".join(map(str, position))
        block = _stand_block(client, *position)
        if block != FURNACE:
            status = "unreadable" if not block or block == "minecraft:void_air" else "missing"
            emit_diagnostic("furnace_station", station=position, status=status, block=block)
            if status == "unreadable":
                retry(key)
            problems.append(f"{status} furnace at {position} ({block or 'unknown'})")
            continue
        held = slots.get(key, {}).get("item", "") if isinstance(slots.get(key), Mapping) else ""
        if wood:
            if budget <= 0 or _count(client, fuel) < floor + budget:
                break
            choice = next(((raw, product) for raw, product in FOODS
                           if (not held or held == raw) and _count(client, raw)), None)
        else:
            choice = _pick(client, held, extra)
        visit = run_station(client, "furnace", action="tend", position=position,
                            load=choice[0] if choice else None,
                            output=choice[1] if choice else None, fuel=fuel,
                            **({"fuel_budget": budget, "fuel_floor": floor} if wood else {}))
        if wood:
            budget = budget - visit.fuelled if visit.slots_verified else 0
        status = "opened" if visit.slots_verified else "unverified" if visit.opened else "failed"
        emit_diagnostic("furnace_station", station=position, status=status,
                        detail=visit.problem, loaded=visit.loaded, collected=sum(visit.collected.values()),
                        fuelled=visit.fuelled)
        for item, count in visit.collected.items():
            collected[item] = collected.get(item, 0) + count
        loaded += visit.loaded
        if not visit.slots_verified:
            retry(key)
            problems.append(visit.problem)
            continue
        slots[key] = {"item": visit.input_item, "count": visit.input_count,
                      "ready_at": current + visit.seconds_left if visit.fuel_count or visit.fuelled or visit.input_count == 0
                      else current + IDLE_TEND_SECONDS}
        if visit.problem:
            problems.append(visit.problem)
    record["furnaces"] = slots
    waiting = [float(s["ready_at"]) for s in slots.values() if isinstance(s, Mapping)
               and (s.get("count") or s.get("unverified"))]
    record["next_check"] = max(current + MIN_TEND_GAP, min(waiting)) if waiting else current + IDLE_TEND_SECONDS
    record["last_tended"] = current
    record["stalled_until"] = 0.0 if loaded else current + STALLED_SECONDS
    record["last_carried_iron"] = carried_iron
    if collected:
        emit_diagnostic("production_yield", source="furnace_bank", items=dict(collected))
    if collected.get("minecraft:iron_ingot"):
        from .iron_stockpile import _bank

        _bank(client, state)
    made = sum(collected.values())
    gains = ", ".join(f"{count} {_short(item)}" for item, count in sorted(collected.items()))
    parts = [f"collected {gains or 'nothing'}", f"loaded {loaded}", f"fuel {_short(fuel) if fuel else 'none'}"]
    if not fuel and not loaded and any(_count(client, raw) for raw, _ in FOODS):
        problems.append("raw food waiting for coal, charcoal or surplus planks")
    if problems:
        parts.append("problems: " + "; ".join(sorted(set(problems))))
    detail = "furnace bank: " + ", ".join(parts)
    print(f"FURNACE BANK: {detail}")
    return made + loaded > 0, detail, 0, made + loaded


def _short(item: str) -> str:
    return item.split(":")[-1]


def carried_raw(client: Any) -> int:
    return sum(_count(client, raw) for raw, _product in SMELTS)


def load_later(client: Any, state: Any) -> Optional[int]:
    """Leave carried raw stock in the bank: ingots it had finished, or None with no bank."""
    if not built(state):
        return None
    before = _count(client, "minecraft:iron_ingot")
    tend_bank(client, state)
    return max(0, _count(client, "minecraft:iron_ingot") - before)


def select_furnace_bank(state: Any, signals: Any, cooldown_ready: bool, *, now: Optional[float] = None):
    """Build the bank once, then tend it when a batch is done or a batch is carried."""
    from .house_upkeep import _house_origin
    from .local_opportunity import LocalOpportunity, OpportunityKind

    current = time.time() if now is None else float(now)
    house = _house_origin(state)
    if not cooldown_ready or house is None or not getattr(signals, "safe_for_local_work", False):
        return None
    if not built(state):
        if not blueprint.due(state, KEY, now=current):
            return None
        return LocalOpportunity(OpportunityKind.FURNACE_BANK, SCORE, "build a furnace bank at home", location=house)
    record = _record(state)
    counter = getattr(signals, "count", None)
    carried = sum(counter(raw) for raw, _product in SMELTS) if callable(counter) else 0
    stalled = current < float(record.get("stalled_until", 0) or 0)
    from . import mining_gates, pack_upkeep
    from .iron_stockpile import IRON_REFILL_SCORE, RAW_IRON

    due = blueprint.due(state, KEY, now=current)
    if (mining_gates._repairing(state) and getattr(signals, "inventory_observed", False)
            and pack_upkeep._at_home(getattr(signals, "position", None), house)):
        raw = counter(RAW_IRON) if callable(counter) else 0
        prior = record.get("last_carried_iron")
        # A new haul can interrupt an idle wait. Never loop on the same blocked input.
        fresh = type(prior) is int and 0 <= prior < raw
        if ((raw > 0 and (due or not stalled or fresh))
                or (due and mining_gates.pending_iron(state, current))):
            return LocalOpportunity(OpportunityKind.FURNACE_BANK, IRON_REFILL_SCORE + 1,
                                    "tend iron for armor before another descent", location=house)
    if due or (carried >= MIN_LOAD and not stalled):
        return LocalOpportunity(OpportunityKind.FURNACE_BANK, SCORE, "tend the furnace bank", location=house)
    return None


def run_furnace_bank(client: Any, state: Any) -> Tuple[bool, str, int, int]:
    if built(state):
        return tend_bank(client, state)
    return blueprint.run(client, state, BANK)


__all__ = ["BANK", "FURNACES", "KEY", "SMELTS", "built", "carried_raw", "furnaces", "load_later",
           "run_furnace_bank", "select_furnace_bank", "stand", "tend_bank"]
