"""Find a short, productive staircase toward one of several distant gold veins."""

from .tunnel_planner import Cell, Move, View, plan


def _distance(a: Cell, b: Cell) -> int:
    # Twice the miner's target ranking cost, to keep the comparison integral.
    return 2 * (abs(a[0] - b[0]) + abs(a[2] - b[2])) + 3 * abs(a[1] - b[1])


def gold_path(view: View, here: Cell, targets, own, surface_y, protected_floors, min_y) -> list[Move] | None:
    """Search once for a safe batch, including offsets around a blocked stair.

    Route only to fresh ground, never to an old tunnel cell just because it
    is cheap. A path can still cross our tunnel on its way to a new branch.
    The normal planner enforces fluid, gravity, headroom and floor checks.
    """
    x, y, z = here
    if view.center != here or y < min_y:
        return None
    candidates = [(target, _distance(here, target)) for target in targets[:12]
                  if min_y <= target[1] <= surface_y - 3 and target not in protected_floors]
    if not candidates:
        return None

    def progresses(cell):
        # A cheap level path can otherwise win indefinitely over descending
        # to the vein. Prefer altitude progress while it is still far below.
        for rank, (target, start) in enumerate(candidates):
            # Prefer the ranked vein when several directions cost the same.
            # A longer stride keeps alternatives available in this search.
            if rank and abs(cell[0] - x) + abs(cell[2] - z) < 5 and abs(cell[1] - y) < 5:
                continue
            if _distance(cell, target) > start - 6:
                continue
            if y - target[1] >= 5 and cell[1] > y - 3:
                continue
            # Equal-cost stairs otherwise drift along a fixed world axis.
            # Leave one block of horizontal slack directly above a vein.
            before = abs(x - target[0]) + abs(z - target[2])
            after = abs(cell[0] - target[0]) + abs(cell[2] - target[2])
            if after <= max(1, before - 1):
                return True
        return False

    goals = set()
    for dx in range(-5, 6):
        for dz in range(-5, 6):
            across = abs(dx) + abs(dz)
            if across > 5:
                continue
            # A staircase also moves sideways, but may double back to reach
            # ore directly below the starting column.
            for dy in range(-5, 6):
                cell = (x + dx, y + dy, z + dz)
                if (max(across, abs(dy)) >= 3 and min_y <= cell[1] < surface_y
                        and cell not in own and view.inside(cell) and progresses(cell)):
                    goals.add(cell)
    if not goals:
        return None
    path = plan(view, here, goals, own, surface_y, protected_floors=protected_floors, min_y=min_y)
    # The caller executes at most five moves before refreshing the view.
    # Do not follow a cheap old passage back and forth on successive scans.
    batch = (path or [])[:5]
    if (not batch or any(move.to[1] < min_y for move in batch)
            or batch[-1].to in own or not progresses(batch[-1].to)
            or not any(move.dig for move in batch)):
        return None
    return batch
