"""Bounded home withdrawals for verified workstation jobs.

Selection reads only existing world-specific stock. The catalog does not
distinguish bottle contents, so check the exact potion on the live screen
before taking it. Never withdraw gear to enchant or spend end reserves.
"""

from contextlib import contextmanager
import sqlite3

from ..common import storage_catalog as storage
from ..common.chest_pairs import complete_screen
from ..common.container_reads import open_verified_container
from ..common.container_transfer import verified_quick_move, withdraw_bounded_items
from ..common.food_supply import _base_anchor
from ..common.storage_organizer import _fleet_managed
from ..observability import emit_diagnostic
from .gear_recycling import _inventory
from .spent_gear import _home_rows, reserved_home_cells

MC = "minecraft:"
POTION = MC + "potion"
MAX_VISITS = 4
LIMITS = {MC + item: limit for item, limit in {
    "brewing_stand": 1, "enchanting_table": 1, "book": 1, "diamond": 5, "obsidian": 14,
    "blaze_rod": 7, "cobblestone": 3, "lapis_lazuli": 6, "blaze_powder": 13,
    "potion": 1, "nether_wart": 1, "magma_cream": 1, "glistering_melon_slice": 1,
}.items()}


class _Stock(storage.StorageCatalog):
    """Skip schema creation, migrations and writes during opportunity selection."""

    def __init__(self, state):
        if not getattr(state, "checkpoint_dir", None):
            raise ValueError("no_home_catalog")
        directory = storage._run_directory(state)
        self.machine_cells = storage.machine_cells(None, state)
        self.path = storage._catalog_path(directory)
        self.world_id = storage._world_id(state, directory)
        if self.world_id == "unscoped-world":
            raise ValueError("unverified_world")

    @contextmanager
    def _connect(self):
        db = sqlite3.connect(self.path.as_uri() + "?mode=ro", uri=True, timeout=0.3)
        try:
            db.row_factory = sqlite3.Row
            yield db
        finally:
            db.close()


def _count(pack, item):
    if item == POTION:
        from .station_jobs import potion
        return int(any(potion(row) in ("water", "awkward") for row in pack))
    return sum(row["count"] for row in pack if row["id"] == item)


def _sources(state, pack, requirements):
    from .iron_stockpile import ROOM_WANTED
    from ..common.storage_access import unavailable

    anchor = _base_anchor(state)
    if not anchor or len(pack) != 36 or any(
            type(n) is not int or not 1 <= n <= LIMITS.get(item, 0)
            for item, n in requirements.items()):
        raise ValueError("invalid_station_requirements")
    need = {i: n - _count(pack, i) for i, n in requirements.items() if n > _count(pack, i)}
    if not need:
        return {}
    if len(need) > MAX_VISITS or sum(not row["count"] for row in pack) < ROOM_WANTED + len(need):
        raise ValueError("mining_pack_reserve")
    catalog = _Stock(state)
    allowed = {p for p, row, _ in _home_rows(catalog, anchor)
               if row.get("container_type") == MC + "chest" and row.get("capacity_slots") in (27, 54)
               and _fleet_managed(row)}
    sources = {}
    for item, amount in need.items():
        eligible = allowed - reserved_home_cells(catalog, [item]) - unavailable(state)
        positions = [tuple(r[k] for k in "xyz") for r in catalog.find_item(item)
                     if r["dimension"] == MC + "overworld" and r["count"] >= amount]
        found = next((p for p in positions if p in eligible), None)
        if found is None:
            raise ValueError("no_eligible_station_stock")
        sources[item] = found
    return sources


def supports(client, state, pack, requirements):
    """Require a complete bounded plan before offering to fetch anything."""
    try:
        _sources(state, pack, requirements)
        return True
    except (ValueError, TypeError, KeyError, OSError, sqlite3.Error):
        return False


def _take_bottle(client, state, pos, guard):
    from .station_jobs import potion, require

    raw = open_verified_container(client, pos, attempts=1, allow_recovery_access=False)
    require(raw is not None, "bottle_chest_unavailable")
    try:
        data = complete_screen(raw)
        size = len(data["slots"]) - 36
        sync = data.get("sync_id")
        require(type(sync) is int and sync > 0 and data.get("cursor_empty") is True, "invalid_chest")
        bottles = [s for s in data["slots"] if s["slot"] < size and potion(s) in ("water", "awkward")]
        require(bottles, "no_verified_base_potion")
        source = min(bottles, key=lambda s: potion(s) != "awkward")
        guard()
        require(verified_quick_move(
            client, slot=source["slot"], item_id=POTION, before_count=1, sync_id=sync,
            source_guard=lambda stack, carried: stack == source and not _count(carried, POTION),
        ) == 1, "bottle_transfer_unverified")
        after = complete_screen(client.transport.dispatch("get_screen", {}), size)
        require(after.get("sync_id") == sync and after.get("cursor_empty") is True, "changed_menu")
        storage.observe_open_container(client, pos, after, state=state)
    finally:
        client.transport.dispatch("close_screen", {})


def pull(client, state, requirements):
    """Stop on the first unverified transfer. Re-plan after every open."""
    from .station_jobs import require, safe

    anchor = _base_anchor(state)
    pack = _inventory(client)[9:45]
    needs = dict(requirements)
    for _ in range(MAX_VISITS):
        sources = _sources(state, pack, needs)
        if not sources:
            return
        safe(client, anchor)
        item = next(iter(sources))
        position = sources[item]
        before = _count(pack, item)
        if item == POTION:
            _take_bottle(client, state, position, lambda: safe(client, anchor))
        else:
            moved = withdraw_bounded_items(client, position, [item], target_total=needs[item],
                                           open_attempts=1, allow_recovery_access=False)
            require(moved == needs[item] - before, "station_transfer_unverified")
        pack = _inventory(client)[9:45]
        require(_count(pack, item) == needs[item], "station_pack_unverified")
        emit_diagnostic("station_supply", item=item, chest=position, before=before,
                        after=needs[item], outcome="verified")
        if item == POTION:
            from .station_jobs import potion, WART
            if any(potion(s) == "awkward" for s in pack):
                needs.pop(WART, None)
    require(not _sources(state, pack, needs), "station_supply_limit")


def _plans(pack, kind):
    from . import station_jobs as jobs

    if kind == "enchanting":
        tool = jobs.tool(pack)
        if tool:
            yield tool["id"], {jobs.LAPIS: 4}
    elif kind == "brewing":
        bottles = {jobs.potion(s) for s in pack}
        rods = _count(pack, MC + "blaze_rod")
        eyes = _count(pack, MC + "ender_eye")
        powder = max(1, 13 - 2 * rods - eyes)
        reserve_rods = (14 - eyes - max(1, _count(pack, jobs.POWDER))) // 2
        for goal, ingredient in jobs.MIXES.items():
            if bottles.intersection({goal, "long_" + goal, "strong_" + goal}):
                continue
            needs = {POTION: 1}
            if "awkward" not in bottles:
                needs[jobs.WART] = 1
            yield goal, {**needs, ingredient: 1, jobs.POWDER: powder}
            if reserve_rods > rods:
                yield goal, {**needs, ingredient: 1, jobs.POWDER: max(1, 13 - eyes - 2 * reserve_rods),
                             MC + "blaze_rod": reserve_rods}


def _choose(client, state, pack, kind):
    from .station_jobs import brew_plan

    carried = brew_plan(pack) if kind == "brewing" else None
    for target, needs in _plans(pack, kind):
        if carried and carried[0] != target:
            continue
        if supports(client, state, pack, needs):
            return target, needs
    # An already fueled stand may work without powder in the pack.
    return (carried[0], {}) if carried else (None, {})


def plan(client, state, pack, kind):
    return _choose(client, state, pack, kind)[0]


def acquire(client, state, kind, target):
    from .station_jobs import require

    pack = _inventory(client)[9:45]
    selected, needs = _choose(client, state, pack, kind)
    require(selected and selected == target, "station_inputs_changed")
    if needs:
        pull(client, state, needs)
