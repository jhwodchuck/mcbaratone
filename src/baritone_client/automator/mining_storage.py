"""Bounded, non-destructive home capacity for a mining expedition."""

import math

from ..common.home_surface import bind_home_surface, protect_home_route


AIR = {"minecraft:air", "minecraft:cave_air"}


def _block(client, cell):
    data = client.transport.dispatch("get_block", dict(zip(("x", "y", "z"), cell)))
    while isinstance(data, dict):
        if (data.get("loaded") is False or data.get("success") is False or data.get("error")
                or str(data.get("status", "")).lower() in {"error", "failed", "failure"}):
            raise ValueError("mining storage block read failed")
        if "data" not in data:
            return data.get("id", "")
        data = data["data"]
    raise ValueError("mining storage block read is unavailable")


def _at_home(client, anchor):
    from ..common.food_workstation import _fresh_safe_position
    from ..common.combat import scan_for_threats

    position = _fresh_safe_position(client, require_grounded=True)
    if position is None or math.dist(position, anchor) > 4 or abs(position[1] - anchor[1]) > 1:
        return False
    live = client.transport.dispatch("get_state", {})
    return (live.get("is_dead") is False and live.get("is_pathing") is False
            and live.get("dimension") == "minecraft:overworld" and live.get("game_mode") == "survival"
            and live.get("is_on_ground") is True and float(live.get("health", 0)) >= 18
            and int(live.get("food_level", 0)) >= 14
            and not scan_for_threats(client, radius=8, raise_on_error=True, player_state=live))


def _house_cells(state, anchor):
    """Bounded wall storage, keeping the doorway and its interior aisle clear."""
    house = state.custom_data.get("structures", {}).get("starter_house", {})
    origin = house.get("origin")
    if not isinstance(origin, (list, tuple)) or len(origin) != 3:
        return []
    if not all(type(v) is int for v in origin):
        return []
    ox, oy, oz = map(int, origin)
    excluded = {tuple(v) for v in house.values() if isinstance(v, (list, tuple)) and len(v) == 3}
    corners = ((5, 1), (5, 5), (1, 5), (1, 1))
    edges = tuple((dx, dz) for dx in range(1, 6) for dz in range(1, 6)
                  if (dx in (1, 5) or dz in (1, 5)) and dx != 3)
    cells = []
    for dx, dz in dict.fromkeys(corners + edges):
        cell = (ox + dx, oy + 1, oz + dz)
        if cell in excluded or math.dist(cell, anchor) > 4.5:
            continue
        if dx in (1, 5):
            wall = (ox + (6 if dx == 5 else 0), oy + 1, oz + dz)
        else:
            wall = (ox + dx, oy + 1, oz + (6 if dz == 5 else 0))
        cells.append((cell, wall))
    return cells


def _isolated(client, cell):
    """A fallback chest must have its own inventory and reachable floor."""
    from ..common.container_reads import _safe_stand

    x, y, z = cell
    adjacent = ((x + 1, y, z), (x - 1, y, z), (x, y, z - 1), (x, y, z + 1))
    return (all(_block(client, p) not in {"minecraft:chest", "minecraft:void_air", ""} for p in adjacent)
            and any(_safe_stand(client, p) for p in adjacent))


def _spot(client, state, anchor, *, reserved=(), isolated=False):
    from ..common.base import _ALL_PLANKS

    house_blocks = {"minecraft:cobblestone", "minecraft:stone", "minecraft:polished_andesite"} | set(_ALL_PLANKS)
    for cell, wall in _house_cells(state, anchor):
        if cell in reserved:
            continue
        if (_block(client, cell) in AIR
                and _block(client, (cell[0], cell[1] + 1, cell[2])) in AIR
                and _block(client, (cell[0], cell[1] - 1, cell[2])) in house_blocks
                and _block(client, wall) in house_blocks
                and (not isolated or _isolated(client, cell))):
            return cell
    return None


def _local_chests(client, state, anchor, saved):
    """A checkpoint is a hint; observe each nearby chest before reusing it."""
    candidates = []
    if (isinstance(saved, (list, tuple)) and len(saved) == 3
            and all(type(value) is int for value in saved)
            and math.dist(saved, anchor) <= 4.5):
        candidates.append(tuple(saved))
    candidates.extend(cell for cell, _wall in _house_cells(state, anchor))
    return [cell for cell in dict.fromkeys(candidates) if _block(client, cell) == "minecraft:chest"]


def _full(client, chest):
    """Only a complete freshly opened chest snapshot can justify expansion."""
    from ..common.chest_pairs import complete_screen
    from ..common.container_reads import open_verified_container
    from ..common.harness_ops import close_container

    raw = open_verified_container(client, chest, attempts=1, allow_recovery_access=False)
    if raw is None:
        return False
    try:
        data = complete_screen(raw)
        if type(data.get("sync_id")) is not int or data["sync_id"] <= 0 or "total_slots" not in data:
            return False
        return all(s["count"] > 0 for s in data["slots"] if s["slot"] < data["total_slots"] - 36)
    except ValueError:
        return False
    finally:
        close_container(client)


def _capacity_proven(client, catalog, full, saved):
    """Count only independent, managed single chests actually opened as full."""
    from ..common.chest_pairs import _block as chest_state
    from .spent_gear import reserved_home_cells

    if saved is not None and tuple(saved) not in full:
        return False
    managed = {(row["x"], row["y"], row["z"]) for row in catalog.list_containers()
               if row.get("dimension") == "minecraft:overworld"
               and row.get("container_type") == "minecraft:chest"
               and row.get("purpose") in {"general_storage", "checkpointed_storage", "mining_overflow"}
               and row.get("status") not in ("missing", "legacy_empty")}
    allowed = (full & managed) - reserved_home_cells(catalog)
    return sum(chest_state(client, p)[:2] == ("minecraft:chest", "single") for p in allowed) >= 2


def _lost(client, catalog, chest):
    """Whether a chest that once was opened and scanned is now verifiably gone.

    A placement that never showed its contents may have been refused by the
    server, so its absence must not authorize another one.
    """
    return _block(client, chest) in AIR and catalog.lost_after_scan(chest, dimension="minecraft:overworld")


@protect_home_route(surface_work=True, safe_movement=True)
def _bank(client, state, x, y, z, required, items, retains):
    from ..core.exceptions import CommandError
    from ..common.chest_pairs import chest_partner
    from ..common.container_reads import observe_access
    from ..common.harness_ops import place_block_exact
    from ..common.inventory import count_item, craft, deposit_excess_to_chest, get_inventory, drop_items
    from ..common.resources import LOG_TO_PLANKS, PLANK_ITEMS
    from ..common.storage_catalog import catalog_for
    from ..common.tunnel_miner import free_slots, DIGGING_JUNK
    from .charcoal_wood import gather_charcoal_logs
    from .spent_gear import reserved_home_cells

    anchor = (x, y, z)
    record = state.custom_data.setdefault("mining_storage", {})
    reserved = reserved_home_cells(catalog_for(client, state))
    may_expand = True
    observed_full = set()
    full = set()
    refused = []
    for chest in _local_chests(client, state, anchor, record.get("chest")):
        if chest in reserved or chest in observed_full:
            continue  # Protected storage is outside the usable capacity pool.
        if not _at_home(client, anchor):
            return False
        try:
            with observe_access() as access:
                deposited = deposit_excess_to_chest(client, chest, deposit_items=items, retain_counts=retains, state=state)
        except CommandError as exc:
            print(f"IRON PREPARATION: local chest interaction rejected ({exc})")
            may_expand = False
            continue
        if deposited < 0:
            if (getattr(client, "_storage_survival_abort", False)
                    or getattr(client, "_last_navigation_survival_abort", False)):
                return False
            if access == [(chest, "approach_refused")]:
                refused.append(chest)
            else:
                may_expand = False
            continue  # Never reopen a refused chest for gear or a fullness check.
        if free_slots(client) < required and _at_home(client, anchor):
            from .spent_gear import bank_spent_gear

            try:
                bank_spent_gear(client, chest, state=state)  # worn tools no bank list names
            except CommandError as exc:
                print(f"IRON PREPARATION: spent-gear interaction rejected ({exc})")
                may_expand = False
                continue
        if free_slots(client) >= required:
            return True
        if not _at_home(client, anchor):
            return False
        # Reuse another observed chest after an inaccessible target, but an
        # uncertain interaction must never justify building more capacity.
        if not _full(client, chest):
            may_expand = False
        else:
            # Only reciprocal live states identify a second access point
            # to the exact inventory just observed as full.
            observed_full.add(chest_partner(client, chest))
            full.add(chest)
    if not may_expand:
        return False
    pending = record.get("pending_full")
    # Live A1 2026-12-30: a creeper destroyed both home chests, and waiting for
    # the lost one to be full would have refused every new chest from then on.
    if (pending is not None and tuple(pending) not in full
            and not _lost(client, catalog_for(client, state), tuple(pending))):
        return False
    record.pop("pending_full", None)
    if refused:
        from ..observability import emit_diagnostic

        catalog, saved = catalog_for(client, state), record.get("chest")
        if saved is not None and _lost(client, catalog, tuple(saved)):
            saved = None  # A lost landmark can never be observed full again.
        proven = (len(refused) == 1 and _at_home(client, anchor)
                  and _capacity_proven(client, catalog, full, saved))
        emit_diagnostic("pack_space", outcome="capacity_verified" if proven else "capacity_deferred",
                        refused=refused, full=sorted(full))
        if not proven:
            return False
    chest = None  # Retain the old checkpoint landmark until new placement is verified.
    if chest is None:
        chest = _spot(client, state, anchor, reserved=reserved, isolated=bool(refused))
        if chest is None:
            return False
        if count_item(client, "minecraft:chest") < 1:
            if sum(count_item(client, p) for p in PLANK_ITEMS) < 8:
                if free_slots(client) < 1:
                    drop_items(client, sorted(DIGGING_JUNK), max_stacks=2,
                               retain_counts={"minecraft:cobblestone": 64})
                    if free_slots(client) < 1 or not _at_home(client, anchor):
                        return False
                if sum(count_item(client, log) for log in LOG_TO_PLANKS) < 2:
                    gather_charcoal_logs(client, state, 2, anchor)
                if not _at_home(client, anchor):
                    return False
                for log, plank in LOG_TO_PLANKS.items():
                    missing = 8 - sum(count_item(client, p) for p in PLANK_ITEMS)
                    if missing > 0 and count_item(client, log) > 0:
                        craft(client, plank, min(missing, count_item(client, log) * 4))
            if sum(count_item(client, p) for p in PLANK_ITEMS) < 8:
                return False
            craft(client, "minecraft:chest", 1)
        if count_item(client, "minecraft:chest") < 1:
            return False
        if not _at_home(client, anchor):
            from ..common.food_workstation import _fresh_safe_position
            from ..common.food_return import _return
            from ..common.harness_ops import close_container

            # Crafting can approach a workstation on another house level.
            # Return before placement, then require the original home margins.
            close_container(client)
            position = _fresh_safe_position(client, require_grounded=True)
            if (position is None or math.dist(position, anchor) > 32
                    or abs(position[1] - anchor[1]) > 8):
                return False
            _return(client, *anchor, state)
            if not _at_home(client, anchor):
                return False
        # Recheck the target after gathering/crafting; never clear an obstruction.
        reserved = reserved_home_cells(catalog_for(client, state))
        if _spot(client, state, anchor, reserved=reserved, isolated=bool(refused)) != chest:
            return False
        place_block_exact(client, *chest, "minecraft:chest", allow_break=False)
        if _block(client, chest) != "minecraft:chest":
            return False
        record["chest"] = list(chest)
        if refused:
            record["pending_full"] = list(chest)
        catalog_for(client, state).register_container(chest, dimension="minecraft:overworld", purpose="mining_overflow")
        writer = getattr(state, "save_checkpoint", None)
        if callable(writer):
            writer(get_inventory(client))
    if not _at_home(client, anchor):
        return False
    deposited = deposit_excess_to_chest(client, chest, deposit_items=items, retain_counts=retains, state=state)
    if deposited < 0:
        return False  # Do not reopen a refused chest for a second action.
    if free_slots(client) < required and _at_home(client, anchor):
        # The ordinary deposit deliberately excludes tools. Offer this newly
        # verified capacity to the same wear-aware path as existing chests.
        from .spent_gear import bank_spent_gear

        bank_spent_gear(client, chest, state=state)
    return free_slots(client) >= required


@protect_home_route(surface_work=True, safe_movement=True)
def _craft_chest(client, state, x, y, z):
    from ..common.inventory import count_item, craft

    if count_item(client, "minecraft:chest") > 0:
        return True  # a stored one was fetched instead of planks
    if not _at_home(client, (x, y, z)):
        return False
    craft(client, "minecraft:chest", 1)
    return count_item(client, "minecraft:chest") > 0


def _return_to_anchor(client, state, anchor):
    if _at_home(client, anchor):
        return True
    from ..common.food_workstation import _fresh_safe_position
    from ..common.food_return import _return

    position = _fresh_safe_position(client, require_grounded=True)
    if (position is None or math.dist(position, anchor) > 32
            or abs(position[1] - anchor[1]) > 2):
        return False
    _return(client, *anchor, state)
    return _at_home(client, anchor)


def return_to_anchor(client, state, anchor):
    """Stand at the home anchor, or report that it was not reached."""
    from ..common.tasks import PlayerDeathDetected, SurvivalRecoveryRequired

    bind_home_surface(client, state)
    try:
        return _return_to_anchor(client, state, anchor)
    except (PlayerDeathDetected, SurvivalRecoveryRequired):
        raise
    except Exception as exc:
        print(f"IRON PREPARATION: return to the home anchor deferred ({exc})")
        return False


def craft_overflow_chest(client, state, anchor):
    """Craft the chest ahead of the deposit; ``_bank`` retries when this fails."""
    from ..common.tasks import PlayerDeathDetected, SurvivalRecoveryRequired

    bind_home_surface(client, state)
    try:
        return _craft_chest(client, state, *anchor)
    except (PlayerDeathDetected, SurvivalRecoveryRequired):
        raise
    except Exception as exc:
        print(f"IRON PREPARATION: overflow chest deferred ({exc})")
        return False


def bank_mining_overflow(client, state, anchor, required, items, retains):
    """Reuse capacity or add one verified home chest, then prove free slots."""
    from ..common.tasks import PlayerDeathDetected, SurvivalRecoveryRequired

    bind_home_surface(client, state)
    try:
        if not _return_to_anchor(client, state, anchor):
            return False
        return _bank(client, state, *anchor, required, items, retains)
    except (PlayerDeathDetected, SurvivalRecoveryRequired):
        raise
    except Exception as exc:
        print(f"IRON PREPARATION: local overflow deferred ({exc})")
        return False


def _pack(client, items, retains):
    """Use the bridge's complete carried slots, never aggregate or equipped items."""
    from collections import Counter
    from ..inventory_evidence import observed_free_slots, unwrap_inventory

    raw = client.transport.dispatch("get_inventory", {})
    free = observed_free_slots(raw)
    if free is None:
        raise ValueError("incomplete inventory")
    slots = unwrap_inventory(raw)["inventory"]
    counts = Counter()
    for slot in slots:
        counts[slot["id"]] += slot["count"]
    return (free,
            {item for item in items if counts[item] > retains.get(item, 0)})


def bank_home_excess(client, state, anchor, required, items=None, retains=None):
    """Try existing home storage before purging or adding a new chest."""
    from ..common.food_workstation import _fresh_safe_position
    from ..common.inventory import deposit_excess_to_chest
    from ..common.storage_catalog import catalog_for
    from ..common.storage_safety import MAX_STORAGE_TOUR_VERTICAL
    from ..common.tasks import PlayerDeathDetected, SurvivalRecoveryRequired
    from ..common.tunnel_miner import DIGGING_JUNK
    from ..core.exceptions import CommandError
    from ..observability import emit_diagnostic
    from .goal_reservations import retain_counts
    from .iron_preparation import deposit_allowed
    from .iron_stockpile import CLUTTER
    from .spent_gear import HOME_RADIUS, home_deposit_targets

    if items is None:
        items = {i for i in CLUTTER | DIGGING_JUNK if not i.endswith("_sapling")}
    retains = retain_counts(state, {"minecraft:cobblestone": 64, **(retains or {})})
    before = free = None
    attempted = []
    eligible = set()

    def finish(outcome):
        emit_diagnostic("pack_space", outcome=outcome, required=required,
                        free_before=before, free_after=free, eligible=sorted(eligible),
                        attempted=attempted)
        return outcome == "ready"

    def local(cell):
        return (cell is not None and math.dist(anchor, cell) <= HOME_RADIUS
                and abs(anchor[1] - cell[1]) <= MAX_STORAGE_TOUR_VERTICAL)

    try:
        before, eligible = _pack(client, items, retains)
        free = before
        if free >= required:
            return finish("ready")
        if not eligible:
            return finish("no_excess")
        if not local(_fresh_safe_position(client, require_grounded=True)):
            return finish("away_or_unsafe")
        targets = home_deposit_targets(client, catalog_for(client, state), anchor, eligible)
        remaining = eligible
        for chest, allowed in targets:
            deposit = remaining.intersection(allowed)
            if not deposit or not local(chest) or not deposit_allowed(client, state, chest, deposit):
                continue
            if not local(_fresh_safe_position(client, require_grounded=True)):
                return finish("away_or_unsafe")
            attempted.append(chest)
            free = None
            try:
                deposit_excess_to_chest(client, chest, deposit_items=deposit, retain_counts=retains, state=state)
            except CommandError:
                pass  # Check the actual inventory before trying another chest.
            free, remaining = _pack(client, items, retains)
            if free >= required:
                return finish("ready")
            if not remaining:
                break
        return finish("insufficient_space" if attempted else "no_safe_target")
    except (PlayerDeathDetected, SurvivalRecoveryRequired):
        raise
    except Exception as exc:
        return finish("unverified_" + type(exc).__name__)
