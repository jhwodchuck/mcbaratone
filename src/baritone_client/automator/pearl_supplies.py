"""Top up one canopy and a small travel margin from managed home stock."""

import json
from math import dist, floor
import sqlite3

from ..common import inventory, pearl_recovery, pearl_shelter
from ..common.container_reads import observe_access
from ..common.container_transfer import withdraw_bounded_items
from ..common.food_supply import _base_anchor
from ..common.food_workstation import _fresh_safe_position
from ..common.path_lighting import INTERRUPTS, _read
from ..common.storage_access import unavailable
from ..common.storage_organizer import _fleet_managed
from ..observability import emit_diagnostic
from .pack_upkeep import _at_home
from .spent_gear import _home_rows, reserved_home_cells
from .station_supplies import _Stock

BUILD = len(tuple(pearl_shelter._build_plan((0, 0, 0))))
TARGET = BUILD + 8  # best effort, never require extra blocks for an existing roof


def _own_overflow(pos, row):
    """A single chest this bot placed for its own mining surplus."""
    meta = row.get("metadata_json")
    if isinstance(meta, str):
        try:
            meta = json.loads(meta)
        except ValueError:
            return False
    return (isinstance(meta, dict) and row.get("container_type") == "minecraft:chest"
            and row.get("capacity_slots") == 27 and meta.get("player_owned", False) is False
            and meta.get("fleet_managed", True) is True
            and meta.get("canonical_coordinate", pos) in (pos, list(pos)))


def _sources(state, anchor, here, counts, items=pearl_shelter.MATERIALS, *, trade=False):
    """Yield (chest, item, single). Pass ``single`` on so the live chest is checked too."""
    catalog = _Stock(state)
    eligible, overflow = set(), set()
    for pos, row, _ in _home_rows(catalog, anchor):
        mined = row.get("purpose") == "mining_overflow"
        if mined and _own_overflow(pos, row):
            overflow.add(pos)
        elif not (mined and trade) and _fleet_managed(row) and row.get("capacity_slots") in (27, 54):
            eligible.add(pos)
    choices = []
    for item in items:
        # Tidying banks surplus stone in the overflow chest. After a raid on the
        # other chests that was the only stone left, and no hunt could start.
        spare = item == "minecraft:rotten_flesh" if trade else item in pearl_shelter.MATERIALS
        pool = eligible | overflow if spare else eligible
        allowed = pool - reserved_home_cells(catalog, [item]) - unavailable(state)
        for row in catalog.find_item(item):
            pos = tuple(row[k] for k in "xyz")
            if pos in allowed and row["dimension"] == "minecraft:overworld" and row["count"] > 0:
                # Only two visits: do not spend them on a handful of blocks.
                rank = -row["count"] if trade else (not counts.get(item), -min(row["count"], TARGET))
                choices.append((rank, dist(pos, here), pos, item, pos in overflow))
    return [(pos, item, single) for _, _, pos, item, single in sorted(choices)]


def _total(counts):
    return sum(counts.get(item, 0) for item in pearl_shelter.MATERIALS)


def top_up(client, state):
    """Skip remote storage trips. Leave the actual building decision to the live site survey."""
    if pearl_recovery._pending(client):
        return
    anchor = _base_anchor(state)
    if not anchor:
        return
    try:
        here = _fresh_safe_position(client, require_grounded=True)
        if not _at_home(here, anchor):
            return
        saved = pearl_shelter.saved_center(state)
        scout = state.custom_data.get("pearl_scout", {})
        alternate = pearl_shelter._point(scout.get("alternate"))
        from ..common.pearl_rotation import rested_sites

        rested = rested_sites(scout)
        if alternate in rested:
            alternate = None
        if (state.custom_data.get("pearl_build_shortage") is not True
                and saved and saved not in rested and dist(here, saved) <= 96
                and state.custom_data["pearl_shelter"].get("complete") is True
                and (scout.get("dry", 0) < 2 or (alternate and alternate != saved
                     and scout.get("alternate_complete") is True and dist(here, alternate) <= 96))):
            return  # the hunt re-verifies the roof in person before provoking anything
        counts = inventory.get_inventory(client)
        before = _total(counts)
        if before >= BUILD:
            state.custom_data.pop("pearl_build_shortage", None)
        if before >= TARGET:
            return
        visits = 0
        blocked = set()
        for pos, item, single in _sources(state, anchor, here, counts):
            needed = TARGET - _total(counts)
            if needed <= 0 or visits >= 2:
                break
            if pos in blocked:
                continue
            held = counts.get(item, 0)
            free = inventory.free_inventory_slots(client)
            if held == 0 and free <= 1:
                continue  # leave room for a pearl
            here = _fresh_safe_position(client, require_grounded=True)
            if not _at_home(here, anchor) or not pearl_shelter._safe(client, tuple(map(floor, here))):
                return
            visits += 1
            prior = counts
            with observe_access() as access:
                moved = withdraw_bounded_items(client, pos, [item], target_total=held + needed,
                                                open_attempts=1, allow_recovery_access=False,
                                                require_single_chest=single)
            counts = inventory.get_inventory(client)
            after = counts.get(item, 0)
            if (getattr(client, "_storage_survival_abort", False)
                    or getattr(client, "_last_navigation_survival_abort", False)):
                from ..common.tasks import SurvivalRecoveryRequired
                raise SurvivalRecoveryRequired("pearl shelter restock interrupted by danger")
            # Only an approach refusal proves no click occurred. Never retry
            # a transfer whose receipt or menu state is uncertain.
            if (moved == -1 and access == [(pos, "approach_refused")] and prior == counts
                    and inventory.free_inventory_slots(client) == free):
                menu = _read(client, "get_screen")
                if type(menu.get("sync_id")) is int and menu["sync_id"] == 0 and menu.get("cursor_empty") is True:
                    blocked.add(pos)
                    emit_diagnostic("pearl_resupply", reason="approach_refused", chest=pos, item=item)
                    continue
            if type(moved) is not int or after - held != moved or moved < 0:
                emit_diagnostic("pearl_resupply", reason="unverified", item=item, before=held, after=after)
                return
            if _total(counts) >= BUILD:
                state.custom_data.pop("pearl_build_shortage", None)
        emit_diagnostic("pearl_resupply", reason="ready" if _total(counts) >= BUILD else "short",
                        before=before, after=_total(counts), target=TARGET, visits=visits)
    except INTERRUPTS:
        raise
    except (TypeError, ValueError, KeyError, RuntimeError, OSError, sqlite3.Error) as exc:
        emit_diagnostic("pearl_resupply", reason=type(exc).__name__)
