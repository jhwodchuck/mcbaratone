"""Verify local material sources before beginning a bounded withdrawal."""

import re

from ..observability import emit_diagnostic
from .chest_pairs import chest_partner
from .container_reads import classify_container_read
from .path_lighting import _read
from .storage_catalog import catalog_for

OVERWORLD = "minecraft:overworld"
MAX_PROBES = 6


def _verified_sources(client, state, catalog, candidates):
    """Check only a handful of already eligible sources. Never travel to inspect."""
    if not candidates or _read(client, "get_state").get("dimension") != OVERWORLD:
        return []
    for pos, row in list(candidates.items())[:MAX_PROBES]:
        block = _read(client, "get_block", **dict(zip("xyz", pos)))
        if block.get("loaded") is not True:
            continue
        item = block.get("id")
        if not isinstance(item, str) or not re.fullmatch(r"minecraft:[a-z0-9_]+", item):
            continue
        if classify_container_read(item) == "absent":
            if _read(client, "get_state").get("dimension") != OVERWORLD:
                return []
            writer = catalog_for(client, state)
            if writer.world_id != catalog.world_id or writer.path != catalog.path:
                return []
            if writer.retire_snapshot(pos, dimension=OVERWORLD, last_seen=row["last_seen"]):
                emit_diagnostic("storage_source_reconciled", position=pos, observed=item, reason="missing")
            continue
        if item != row["container_type"]:
            continue
        side = (block.get("state") or {}).get("type")
        if row["capacity_slots"] == 54:
            if side not in ("left", "right") or chest_partner(client, pos) is None:
                continue
        elif item != "minecraft:barrel" and side != "single":
            continue
        if _read(client, "get_state").get("dimension") != OVERWORLD:
            return []
        return [pos]
    return []


def home_sources(client, state, items, anchor, *, max_damage_taken=None):
    """Use managed stock, including the miner's own overflow, for escape supplies."""
    from ..automator.spent_gear import _home_rows, reserved_home_cells
    from ..automator.station_supplies import _Stock
    from .storage_access import unavailable
    from .storage_organizer import _fleet_managed, _metadata

    catalog = _Stock(state)
    excluded = reserved_home_cells(catalog, items) | unavailable(state)
    allowed = {}
    for pos, row, _ in _home_rows(catalog, anchor):
        if (pos in excluded or row.get("dimension") != OVERWORLD
                or row.get("capacity_slots") not in (27, 54)):
            continue
        meta = _metadata(row)
        if meta.get("player_owned") or (meta.get("canonical_coordinate")
                                       and tuple(meta["canonical_coordinate"]) != pos):
            continue
        if _fleet_managed(row) or row.get("purpose") == "mining_overflow":
            allowed[pos] = row

    candidates = {}
    for item in items:
        matches = (catalog.find_item(item) if max_damage_taken is None else
                   catalog.find_item(item, max_damage_taken=max_damage_taken))
        for row in matches:
            pos = tuple(row[k] for k in "xyz")
            if row["dimension"] == OVERWORLD and pos in allowed:
                candidates[pos] = allowed[pos]
    return _verified_sources(client, state, catalog, candidates)
