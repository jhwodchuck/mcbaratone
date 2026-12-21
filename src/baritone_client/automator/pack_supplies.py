"""Source one overflow chest without using the field repair reserve."""

from collections import Counter

from ..common.container_transfer import withdraw_bounded_items
from ..common.food_workstation import _fresh_safe_position
from ..common.home_surface import bind_home_surface
from ..common.inventory import craft
from ..common.resources import LOG_TO_PLANKS, PLANK_ITEMS
from ..common.storage_safety import MAX_STORAGE_TOUR_VERTICAL
from ..inventory_evidence import observed_free_slots, unwrap_inventory
from ..observability import emit_diagnostic
from .charcoal_wood import gather_charcoal_logs
from .pack_upkeep import _at_home

CHEST = "minecraft:chest"
PLANK_TARGET = 12  # eight for capacity plus four for field repairs


def _pack(client):
    raw = client.transport.dispatch("get_inventory", {})
    free = observed_free_slots(raw)
    if free is None:
        raise ValueError("unverified_overflow_pack")
    plain = Counter()
    for row in unwrap_inventory(raw)["inventory"]:
        item = row["id"]
        if item == CHEST or item in PLANK_ITEMS or item in LOG_TO_PLANKS:
            if row.get("plain_for_feed") is not True:
                raise ValueError("custom_overflow_material")
            plain[item] += row["count"]
    return plain, free


def _near(client, anchor):
    here = _fresh_safe_position(client, require_grounded=True)
    return _at_home(here, anchor) and abs(here[1] - anchor[1]) <= MAX_STORAGE_TOUR_VERTICAL


def supply_capacity(client, state, anchor, *, managed_only=False):
    """Take one small managed withdrawal or harvest one trunk in daylight."""
    from .machine_materials import _sources
    from ..common.container_reads import observe_access
    from ..common.chest_pairs import chest_partner

    if not getattr(state, "checkpoint_dir", None) or not _near(client, anchor):
        return False
    plain, free = _pack(client)
    if plain[CHEST]:
        return True
    if not free:
        return False
    stock = _sources(state, anchor)
    missing = PLANK_TARGET - sum(plain[item] for item in PLANK_ITEMS)
    logs = (missing + 3) // 4
    options = [(CHEST, 1)]
    if free >= 2:
        options += [(item, missing) for item in PLANK_ITEMS]
    if free >= 3 and sum(plain[item] for item in LOG_TO_PLANKS) < logs:
        options += [(item, logs) for item in LOG_TO_PLANKS]
    for item, amount in options:
        count, pos = stock.get(item, (0, None))
        if amount <= 0 or count < amount or abs(pos[1] - anchor[1]) > MAX_STORAGE_TOUR_VERTICAL:
            continue
        for attempt in range(2):
            with observe_access() as evidence:
                moved = withdraw_bounded_items(client, pos, [item], target_total=plain[item] + amount,
                                               open_attempts=1, allow_recovery_access=False, require_plain_feed=True)
            current, free = _pack(client)
            if (attempt or moved != -1 or evidence != [(pos, "approach_refused")] or current != plain
                    or getattr(client, "_storage_survival_abort", False)
                    or getattr(client, "_last_navigation_survival_abort", False)
                    or not _near(client, anchor)):
                break
            # Replan from a different inventory only before any chest interaction.
            skip = {pos, chest_partner(client, pos)}
            stock = _sources(state, anchor, exclude=skip)
            alternate = next(((other, place) for other, n in options if n == amount
                              and (other == item or (item in PLANK_ITEMS and other in PLANK_ITEMS))
                              for total, place in [stock.get(other, (0, None))]
                              if total >= amount and place not in skip
                              and abs(place[1] - anchor[1]) <= MAX_STORAGE_TOUR_VERTICAL), None)
            if not alternate:
                break
            item, pos = alternate
            emit_diagnostic("pack_space", outcome="alternate_supply", item=item, requested=amount)
        ok = moved == amount and current[item] == plain[item] + amount
        emit_diagnostic("pack_space", outcome="supply_verified" if ok else "supply_unverified",
                        item=item, requested=amount, free_after=free)
        if not ok or not _near(client, anchor):
            return False
        if item == CHEST:
            return True
        plain = current
        break
    else:
        if sum(plain[item] for item in LOG_TO_PLANKS) < logs:
            if managed_only or free < 3:
                return False
            bind_home_surface(client, state)
            gather_charcoal_logs(client, state, logs, anchor)
            plain, free = _pack(client)
    for log, plank in LOG_TO_PLANKS.items():
        missing = PLANK_TARGET - sum(plain[item] for item in PLANK_ITEMS)
        if missing <= 0:
            break
        if plain[log]:
            if free < 2 or not _near(client, anchor):
                return False
            amount = min((missing + 3) // 4, plain[log]) * 4
            if not craft(client, plank, amount):
                return False
            current, free = _pack(client)
            if current[plank] != plain[plank] + amount:
                return False
            plain = current
    return free > 0 and sum(plain[item] for item in PLANK_ITEMS) >= PLANK_TARGET and _near(client, anchor)
