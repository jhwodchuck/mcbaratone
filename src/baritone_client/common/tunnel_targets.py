"""Rank distant ore observations and group gold into independent search areas."""

import math
from typing import Any, Dict, List, Tuple

from .tunnel_planner import Cell


def ranked_targets(miner, here: Cell) -> List[Cell]:
    from .tunnel_miner import MineAbort

    radius = 48
    query: Dict[str, Any] = {"blocks": sorted(miner.targets), "radius": radius, "limit": 400}
    if miner.metal == "gold":
        # Include the permitted mining floor even from a high entrance.
        query["center"] = {"x": here[0], "y": min(here[1], miner.min_y + radius), "z": here[2]}
    found = miner._call("find_blocks", query).get("found")
    if not isinstance(found, list):
        raise MineAbort("ore scan unavailable")
    ranked: List[Tuple[float, Cell]] = []
    for entry in found:
        if "block" in entry and entry["block"] not in miner.targets:
            continue
        ore = (int(entry["x"]), int(entry["y"]), int(entry["z"]))
        if ore in miner.skip or ore[1] < miner.min_y or ore[1] > miner.surface_y - 3:
            continue
        cost = abs(ore[0] - here[0]) + abs(ore[2] - here[2]) + 1.5 * abs(ore[1] - here[1])
        ranked.append((cost, ore))
    return [ore for _, ore in sorted(ranked, key=lambda pair: pair[0])]


def gold_batch(miner, view, here, protected_floors, backtracks):
    from .gold_route import gold_path

    candidates = miner._targets_by_cost(here)
    if not candidates:
        return None, "no safe route" if miner._unplanned else "no reachable gold"
    if miner._count("minecraft:torch") <= 0 and here[1] < miner.surface_y - 12:
        return None, "out of torches"
    # Neighbouring blocks of one vein are not independent routes.
    targets: List[Cell] = []
    for cell in candidates:
        if all(math.dist(cell, other) > 4 for other in targets):
            targets.append(cell)
            if len(targets) == 12:
                break
    # A single cost search over all veins can repeatedly switch direction
    # to favour cheap movement through yesterday's tunnel. Try the nearest
    # vein first, then one bounded search over all other directions.
    def search(group):
        return gold_path(view, here, group, miner.own, miner.surface_y, protected_floors, miner.min_y)

    path = search(targets[:1])
    alternate = not path and len(targets) > 1
    if alternate:
        path = search(targets[1:])
    print(f"TUNNEL MINER: gold search from {here} nearest={targets[0]} "
          f"groups={len(targets)} alternate={alternate} next={path[-1].to if path else None} backtracks={backtracks}")
    return path, None


def local_goals(miner, view, here):
    from .incidental_ores import precious_ores
    from .tunnel_planner import approach_cells, ore_is_safe

    ores = set()
    # Never route through precious ore this trip is not taking.
    protected_floors = miner._protected_floors(here) | view.ores(precious_ores() - miner.ores)
    # Incidental ore may be collected in reach, never steer a gold trip.
    seeking = miner.targets if miner.metal == "gold" else miner.ores
    for ore in view.ores(seeking) - miner.skip:
        if miner.metal == "gold" and ore[1] < miner.min_y:
            continue
        if miner.metal == "gold" and max(abs(a - b) for a, b in zip(here, ore)) >= view.radius:
            continue  # Unknown neighbours at the scan edge. Recheck next batch.
        if ore in protected_floors:
            miner.skip.add(ore)
        elif ore_is_safe(view, ore, miner.own, miner.surface_y):
            ores.add(ore)
        else:
            miner.skip.add(ore)
    if miner.metal == "gold":
        protected_floors |= miner.skip & view.ores(miner.targets)
    goals = {cell for ore in ores for cell in approach_cells(ore)
             if miner.metal != "gold" or cell[1] >= miner.min_y}
    return ores, goals, protected_floors


class IronRouteHistory:
    """Keep the current excavation's attempted legs until the miner makes progress."""

    stop = "repeated tunnel route without progress"

    def __init__(self):
        self.progress = None
        self.legs = {}
        self.repeats = 0

    def check(self, miner, here, end, targets, collected):
        from ..observability import emit_diagnostic

        progress = (miner.stats.dug, collected)
        if self.progress != progress:
            self.legs.clear()
            self.repeats = 0
            self.progress = progress
        leg = (here, end)
        known = self.legs.setdefault(leg, set())
        repeated = bool(known)
        same = bool(known.intersection(targets))
        known.update(targets)
        if not repeated:
            return "continue"
        self.repeats += 1
        outcome = "stop" if self.repeats >= 3 else "reroute" if same else "alternate"
        emit_diagnostic("tunnel_route_repeat", position=here, target=end, ores=sorted(targets)[:8],
                        dug=miner.stats.dug, raw=collected, repeats=self.repeats, outcome=outcome)
        if outcome == "reroute":
            miner.skip.update(targets)
            miner._unplanned.difference_update(targets)
        return outcome
