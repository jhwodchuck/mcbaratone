"""Keep a durable bow and a quiver of arrows from home storage.

Ranged defence (``common.ranged_defense``) only shoots with a bow and arrows
carried. Live A1 2026-12-13 carried 16 arrows and no bow. Its home chests held
three bows with 3-16 uses left, 20 string, 18 flint and 4 feathers. That is
enough for a fresh bow and sixteen more arrows, but nothing ever asked for
them. This job fetches the materials and crafts the kit at home, and only for
a fully armoured bot: shooting is never offered without full armour.
"""

from __future__ import annotations

from math import hypot
from typing import Any, Optional, Tuple

from ..common.combat_loadout import BOW_RESERVE_USES, choose_combat_bow
from .local_opportunity import LocalOpportunity, OpportunityKind

BOW = "minecraft:bow"
ARROW = "minecraft:arrow"
STRING = "minecraft:string"
FEATHER = "minecraft:feather"
FLINT = "minecraft:flint"
STICK = "minecraft:stick"
SCORE = 165
#: A bow nearer breaking than this is replaced before it fails mid-fight.
BOW_MIN_USES = BOW_RESERVE_USES
#: Restock below this many arrows, by up to ``ARROW_BATCHES`` crafts of four.
ARROW_MIN = 16
ARROW_BATCHES = 4
BANK_RADIUS = 96.0
BANK_VERTICAL = 16.0


def _entries(client: Any) -> list:
    from .weapon_upkeep import _entries as entries

    return entries(client)


def _carried(client: Any, item_id: str) -> int:
    return sum(int(i.get("count", 0) or 0) for i in _entries(client) if i.get("id") == item_id)


def has_durable_bow(client: Any) -> bool:
    return choose_combat_bow(_entries(client), durable=True) is not None


def _needs_bow(client: Any) -> bool:
    from .weapon_upkeep import observed_entries

    entries = observed_entries(client)
    if entries is None:
        return False
    if any(entry.get("id") == BOW and "max_damage" not in entry and "damage" not in entry
           for entry in entries):
        return False  # Legacy inventory cannot prove a carried bow needs replacement.
    return choose_combat_bow(entries, durable=True) is None


def banked(client: Any, state: Any, item_id: str) -> int:
    """Count of ``item_id`` catalogued in storage around home."""
    from ..common.storage_catalog import catalog_for
    from .armor_recovery import _home

    anchor = _home(state)
    if anchor is None:
        return 0
    try:
        rows = catalog_for(client, state).find_item(item_id)
    except Exception:
        return 0
    return sum(
        int(row.get("count", 0) or 0) for row in rows
        if "overworld" in str(row.get("dimension", "overworld"))
        and hypot(row["x"] - anchor[0], row["z"] - anchor[2]) <= BANK_RADIUS
        and abs(row["y"] - anchor[1]) <= BANK_VERTICAL
    )


def kit_needs(client: Any, state: Any, *, arrow_min=ARROW_MIN) -> Tuple[bool, bool]:
    """(craft a bow, craft arrows), each only when its materials exist."""
    bow = _needs_bow(client) and _carried(client, STRING) + banked(client, state, STRING) >= 3
    arrows = _carried(client, ARROW) < arrow_min and all(
        _carried(client, item) + banked(client, state, item) >= 1 for item in (FEATHER, FLINT)
    )
    return bow, arrows


def select_bow_kit(client: Any, state: Any, signals: Any, cooldown_ready: bool) -> Optional[LocalOpportunity]:
    from .armor_recovery import _home
    from .armor_upkeep import TARGET_ARMOR_PIECES, equipped_pieces

    if not cooldown_ready or _home(state) is None or not signals.safe_for_local_work:
        return None
    if equipped_pieces(client) < TARGET_ARMOR_PIECES:
        return None
    bow, arrows = kit_needs(client, state)
    if not (bow or arrows):
        return None
    wants = " and ".join(name for name, need in (("a bow", bow), ("arrows", arrows)) if need)
    return LocalOpportunity(OpportunityKind.BOW_KIT, SCORE, f"craft {wants} from home storage",
                            target_item=BOW if bow else ARROW)


def _withdraw(client: Any, state: Any, anchor, item_id: str, wanted: int) -> None:
    from ..common.home_respawn import withdraw_from_home_containers

    if _carried(client, item_id) < wanted:
        withdraw_from_home_containers(client, state, item_id, wanted, origin=anchor,
                                      radius=BANK_RADIUS, max_vertical=BANK_VERTICAL, recovery=True)


def _craft(client: Any, item_id: str, count: int) -> bool:
    from ..common.inventory import craft
    from ..common.tasks import PlayerDeathDetected, SurvivalRecoveryRequired

    try:
        return bool(craft(client, item_id, count))
    except (PlayerDeathDetected, SurvivalRecoveryRequired):
        raise
    except Exception:
        return False


def _ensure_sticks(client: Any, state: Any, anchor, needed: int) -> None:
    """Craft sticks from carried planks, fetching planks from home if none."""
    from ..common.resources import PLANK_ITEMS

    for _ in range(3):
        if _carried(client, STICK) >= needed:
            return
        if sum(_carried(client, plank) for plank in PLANK_ITEMS) < 2:
            for plank in PLANK_ITEMS:
                _withdraw(client, state, anchor, plank, 2)
                if _carried(client, plank) >= 2:
                    break
        if not _craft(client, STICK, 4):
            return


def _score(client: Any) -> int:
    return _carried(client, ARROW) + (100 if has_durable_bow(client) else 0)


def run_bow_kit(client: Any, state: Any, *, expedition=False) -> Tuple[bool, str, int, int]:
    """Fetch materials at home and craft; success needs the kit to improve."""
    from . import iron_stockpile as mine
    from .armor_recovery import _home

    anchor = _home(state)
    before = _score(client)
    if anchor is None:
        return False, "bow kit: home unknown", before, before
    if not mine._near(client, anchor, mine.HOME_RANGE) and not mine._walk_home(client, anchor):
        return False, "bow kit: could not get home", before, before
    target = 32 if expedition else ARROW_MIN
    bow, arrows = kit_needs(client, state, arrow_min=target)
    quiver = _carried(client, ARROW)
    batches = (target - quiver + 3) // 4 if expedition else ARROW_BATCHES
    _ensure_sticks(client, state, anchor, (3 if bow else 0) + (batches if arrows else 0))
    made = []
    if bow:
        _withdraw(client, state, anchor, STRING, 3)
        if (_carried(client, STRING) >= 3 and _needs_bow(client)
                and _craft(client, BOW, 1) and has_durable_bow(client)):
            made.append("bow")
    if arrows:
        _withdraw(client, state, anchor, FEATHER, batches)
        _withdraw(client, state, anchor, FLINT, batches)
        for _ in range(batches):
            count = _carried(client, ARROW)
            if min(_carried(client, FEATHER), _carried(client, FLINT), _carried(client, STICK)) < 1:
                break
            if not _craft(client, ARROW, 4) or _carried(client, ARROW) <= count:
                break
        if _carried(client, ARROW) > quiver:
            made.append(f"{_carried(client, ARROW)} arrows")
    after = _score(client)
    if after > before:
        return True, f"bow kit: now carrying {', '.join(made)}", before, after
    return False, "bow kit: crafting did not improve the bow or arrows", before, after


__all__ = ["BOW_MIN_USES", "ARROW_MIN", "kit_needs", "run_bow_kit", "select_bow_kit"]
