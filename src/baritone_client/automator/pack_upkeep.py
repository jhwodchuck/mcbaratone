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
Junk with no use (dirt, the decorative stones, netherrack) is not listed: it
needs disposal, not a chest slot.
"""

from __future__ import annotations

import math
import time
from typing import Any, Dict, Mapping, Optional, Tuple

CARROT = "minecraft:carrot"
#: Most an item may be carried before the surplus is banked at home.
CARRY_LIMITS: Mapping[str, int] = {
    CARROT: 64,  # the iron prep's STORAGE_FOOD_RESERVE
    "minecraft:potato": 64,
    "minecraft:beetroot": 64,
    "minecraft:wheat": 64,
    "minecraft:bread": 64,  # twice the prepared-food target of 32
    "minecraft:cobblestone": 64,  # the iron prep's retain floor
}
#: Least carried while home storage holds more; topped up to the limit.
CARRY_MINIMUMS: Mapping[str, int] = {CARROT: 32}
#: Bank only a full stack over the limit: a top-up shift-clicks whole stacks,
#: and a pack one stack over must not send the next tidy straight back.
STACK = 64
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
            or float(_record(state).get("next_attempt", 0) or 0) > current):
        return None
    anchor = _home(state)
    if anchor is None or not _at_home(signals.position, anchor):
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
    "run_pack_upkeep", "select_pack_opportunity", "under_minimum",
]
