"""Find a mate beyond the client's entity tracking distance without opening the pen."""

from ..common import navigation
from ..common import inventory
from ..observability import emit_diagnostic
from . import pen_herd as herd_ops

# One sector per visit. Diagonals first, then fill the gaps along the axes.
SECTORS = ((-48, 48), (48, 48), (48, -48), (-48, -48),
           (0, 68), (68, 0), (0, -68), (-68, 0))


def _safe(state):
    return (state.get("dimension") == "minecraft:overworld"
            and 0 <= state.get("world_time", -1) % 24000 < 8500
            and state.get("health", 0) >= 16 and state.get("food_level", 0) >= 14
            and not any(state.get(key) for key in ("is_dead", "on_fire", "eyes_in_water", "is_thundering")))


def _clear(client):
    snapshot = client.transport.dispatch("get_combat_snapshot", {})
    return (snapshot.get("skipped_count") == 0 and snapshot.get("radius", 0) >= 12
            and _safe(snapshot.get("player", {}))
            and isinstance(snapshot.get("entities"), list)
            and all(e.get("type") in {"minecraft:item", "minecraft:experience_orb"}
                    or (e.get("type") in {"minecraft:" + name for name, _ in herd_ops.FAMILIES}
                        and e.get("is_aggressive") is False) for e in snapshot["entities"]))


def scout_mate(client, origin, size, gate, herd, penned, wild):
    """Supply a freshly observed mate to choose(), or return a stop reason."""
    if sum(map(len, penned.values())) != 1:
        return None
    family = next(k for k, animals in penned.items() if animals)
    food = dict(herd_ops.FAMILIES).get(family)
    if (not food or wild.get(family) or penned[family][0].get("is_baby") is not False
            or inventory.count_item(client, food) < 1):
        return None
    if not _clear(client):
        return f"waiting for safe daylight to scout for a {family} mate"
    sector = int(herd.get("scout_sector", 0)) % len(SECTORS)
    herd["scout_sector"] = (sector + 1) % len(SECTORS)
    dx, dz = SECTORS[sector]
    outside = herd_ops._stands(origin, size, gate)[0]
    target = (gate[0] + dx, gate[2] + dz)
    client.transport.dispatch("chat", {"message": "#set allowBreak false"})
    try:
        from .storehouse import _unsafe_stop

        client._last_navigation_outcome = None
        reached = navigation.goto_xz(client, *target, timeout=50, tolerance=5, route_guard=_safe)
        if (not reached and _unsafe_stop(client)) or not _clear(client):
            return f"stopped scouting for a {family} mate for safety"
        _, observed = herd_ops.census(client, origin, size, mate_family=family)
        mates = observed.get(family, [])
        emit_diagnostic("pen_lead", family=family, step=0, recovery=False,
                        reason=f"scout sector {sector}: {len(mates)} potential mates")
        if mates:
            wild.clear()
            wild[family] = mates
            return None
        navigation.goto(client, *outside, timeout=60, tolerance=1)
        return f"no {family} mate in sector {sector}"
    finally:
        try:
            client.transport.dispatch("cancel", {})
        finally:
            client.transport.dispatch("chat", {"message": "#set allowBreak true"})
