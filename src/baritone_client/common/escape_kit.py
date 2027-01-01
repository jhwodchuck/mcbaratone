"""Verify mine escape reserves from live pack slots before leaving home."""

from collections import Counter
from math import ceil, floor

from ..inventory_evidence import observed_free_slots
from ..observability import emit_diagnostic
from . import crafting_grid, crafting_workstation, inventory, pearl_ascent, pearl_recovery, pearl_shelter
from .container_transfer import withdraw_bounded_items
from .food_supply import _base_anchor
from .food_workstation import _fresh_safe_position
from .path_lighting import INTERRUPTS, _read
from .pearl_ascent import COBBLE, STICK, STONE, TABLE
from .resources import LOG_TO_PLANKS, PICKAXE_MAX_DAMAGE, PLANK_ITEMS
from .tunnel_miner import IRON_TIER_PICKAXES, MINING_PICKAXES, PICKAXE_RETURN_RESERVE

BLOCKS = 32
HANDLES = 4
BOARDS = 4
SPARE_USES = 96


def _snapshot(client, gold=False):
    data = _read(client, "get_inventory")
    free = observed_free_slots(data)
    if free is None:
        raise ValueError("unverified_pack")
    uses = []
    counts = Counter()
    for row in data["inventory"]:
        item = row["id"]
        if item in MINING_PICKAXES:
            damage, maximum = row.get("damage"), row.get("max_damage")
            if (type(damage) is not int or type(maximum) is not int or row["count"] != 1
                    or maximum != PICKAXE_MAX_DAMAGE[item] or not 0 <= damage <= maximum):
                raise ValueError("unverified_pick")
            uses.append((maximum - damage, item))
        elif row.get("plain_for_crafting") is True and row["count"] <= 64:
            counts[item] += row["count"]
    counts["planks"] = sum(counts[item] for item in PLANK_ITEMS)
    counts["logs"] = sum(counts[item] for item in LOG_TO_PLANKS)
    counts["free"] = free
    counts["picks"] = min(2, sum(n > PICKAXE_RETURN_RESERVE for n, _ in uses))
    counts["best_pick_uses"] = max((n for n, _ in uses), default=0)
    if counts["best_pick_uses"] < SPARE_USES:
        counts["picks"] = min(counts["picks"], 1)
    if gold:
        capable = [i for i, (n, item) in enumerate(uses)
                   if item in IRON_TIER_PICKAXES and n > PICKAXE_RETURN_RESERVE]
        if not capable:
            raise ValueError("no_gold_tool")
        if not any(i != j and n >= SPARE_USES for i in capable for j, (n, _) in enumerate(uses)):
            counts["picks"] = 1
    return counts


def _report(pack, reason=None):
    requirements = {"picks": 2, STICK: HANDLES, "planks": BOARDS, COBBLE: BLOCKS, TABLE: 1}
    missing = {item: n - pack[item] for item, n in requirements.items() if pack[item] < n}
    emit_diagnostic("escape_kit", reason=reason or ("short" if missing else "ready"),
                    missing=missing, free=pack["free"], picks=pack["picks"],
                    best_pick_uses=pack["best_pick_uses"])
    return reason is None and not missing


def ready(client, *, gold=False):
    """Read-only departure check. Require a spare with a full ascent budget."""
    try:
        return _report(_snapshot(client, gold))
    except INTERRUPTS:
        raise
    except Exception as exc:
        emit_diagnostic("escape_kit", reason="unverified", error=type(exc).__name__)
        return False


def _home(client, anchor):
    from ..automator.pack_upkeep import _at_home

    here = _fresh_safe_position(client, require_grounded=True)
    return (anchor is not None and not pearl_recovery._pending(client) and _at_home(here, anchor)
            and pearl_shelter._safe(client, tuple(map(floor, here))))


def _fetch(client, state, anchor, items, target):
    """Only one managed home source per material. Verify the transfer before continuing."""
    from .storage_reconcile import home_sources

    for pos in home_sources(client, state, items, anchor):
        if not _home(client, anchor):
            return False
        snapshot = _snapshot(client)
        before = sum(snapshot[i] for i in items)
        moved = withdraw_bounded_items(client, pos, items, target_total=target, open_attempts=1,
                                       allow_recovery_access=False, require_plain_feed=True)
        after = _snapshot(client)
        return (not getattr(client, "_storage_survival_abort", False)
                and moved >= 0 and sum(after[i] for i in items) == before + moved)
    return True


def _pick(client):
    try:
        return (crafting_workstation.reuse_table(client) is True
                and crafting_grid.craft_catalog_recipe(client, STONE))
    finally:
        inventory._safe_close_screen(client, "escape kit")


def _stored_pick(client, state, anchor, pack):
    """Prefer one usable plain tool over consuming the last crafting stock."""
    from ..automator.gear_recycling import _plain, take_home_gear
    from .storage_reconcile import home_sources

    if not getattr(state, "checkpoint_dir", None):
        return pack
    minimum = PICKAXE_RETURN_RESERVE + 1 if pack["best_pick_uses"] >= SPARE_USES else SPARE_USES

    def choose(stored, _carried):
        picks = [s for s in stored if s["id"] == STONE and _plain(s)
                 and s["max_damage"] - s["damage"] >= minimum]
        return [min(picks, key=lambda s: s["damage"])] if picks else None

    limit = PICKAXE_MAX_DAMAGE[STONE] - minimum
    for pos in home_sources(client, state, [STONE], anchor, max_damage_taken=limit):
        if not _home(client, anchor):
            raise ValueError("unsafe_pick_transfer")
        moved = take_home_gear(client, state, anchor, pos, choose)
        after = _snapshot(client)
        if after["picks"] != pack["picks"] + int(moved) or not _home(client, anchor):
            raise ValueError("unverified_pick_transfer")
        emit_diagnostic("escape_pick_storage", moved=moved, minimum_uses=minimum, picks=after["picks"])
        return after
    return pack


def _restock(client, state, pack, gold=False):
    from ..automator.charcoal_wood import gather_charcoal_logs

    anchor = _base_anchor(state)
    if not _home(client, anchor):
        return _report(pack, "unsafe_or_away")
    if not gold and pack["picks"] == 1:
        pack = _stored_pick(client, state, anchor, pack)
    missing = 2 - pack["picks"]
    stone = BLOCKS + missing * 3
    batches = max(0, ceil((HANDLES + 2 * missing - pack[STICK]) / 4))
    boards = BOARDS + 2 * batches + (0 if pack[TABLE] else 4)
    if pack[COBBLE] < stone:
        if not _fetch(client, state, anchor, [COBBLE], stone):
            return _report(pack, "stone_transfer_unverified")
        pack = _snapshot(client, gold)
        if pack[COBBLE] < stone and (missing or gold or pack[COBBLE] < BLOCKS - 8):
            return _report(pack, "insufficient_stone")
    if pack["planks"] + 4 * pack["logs"] < boards:
        if not _fetch(client, state, anchor, PLANK_ITEMS, boards):
            return _report(pack, "plank_transfer_unverified")
        pack = _snapshot(client, gold)
        logs = ceil((boards - pack["planks"]) / 4)
        if logs > pack["logs"]:
            if not _fetch(client, state, anchor, tuple(LOG_TO_PLANKS), logs):
                return _report(pack, "log_transfer_unverified")
            pack = _snapshot(client, gold)
        wanted = ceil((boards - pack["planks"]) / 4) - pack["logs"]
        if wanted > 0 and _home(client, anchor):
            gather_charcoal_logs(client, state, wanted, anchor)
            pack = _snapshot(client, gold)

    # One pass, at most three log crafts, two stick batches, a table and two picks.
    for _ in range(8):
        if not pack["free"] or not _home(client, anchor):
            return _report(pack, "full_or_unsafe")
        if pack["planks"] < boards:
            log = next((item for item in LOG_TO_PLANKS if pack[item]), None)
            if not log:
                return _report(pack, "insufficient_wood")
            item, amount = LOG_TO_PLANKS[log], 4
            made = crafting_grid.craft_planks(client, item)
        elif batches:
            item, amount = STICK, 4
            made = pearl_ascent._craft_recovery_sticks(client, pack)
            batches -= 1
            boards -= 2
        elif not pack[TABLE]:
            item, amount = TABLE, 1
            made = crafting_grid.craft_table(client)
            boards -= 4
        elif pack["picks"] < 2:
            item, amount = "picks", 1
            made = _pick(client)
        else:
            break
        after = _snapshot(client, gold)
        if not made or after[item] != pack[item] + amount:
            return _report(after, "unverified_" + item.split(":")[-1])
        pack = after
    if pack[COBBLE] < BLOCKS and not gold:
        from .entrance_stone import replenish

        returned = replenish(client, state, anchor)
        pack = _snapshot(client)
        if not returned:
            return _report(pack, "entrance_resupply_deferred")
    return _report(pack) if _home(client, anchor) else _report(pack, "unsafe_or_away")


def prepare(client, state, *, gold=False):
    """Try bounded home resupply. Only the shallow saved entrance can supply a small stone deficit."""
    try:
        pack = _snapshot(client, gold)
        if _report(pack):
            return True
        if pack["free"] < 3:
            return _report(pack, "pack_full")
        return _restock(client, state, pack, gold)
    except INTERRUPTS:
        raise
    except Exception as exc:
        emit_diagnostic("escape_kit", reason="unverified", error=type(exc).__name__)
        return False
