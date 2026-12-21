"""Read-only checks for holes in paving beside sunken pens."""

from ..common.path_lighting import AIR, INTERRUPTS, _read, block_light
from ..observability import emit_diagnostic
from .animal_pen import SIZE, origin_of

PAVING = "minecraft:polished_andesite"
RADIUS = SIZE + 6
LIMIT = 1500
BATCH = 4


def _edges(client, center):
    point = dict(zip("xyz", center))
    result = _read(client, "find_blocks", center=point, radius=RADIUS, blocks=[PAVING], limit=LIMIT)
    hits = result["found"]
    if (result.get("complete") is not True or result.get("center") != point
            or result.get("dimension") != "minecraft:overworld"
            or not isinstance(hits, list) or result.get("count") != len(hits) or len(hits) >= LIMIT
            or not result.get("requested_chunks") or result.get("scanned_chunks") != result["requested_chunks"]):
        raise ValueError("incomplete paving survey")
    x, y, z = center
    paved = set()
    for hit in hits:
        cell = tuple(hit[k] for k in "xyz")
        if hit["block"] != PAVING or any(type(a) is not int or abs(a-b) > RADIUS for a, b in zip(cell, center)):
            raise ValueError("invalid paving survey")
        if cell[1] == y:
            paved.add(cell)
    neighbors = {}
    for i, _, j in paved:
        for dx, dz in ((-1, 0), (1, 0), (0, -1), (0, 1)):
            cell = i + dx, y, j + dz
            distance = max(abs(cell[0] - x), abs(cell[2] - z))
            if SIZE // 2 < distance < RADIUS and cell not in paved:
                neighbors[cell] = neighbors.get(cell, 0) + 1
    return sorted(neighbors, key=lambda p: (-neighbors[p], abs(p[0]-x) + abs(p[2]-z), p))


def _spot(client, x, y, z):
    row = _read(client, "get_block", x=x, y=y, z=z)
    if row.get("loaded") is not True or not str(row.get("id", "")).startswith("minecraft:"):
        raise ValueError("unknown cell")
    return row


def inspect_deck(client, state, grade):
    """Log suspected breaches only. Never cover stairs, farms or intended shafts."""
    origin = origin_of(state)
    if not origin or type(grade) is not int or origin[1] >= grade - 1:
        return
    checked = 0
    try:
        center = origin[0] + SIZE // 2, grade - 1, origin[2] + SIZE // 2
        edges = _edges(client, center)
        cursor = state.custom_data.get("deck_scan_cursor", 0)
        cursor = cursor if type(cursor) is int else 0
        for index in range(min(BATCH, len(edges))):
            x, y, z = edges[(cursor + index) % len(edges)]
            state.custom_data["deck_scan_cursor"] = (cursor + index + 1) % len(edges)
            checked += 1
            if any(_spot(client, x, h, z)["id"] not in AIR for h in (y, y+1, y+2)):
                continue
            depth, dark = 1, False
            for h in range(y-1, y-6, -1):
                row = _spot(client, x, h, z)
                if row["id"] not in AIR:
                    break
                depth += 1
                light = block_light(row)
                if light is None:
                    raise ValueError("unknown light")
                dark |= light == 0
            if depth >= 2:
                emit_diagnostic("yard_breach", position=(x, y, z), depth=depth, lower_dark=dark,
                                reason="open_drop", checked=checked, candidates=len(edges))
                return
        emit_diagnostic("yard_breach", reason="sampled" if edges else "no_edges",
                        checked=checked, candidates=len(edges))
    except INTERRUPTS:
        raise
    except (AttributeError, KeyError, OSError, RuntimeError, TypeError, ValueError):
        emit_diagnostic("yard_breach", reason="unverified", checked=checked)
