"""Keep the pack to one carry limit per item, at home, between objectives.

The pack was only tidied as an iron trip left, and only once it had fewer
than ten free slots, so whatever the bot picked up rode along for hours. The
crop job also ran whenever fewer than 18 wheat were carried: on a home whose
wheat plots had failed it harvested the carrot patch instead, again and again.
Live A1 2026-12-10: 162 carrots, 145 cobblestone and 28 bread carried, 1,792
carrots banked (28 chest slots), and up to 80 new carrots an hour against
about 12 eaten.

``CARRY_LIMITS`` is the one table: what any job may carry of an item before
the rest belongs in a home chest. The iron-trip prep keeps the same carrot and
cobblestone figures. ``CARRY_MINIMUMS`` tops carrots up from home storage, so
meals draw the banked stock down instead of the crop job harvesting more.
A crowded pack also triggers a bounded home deposit of mining leftovers
and retired equipment, even when every individual stack is below its limit.
Only when a new chest is needed and too few slots are left to craft it does
the tidy throw a stack or more of plain spoil away.
"""

from __future__ import annotations

import math
import time
from typing import Any, Dict, Mapping, Optional, Tuple

CARROT = "minecraft:carrot"
WOODS = ("oak", "spruce", "birch", "jungle", "acacia", "dark_oak", "mangrove", "cherry", "pale_oak",
          "bamboo", "crimson", "warped")
#: Pickups no trip uses, banked when the pack needs room. Live A1 2026-12-17:
#: a button, a bottle, roots, magma cream, bone meal, fences and slabs held 7
#: of 28 used slots, the iron trip needed 10 free and had 8-9, and no bank list
#: named any of them, so every tidy ended "no_excess".
BANKABLE_PICKUPS = frozenset({
    "minecraft:polished_andesite_stairs", "minecraft:stone_bricks", "minecraft:white_banner",
    "minecraft:leaf_litter", "minecraft:lead", "minecraft:leather", "minecraft:red_mushroom", "minecraft:brown_mushroom",
    "minecraft:poppy",  # iron farm byproduct
    "minecraft:bone_meal",  # composter output; nothing spends it from the pack
    "minecraft:ominous_bottle", "minecraft:crimson_roots", "minecraft:warped_roots",  # no consumer
    "minecraft:magma_cream",  # brewing withdraws it from home
    "minecraft:phantom_membrane",  # storms bring phantoms; nothing repairs an elytra
    "minecraft:polished_deepslate",  # ancient building scrap; nothing crafts with it
}) | frozenset(f"minecraft:{wood}_{kind}" for wood in WOODS for kind in ("button", "fence", "slab"))
#: Most an item may be carried before the surplus is banked at home.
CARRY_LIMITS: Mapping[str, int] = {
    CARROT: 64,  # the iron prep's STORAGE_FOOD_RESERVE
    "minecraft:potato": 64,
    "minecraft:beetroot": 64,
    "minecraft:raw_copper": 64,
    "minecraft:copper_ingot": 64,
    "minecraft:wheat": 64,
    "minecraft:bread": 64,  # twice the prepared-food target of 32
    "minecraft:cobblestone": 64,  # the iron prep's retain floor
}
#: Least carried while home storage holds more; topped up to the limit.
CARRY_MINIMUMS: Mapping[str, int] = {CARROT: 32}
#: Bank only a full stack over the limit: a top-up shift-clicks whole stacks,
#: and a pack one stack over must not send the next tidy straight back.
STACK = 64
SPARE_DOORS = 8
SCORE = 115  # above the crop job's best (112) so stored carrots come first
FAIL_RETRY_SECONDS = 3600.0
KEY = "pack_upkeep"


def _count(counts: Mapping[str, Any], item: str) -> int:
    try:
        value = counts.get(item, 0)
        return max(0, int(value)) if type(value) is int else 0
    except (AttributeError, TypeError, ValueError):
        return 0


def at_limit(counts: Mapping[str, Any], items) -> bool:
    """Whether any of ``items`` is carried at or over its carry limit.

    The crop job harvests every ripe crop in range, so one full crop stops it.
    """
    return any(item in CARRY_LIMITS and _count(counts, item) >= CARRY_LIMITS[item] for item in items)


def over_limit(counts: Mapping[str, Any]) -> Dict[str, int]:
    """Items carried at least a full stack over their carry limit, and by how much."""
    over = {item: _count(counts, item) - limit for item, limit in CARRY_LIMITS.items()}
    return {item: excess for item, excess in over.items() if excess >= STACK}


def under_minimum(counts: Mapping[str, Any]) -> Dict[str, int]:
    """Items carried below their minimum, and how many short of the limit."""
    return {item: CARRY_LIMITS[item] - _count(counts, item)
            for item, least in CARRY_MINIMUMS.items() if _count(counts, item) < least}


def _record(state: Any) -> dict:
    custom = getattr(state, "custom_data", None)
    if not isinstance(custom, dict):
        return {}
    record = custom.get(KEY)
    if not isinstance(record, dict):
        record = custom[KEY] = {}
    return record


def _at_home(position, anchor) -> bool:
    from .spent_gear import HOME_RADIUS, HOME_VERTICAL

    try:
        return (math.hypot(position[0] - anchor[0], position[2] - anchor[2]) <= HOME_RADIUS
                and abs(position[1] - anchor[1]) <= HOME_VERTICAL)
    except (IndexError, TypeError):
        return False


def home_stock(client: Any, state: Any, anchor, item: str) -> int:
    """How many of ``item`` the catalog last saw in home containers.

    Selection runs on every scheduling decision, so a state with no run
    directory (a test double) reads nothing rather than create a catalog.
    """
    from ..common.storage_catalog import catalog_for

    if not getattr(state, "checkpoint_dir", None):
        return 0
    try:
        rows = catalog_for(client, state).find_item(item)
    except Exception:
        return 0  # the catalog is a hint; no hint, no trip
    return sum(int(row.get("count") or 0) for row in rows
               if "overworld" in str(row.get("dimension", ""))
               and _at_home((row.get("x"), row.get("y"), row.get("z")), anchor))


def select_pack_opportunity(client: Any, state: Any, signals: Any, cooldown_ready: bool,
                            *, now: Optional[float] = None):
    """Offer one tidy at home while the pack is off its carry limits."""
    from .armor_recovery import _home
    from .house_upkeep import house_upkeep_allowed
    from .local_opportunity import LocalOpportunity, OpportunityKind

    current = time.time() if now is None else float(now)
    if (not cooldown_ready or "overworld" not in str(getattr(signals, "dimension", ""))
            or not house_upkeep_allowed(signals)
            or not getattr(signals, "entities_observed", False)):
        return None
    anchor = _home(state)
    if anchor is None or not _at_home(signals.position, anchor):
        return None
    from .iron_stockpile import ROOM_WANTED

    free = getattr(signals, "free_pack_slots", None)
    record = _record(state)
    if (getattr(signals, "safe_for_local_work", False)
            and type(free) is int and 0 <= free < ROOM_WANTED
            and current >= float(record.get("room_retry", 0) or 0)):
        return LocalOpportunity(OpportunityKind.PACK_UPKEEP, 189,
                                f"only {free} free pack slots, prepare {ROOM_WANTED} at home",
                                location=tuple(int(v) for v in anchor), target_item="pack_space")
    if float(record.get("next_attempt", 0) or 0) > current:
        return None
    counts = getattr(signals, "inventory", {}) or {}
    over = over_limit(counts)
    short = {item: n for item, n in under_minimum(counts).items()
             if home_stock(client, state, anchor, item) > 0}
    if not over and not short:
        return None
    parts = [f"{excess} {item.split(':')[-1]} over its carry limit" for item, excess in over.items()]
    parts += [f"{item.split(':')[-1]} below {CARRY_MINIMUMS[item]} with more at home" for item in short]
    return LocalOpportunity(OpportunityKind.PACK_UPKEEP, SCORE, "; ".join(parts),
                            location=tuple(int(v) for v in anchor))


def _off_plan(counts: Mapping[str, Any]) -> int:
    return sum(over_limit(counts).values()) + sum(under_minimum(counts).values())


def run_pack_upkeep(client: Any, state: Any, *, now: Optional[float] = None) -> Tuple[bool, str, int, int]:
    """Bank surplus over the carry limits and top up short items from home.

    The catalog only picks which chests to try; every move is verified on an
    open screen. Returns ``(success, detail, off_plan_before, off_plan_after)``.
    """
    from ..common.home_respawn import withdraw_from_home_containers
    from ..common.inventory import deposit_excess_to_chest, get_inventory
    from ..common.storage_catalog import catalog_for
    from ..common.tasks import PlayerDeathDetected, SurvivalRecoveryRequired
    from ..core.exceptions import CommandError
    from .armor_recovery import _home
    from .spent_gear import HOME_RADIUS, HOME_VERTICAL, home_deposit_targets

    current = time.time() if now is None else float(now)
    record = _record(state)
    anchor = _home(state)
    if anchor is None:
        return False, "no home anchor for the pack", 0, 0
    counts = get_inventory(client)
    before = _off_plan(counts)
    over = over_limit(counts)
    if over:
        try:
            chests = home_deposit_targets(client, catalog_for(client, state), anchor, over)
        except (PlayerDeathDetected, SurvivalRecoveryRequired):
            raise
        except Exception as exc:
            chests = []
            print(f"PACK: home chest lookup deferred ({exc})")
        for chest, allowed in chests:
            deposit = allowed.intersection(over)
            if not deposit:
                continue
            try:
                moved = deposit_excess_to_chest(client, chest, deposit_items=deposit,
                                                retain_counts=dict(CARRY_LIMITS), state=state)
            except CommandError as exc:
                moved = 0
                print(f"PACK: chest interaction rejected at {chest} ({exc})")
            if moved > 0:
                print(f"PACK: banked {moved} stack(s) over carry limits at {chest}")
            over = over_limit(get_inventory(client))
            if not over:
                break
    for item in under_minimum(get_inventory(client)):
        withdraw_from_home_containers(client, state, item, CARRY_LIMITS[item], origin=anchor,
                                      radius=HOME_RADIUS, max_vertical=HOME_VERTICAL, recovery=True)
    counts = get_inventory(client)
    after = _off_plan(counts)
    if after < before:
        record.pop("next_attempt", None)
        return True, f"pack brought toward its carry limits ({before} -> {after} item(s) off plan)", before, after
    record["next_attempt"] = current + FAIL_RETRY_SECONDS
    left = ", ".join(f"{n} {item.split(':')[-1]}" for item, n in over_limit(counts).items())
    detail = (f"no home chest took the surplus ({left})" if left
              else "no verified top-up from home storage")
    print(f"PACK: {detail}; next try in {FAIL_RETRY_SECONDS / 60:.0f} min")
    return False, detail, before, after


__all__ = [
    "CARRY_LIMITS", "CARRY_MINIMUMS", "STACK", "at_limit", "home_stock", "over_limit",
    "prepare_departure", "run_pack_upkeep", "select_pack_opportunity", "under_minimum",
]


def _room_limits():
    # Even a partial stack of unsmelted copper belongs in ore storage
    # under pressure. The general over-harvest threshold stays unchanged.
    return {**CARRY_LIMITS, "minecraft:raw_copper": 0}


def _end_cargo(state, slots):
    """Bank loose gems and cleric purchases only after a completed return.

    These stacks have no field use during End preparation. Leave ore for
    replacement gear, trade currency and every outstanding receipt intact.
    The transfer works by item ID, so one custom stack protects all its twins.
    """
    from ..common.pearl_market import LEVEL_GOODS
    from .goal_reservations import _GOAL
    from .state_manager import Phase

    goal = getattr(state, _GOAL, None) or getattr(state, "current_phase", None)
    if goal is not Phase.WORLD_UNLOCK:
        return set()
    data = getattr(state, "custom_data", None)
    book = data.get("pearl_trading", {}) if isinstance(data, dict) else None
    if not isinstance(book, dict) or "trip" in book or "pending" in book:
        return set()
    cargo = {"minecraft:diamond", "minecraft:prismarine_crystals"} | {item for item, _ in LEVEL_GOODS.values()}
    return cargo - {row["id"] for row in slots if row.get("plain_for_feed") is not True}


def _room_items(raw, state=None):
    """Bank spare building materials while keeping one wood and replanting supply."""
    from ..inventory_evidence import unwrap_inventory
    from ..common.tunnel_miner import DIGGING_JUNK
    from ..common.resources import LOG_BLOCKS, PLANK_ITEMS
    from .iron_stockpile import CLUTTER, WANT_TORCHES

    items = set(CLUTTER | DIGGING_JUNK | BANKABLE_PICKUPS) | set(PLANK_ITEMS) | {"minecraft:raw_copper"}
    totals = {}
    slots = unwrap_inventory(raw)["inventory"]
    for slot in slots:
        item = slot["id"]
        totals[item] = totals.get(item, 0) + slot["count"]
    items.update(_end_cargo(state, slots).intersection(totals))
    for family in (PLANK_ITEMS, [item for item in CLUTTER if item.endswith("_sapling")]):
        carried = [item for item in family if totals.get(item)]
        if carried:
            keep = max(carried, key=lambda item: (totals[item], item))
            if keep in PLANK_ITEMS and totals[keep] < 4:
                items.difference_update(carried)
            else:
                items.discard(keep)
    fuel = totals.get("minecraft:coal", 0) + totals.get("minecraft:charcoal", 0)
    if (totals.get("minecraft:torch", 0) + 4 * fuel >= WANT_TORCHES
            and any(totals.get(item, 0) >= 4 for item in PLANK_ITEMS)):
        items.update(LOG_BLOCKS)
    items.update(item for item, limit in CARRY_LIMITS.items() if totals.get(item, 0) > limit)
    # A few doors are kit. The iron prep already banks a larger pile.
    items.update(item for item in totals if item.endswith("_door") and totals[item] > SPARE_DOORS)
    return items


def _overflow_chest(state):
    storage = state.custom_data.get("mining_storage")
    chest = storage.get("chest") if isinstance(storage, dict) else None
    return tuple(chest) if isinstance(chest, (list, tuple)) else ()


def _crafting_slots_needed(plain):
    """``(wanted, least)`` free slots to turn this wood into a chest.

    The chest needs one. Planks from carried logs need one more, however many
    kinds there are: a second kind is cut only once the first is used up,
    which empties its slot. Fetching wood needs three from a tree but only
    two from storage, so two are still worth having.
    """
    from ..common.resources import LOG_TO_PLANKS, PLANK_ITEMS
    from .pack_supplies import PLANK_TARGET

    planks = sum(plain[item] for item in PLANK_ITEMS)
    if planks >= PLANK_TARGET:
        return 1, 1
    if planks + 4 * sum(plain[log] for log in LOG_TO_PLANKS) >= PLANK_TARGET:
        return 2, 2
    return 3, 2


def _free_crafting_slots(client, stacks, free, wanted, least):
    """Throw whole stacks of plain spoil so that a chest can be crafted.

    Live A1 2026-12-25: most home chests were lost in one night, the rest were
    full of stone, and all 36 slots were taken. The pack held 64 planks, but a
    chest needs one empty slot to be crafted into. Every tidy for four days
    ended "no_crafting_room", and iron and pearl trips waited behind it.
    2026-12-30: one slot was free, but 11 planks and ten logs needed two.

    Nothing is thrown unless it makes room for the ``least`` that can help.
    """
    from ..common.inventory import drop_items
    from ..common.tunnel_miner import DIGGING_JUNK
    from ..inventory_evidence import observed_free_slots
    from ..observability import emit_diagnostic
    from .iron_preparation import LAST_RESORT_JUNK
    from .refined_stone import RAW

    named = {row["id"] for row in stacks if row.get("count") and row.get("plain_for_feed") is not True}
    # The bow kit spends feathers. Stone the walls are built from goes last.
    spoil = (DIGGING_JUNK | LAST_RESORT_JUNK | {"minecraft:netherrack"}) - named - {"minecraft:feather"}
    keep = {"minecraft:cobblestone": CARRY_LIMITS["minecraft:cobblestone"]}
    totals = {}
    for row in stacks:
        totals[row["id"]] = totals.get(row["id"], 0) + row["count"]
    throwable = 0
    for row in stacks:
        item, count = row["id"], row["count"]
        if count and item in spoil and totals[item] - count >= keep.get(item, 0):
            totals[item] -= count
            throwable += 1
    if free + throwable < least:
        return False
    before = free
    for tier in (spoil.difference(RAW), spoil.intersection(RAW)):
        if free < wanted:
            drop_items(client, sorted(tier), max_stacks=wanted - free, retain_counts=keep)
            free = observed_free_slots(client.transport.dispatch("get_inventory", {})) or 0
    made = free > before
    emit_diagnostic("pack_space", outcome="crafting_room_made" if made else "crafting_room_missing",
                    free_before=before, free_after=free, required=wanted)
    return made


def _try_pack_overflow(client, state, anchor, raw, free, previous_chest):
    """Use existing storage first, then fund one verified overflow chest."""
    from collections import Counter
    from ..common.resources import PLANK_ITEMS
    from ..inventory_evidence import unwrap_inventory
    from .goal_reservations import retain_counts
    from .iron_stockpile import ROOM_WANTED
    from .mining_storage import bank_mining_overflow, craft_overflow_chest, return_to_anchor

    if _overflow_chest(state) != previous_chest:
        return "already_expanded"
    retains = retain_counts(state, _room_limits())
    stacks = unwrap_inventory(raw)["inventory"]
    totals = Counter()
    for row in stacks:
        totals[row["id"]] += row["count"]
    eligible = {item for item in _room_items(raw, state) if totals[item] > retains.get(item, 0)}
    if not eligible:
        from .spent_gear import _carried_spent

        if not _carried_spent(client, state)[1]:
            return "no_excess"
        # An empty allow-list would activate the generic deposit defaults.
        eligible.add("minecraft:cobblestone")
    # Fund the chest first so cleanup cannot spend the escape supplies.
    plain = Counter()
    for row in stacks:
        if row.get("plain_for_feed") is True:
            plain[row["id"]] += row["count"]
    if plain["minecraft:chest"] != totals["minecraft:chest"]:
        return "custom_chest"
    if not plain["minecraft:chest"]:
        eligible.difference_update(PLANK_ITEMS)
        if not eligible:
            return "planks_reserved"
        wanted, least = _crafting_slots_needed(plain)
        # Throw only from the anchor. A walk back could collect the stack.
        threw = (free < wanted and return_to_anchor(client, state, anchor)
                 and _free_crafting_slots(client, stacks, free, wanted, least))
        if not free and not threw:
            return "no_crafting_room"
        if sum(plain[p] for p in PLANK_ITEMS) < 12:
            from .pack_supplies import supply_capacity

            if not supply_capacity(client, state, anchor):
                return "no_spare_chest_materials"
        if threw:
            # Fill the new slot now: visiting the full chests first can walk
            # over the thrown stack, and it would take the slot back.
            craft_overflow_chest(client, state, anchor)
    if not bank_mining_overflow(client, state, anchor, ROOM_WANTED, eligible, retains):
        return "overflow_insufficient"
    return "overflow_reported_ready"


def make_pack_space(client, state, *, now=None):
    """Re-read capacity on both sides of a home unload that banks before it discards."""
    from ..common.doorstep import mend_doorstep
    from ..common.food_workstation import _fresh_safe_position, _starter_house_origin
    from ..inventory_evidence import observed_free_slots
    from ..observability import emit_diagnostic
    from .armor_recovery import _home
    from .iron_stockpile import ROOM_WANTED
    from .mining_storage import bank_home_excess
    from .spent_gear import bank_spent_gear_at_home

    anchor = _home(state)
    record = _record(state)
    record["room_retry"] = (time.time() if now is None else now) + 300
    if anchor is None or not _at_home(_fresh_safe_position(client, require_grounded=True), anchor):
        return False, "pack cleanup requires a verified home position", 0, 0

    def read():
        return observed_free_slots(client.transport.dispatch("get_inventory", {}))

    # The home chests stand indoors. Without a doorstep no walk reaches them.
    mend_doorstep(client, _starter_house_origin(state, anchor))
    raw = client.transport.dispatch("get_inventory", {})
    before = observed_free_slots(raw)
    if before is None or before >= ROOM_WANTED:
        return False, "pack cleanup no longer confirmed necessary", 0, 0
    previous_chest = _overflow_chest(state)
    from .gear_recycling import DURABILITY, consolidate_carried
    from ..inventory_evidence import unwrap_inventory

    carried = [s["id"] for s in unwrap_inventory(raw)["inventory"] if s["id"] in DURABILITY]
    if len(set(carried)) < len(carried):
        consolidate_carried(client, state, anchor, ROOM_WANTED)
        raw = client.transport.dispatch("get_inventory", {})
        if observed_free_slots(raw) is None:
            return False, "pack after repair unverified", 0, 0
    ready = bank_home_excess(client, state, anchor, ROOM_WANTED, _room_items(raw, state), _room_limits())
    after = read()
    if (after is not None and after < ROOM_WANTED
            and _at_home(_fresh_safe_position(client, require_grounded=True), anchor)):
        bank_spent_gear_at_home(client, state, anchor)
        after = read()
        if after is not None and after < ROOM_WANTED:
            from .mining_compaction import compact_home_stacks

            # A partial cobblestone deposit can leave two stacks totaling 64.
            if compact_home_stacks(client, anchor, ROOM_WANTED):
                after = read()
    from .home_capacity import expand_if_needed

    expanded = False
    if after is not None and _overflow_chest(state) == previous_chest:
        expanded = expand_if_needed(client, state, anchor, ROOM_WANTED)
        if expanded:
            after = read()
    reason = "primary_reported_ready" if ready else "away_or_unsafe"
    if expanded:
        reason = "shelf_attempted"
    if (not expanded and not ready and after is not None and after < ROOM_WANTED
            and _at_home(_fresh_safe_position(client, require_grounded=True), anchor)):
        raw = client.transport.dispatch("get_inventory", {})
        after = observed_free_slots(raw)
        if after is not None and after < ROOM_WANTED:
            reason = _try_pack_overflow(client, state, anchor, raw, after, previous_chest)
            after = read()
    if after is None:
        emit_diagnostic("pack_space", free_before=before, free_after=None, required=ROOM_WANTED,
                        outcome="cleanup_unverified")
        return False, "pack space after cleanup unverified", 0, 0
    # Measure retry delay from completion, even for a long chest visit.
    record["room_retry"] = (time.time() if now is None else now) + (60 if after > before else 300)
    emit_diagnostic("pack_space", free_before=before, free_after=after, required=ROOM_WANTED,
                    outcome="cleanup_progress" if after > before else "cleanup_stalled_" + reason)
    detail = f"free pack slots {before}->{after}, target {ROOM_WANTED}"
    if after <= before:
        detail += f" ({reason})"
    return after > before, detail, ROOM_WANTED - before, max(0, ROOM_WANTED - after)


def prepare_departure(client, state):
    """Require ten actually empty slots, including after any home cleanup."""
    from ..common.path_lighting import INTERRUPTS
    from ..inventory_evidence import observed_free_slots
    from ..observability import emit_diagnostic
    from .iron_stockpile import ROOM_WANTED

    before = after = None
    try:
        before = after = observed_free_slots(client.transport.dispatch("get_inventory", {}))
        if (before is not None and before < ROOM_WANTED
                and time.time() >= float(_record(state).get("room_retry") or 0)):
            make_pack_space(client, state)
            after = observed_free_slots(client.transport.dispatch("get_inventory", {}))
    except INTERRUPTS:
        raise
    except Exception as exc:
        emit_diagnostic("pack_space", outcome="departure_unverified", reason=type(exc).__name__)
        return False
    ready = after is not None and after >= ROOM_WANTED
    emit_diagnostic("pack_space", outcome="departure_ready" if ready else "departure_deferred",
                    free_before=before, free_after=after, required=ROOM_WANTED)
    return ready
