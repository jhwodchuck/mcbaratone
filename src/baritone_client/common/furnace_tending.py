"""Load a furnace and walk away; collect what it made on a later visit.

``smelt_in_furnace`` stands at the furnace until the whole batch is done,
about ten seconds an item: five minutes for a stack of raw iron. A furnace
keeps smelting with nobody beside it, so ``tend_furnace`` does one visit:

1. take out finished output (slot 2);
2. put a carried stack of ``load`` in the input slot when it is empty or
   holds the same item, using the bridge's ``smelt_items``, which checks the
   transfer landed;
3. top the fuel slot up to what the input needs, one coal at a time: a
   whole stack in one furnace would leave the next one with none;
4. close the furnace and report what is in it now.

It never evicts another item from the input, so a batch already smelting
finishes. Input goes in only with fuel to burn it, carried or in the slot.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any, Dict, Mapping, Optional, Tuple

FURNACE_MENUS = {"FurnaceMenu", "FurnaceScreenHandler", "BlastFurnaceMenu", "SmokerMenu",
                 "BlastFurnaceScreenHandler", "SmokerScreenHandler"}
#: A furnace smelts one item in ten seconds; coal and charcoal burn for eight.
SECONDS_PER_ITEM = 10.0
FUEL_SMELTS = {"minecraft:coal": 8, "minecraft:charcoal": 8}

Slots = Dict[int, Mapping[str, Any]]


@dataclass
class FurnaceVisit:
    opened: bool = False
    collected: Dict[str, int] = field(default_factory=dict)
    loaded: int = 0
    fuelled: int = 0
    input_item: str = ""
    input_count: int = 0
    fuel_count: int = 0
    output_left: int = 0
    problem: str = ""
    slots_verified: bool = False

    @property
    def seconds_left(self) -> float:
        return self.input_count * SECONDS_PER_ITEM


def _count(slot: Optional[Mapping[str, Any]]) -> int:
    if not slot or slot.get("id") in (None, "", "minecraft:air"):
        return 0
    try:
        return max(0, int(slot.get("count", 0) or 0))
    except (TypeError, ValueError):
        return 0


def _read(client: Any) -> Tuple[Optional[int], Slots]:
    screen = client.transport.dispatch("get_screen", {})
    data = screen.get("data", screen) if isinstance(screen, Mapping) else {}
    if data.get("type") not in FURNACE_MENUS or data.get("sync_id") is None:
        return None, {}
    slots = {int(s["slot"]): s for s in data.get("slots", []) if isinstance(s, Mapping) and "slot" in s}
    return (int(data["sync_id"]), slots) if all(i in slots for i in (0, 1, 2)) else (None, {})


def _source(slots: Slots, item: Optional[str]) -> Optional[int]:
    """The largest carried stack of ``item``."""
    found = [(_count(s), i) for i, s in slots.items() if i >= 3 and item and s.get("id") == item and _count(s)]
    return max(found)[1] if found else None


def _click(client: Any, sync_id: int, slot: int, button: int) -> None:
    client.transport.dispatch("inventory_click", {"slot": slot, "type": "PICKUP", "button": button,
                                                  "sync_id": sync_id})


def _add_fuel(client: Any, sync_id: int, slots: Slots, fuel: str, wanted: int) -> Tuple[int, Slots, str]:
    """Move ``wanted`` of the carried ``fuel`` into slot 1 one at a time.

    Picks the stack up, right-clicks single items onto the fuel slot and puts
    the rest back where it came from. Returns ``(moved, slots, problem)``.

    The pack stack must shrink by exactly ``wanted``: a lost click shows
    there. The fuel slot may read one short, because a furnace with input
    lights as soon as its first coal lands and burns that coal at once.
    """
    source = _source(slots, fuel)
    if source is None or wanted <= 0:
        return 0, slots, ""
    before_fuel, before_source = _count(slots[1]), _count(slots[source])
    wanted = min(wanted, before_source)
    _click(client, sync_id, source, 0)
    for _ in range(wanted):
        _click(client, sync_id, 1, 1)
    _click(client, sync_id, source, 0)
    _sync, after = _read(client)
    if not after or _sync != sync_id:
        return 0, {}, "the furnace screen closed while fuelling"
    gained = _count(after[1]) - before_fuel
    if _count(after.get(source)) != before_source - wanted or not wanted - 1 <= gained <= wanted:
        return 0, after, "the fuel transfer was not verified"
    return wanted, after, ""


def tend_furnace(client: Any, position: Tuple[int, int, int], *, load: Optional[str] = None,
                 output: Optional[str] = None, fuel: Optional[str] = None,
                 fuel_budget: int = 0, fuel_floor: int = 0) -> FurnaceVisit:
    """One visit: collect, load, fuel, close. Never waits for smelting."""
    def safe_iron_batch(view):
        if load != "minecraft:raw_iron" or fuel_floor < 4:
            return True
        return (len(view) == 39 and set(view) == set(range(39))
                and (not _count(view[0]) or view[0].get("id") == load)
                and (not _count(view[1]) or view[1].get("plain_for_crafting") is True)
                and all(s.get("plain_for_crafting") is True for s in view.values()
                        if _count(s) and s.get("id") in (load, fuel)))

    from . import container_reads, harness_ops
    from ..observability import emit_diagnostic
    from ..core.exceptions import CommandError, TransportError

    visit = FurnaceVisit()
    if (not container_reads.approach_container(client, position)
            or container_reads._stand_block(client, *position) != "minecraft:furnace"):
        visit.problem = f"could not open the furnace at {position}: approach or target unverified"
        return visit

    def report(verified):
        selected = getattr(client, "_container_stand", None)
        container_reads.remember_access(client, position, verified)
        emit_diagnostic("workstation_access", station=position, verified=verified,
                        access_stand=selected[1] if isinstance(selected, tuple) else None)

    if not harness_ops.open_container(client, position, attempts=1, allow_reposition=False):
        report(False)
        visit.problem = f"could not open the furnace at {position}"
        return visit
    try:
        sync_id, slots = _read(client)
        report(sync_id is not None and sync_id > 0)
        if sync_id is None or sync_id <= 0:
            visit.problem = "no furnace screen"
            return visit
        visit.opened = True
        made = _count(slots[2])
        if made:
            item = str(slots[2]["id"])

            def carried(view):
                return sum(_count(v) for k, v in view.items() if k >= 3 and v.get("id") == item)

            before = carried(slots)
            expected_sync = sync_id
            client.transport.dispatch("inventory_click", {"slot": 2, "type": "QUICK_MOVE", "button": 0,
                                                          "sync_id": sync_id})
            sync_id, slots = _read(client)
            if sync_id != expected_sync:
                visit.opened = False
                visit.problem = "the furnace screen changed"
                return visit
            taken = made - _count(slots[2])
            if taken != carried(slots) - before:
                visit.opened = False
                visit.problem = "the furnace output transfer was not verified"
                return visit
            if taken > 0:
                visit.collected[item] = taken
            if _count(slots[2]):
                visit.problem = "no room in the pack for all the output"
        if not safe_iron_batch(slots):
            visit.problem = "iron ingredients unverified"
            return visit
        burn = FUEL_SMELTS.get(fuel or "", 0)
        wood = bool(fuel and not burn)
        if wood:
            from .resources import PLANK_ITEMS, FURNACE_FUEL_SMELTS

            active = slots[0].get("id") if _count(slots[0]) else load
            armor_iron = (active == load == "minecraft:raw_iron" and output == "minecraft:iron_ingot"
                          and fuel_floor >= 4 and fuel_budget > 0)
            if fuel in PLANK_ITEMS and (armor_iron or active in {
                "minecraft:porkchop", "minecraft:beef", "minecraft:chicken", "minecraft:mutton",
                "minecraft:potato",
            }):
                burn = FURNACE_FUEL_SMELTS[fuel]
        fuel_free = not _count(slots[1]) or slots[1].get("id") == fuel
        can_fuel = bool(burn) and fuel_free and _source(slots, fuel) is not None
        current, waiting = slots[0], slots[2]
        room = 64 - _count(current)
        same = not _count(current) or current.get("id") == load
        output_free = not _count(waiting) or waiting.get("id") == output
        source = _source(slots, load) if load and same and room > 0 and output_free else None
        if wood and burn:
            pack_fuel = sum(_count(s) for k, s in slots.items() if k >= 3 and s.get("id") == fuel)
            available = min(fuel_budget, pack_fuel - fuel_floor, _count(slots.get(_source(slots, fuel))))
            need = _count(current) + min(room, _count(slots.get(source)))
            if available < math.ceil(need / burn) - _count(slots[1]):
                source = None
                visit.problem = "food fuel budget insufficient"
        if source is not None and (_count(slots[1]) or can_fuel):
            before = _count(current)
            payload: Dict[str, Any] = {"sync_id": sync_id, "input_slot": source}
            if output:
                payload["expected_output"] = output
            expected_sync = sync_id
            response = client.transport.dispatch("smelt_items", payload)
            result = response.get("data", response) if isinstance(response, Mapping) else {}
            sync_id, slots = _read(client)
            if sync_id != expected_sync:
                visit.problem = "the furnace screen changed"
                return visit
            if (not isinstance(result, Mapping) or result.get("moved") is not True or result.get("postcondition_verified") is False
                    or (_count(slots[0]) and slots[0].get("id") != load)):
                visit.problem = "the furnace load was not verified"
                return visit
            visit.loaded = max(0, _count(slots[0]) - before) or (1 if result.get("input_consumed") else 0)
        problem = ""
        if can_fuel and not safe_iron_batch(slots):
            visit.problem = "iron ingredients changed"
            return visit
        if can_fuel:
            # Fuel for what waits in the input (none for an empty one): a lit furnace's current item is paid for.
            wanted = math.ceil(_count(slots[0]) / burn) - _count(slots[1])
            if wood:
                remaining = sum(_count(s) for k, s in slots.items() if k >= 3 and s.get("id") == fuel)
                wanted = min(wanted, fuel_budget, remaining - fuel_floor)
            visit.fuelled, slots, problem = _add_fuel(client, sync_id, slots, str(fuel), wanted)
            visit.problem = visit.problem or problem
            if not slots:
                return visit
        visit.input_item = str(slots[0].get("id", "")) if _count(slots[0]) else ""
        visit.input_count = _count(slots[0])
        visit.fuel_count = _count(slots[1])
        visit.output_left = _count(slots[2])
        visit.slots_verified = not problem
        return visit
    except (CommandError, TransportError, TypeError, ValueError, OverflowError) as exc:
        visit.problem = f"furnace state unverified ({type(exc).__name__})"
        return visit
    finally:
        try:
            client.transport.dispatch("close_screen", {})
        except Exception:
            pass


__all__ = ["FUEL_SMELTS", "FurnaceVisit", "SECONDS_PER_ITEM", "tend_furnace"]
