"""One short, level walk from a stranded ascent back to a saved mine route."""

from collections import deque
import time

from . import pearl_recovery, tunnel_work
from .path_lighting import INTERRUPTS, _read
from .tunnel_miner import MineAbort, TunnelMiner
from .tunnel_travel_defense import _supported_open_cell
from ..observability import emit_diagnostic

LIMIT = 24


def plan(client, here, spine, deadline):
    """Sparse view is a hint only. Missing floor is never evidence of support."""
    x, y, z = here
    targets = {p for p in spine if p[1] == y and abs(p[0] - x) + abs(p[2] - z) <= LIMIT}
    if not targets or time.monotonic() >= deadline:
        return []
    radius = min(LIMIT, max(8, min(abs(p[0] - x) + abs(p[2] - z) for p in targets) + 2))
    try:
        voxels = _read(client, "get_view", radius=radius)["voxels"]
        blocks = {}
        for p in voxels:
            if abs(p["y"] - y) > 1:
                continue
            pos = p["x"], p["y"], p["z"]
            if not isinstance(p["id"], str) or not all(type(v) is int for v in pos) or pos in blocks:
                return []
            blocks[pos] = p["id"]
    except INTERRUPTS:
        raise
    except (KeyError, TypeError, ValueError, RuntimeError, OSError):
        return []

    def block(p):
        return blocks.get(p, "minecraft:air")

    seen = {here}
    queue = deque([(here, [])])
    while queue and time.monotonic() < deadline:
        (a, _, b), path = queue.popleft()
        if len(path) >= LIMIT:
            continue
        for cell in ((a+1, y, b), (a-1, y, b), (a, y, b+1), (a, y, b-1)):
            if cell in seen or max(abs(cell[0] - x), abs(cell[2] - z)) > radius:
                continue
            seen.add(cell)
            if not _supported_open_cell(cell, block):
                continue
            if cell in targets:
                return path + [cell]
            queue.append((cell, path + [cell]))
    return []


class SpurWalk(TunnelMiner):
    """Use corridor guards with loaded, dry reads and no saved floor to repair."""

    def block(self, cell):
        try:
            return pearl_recovery._block(self.client, cell)
        except INTERRUPTS:
            raise
        except (ValueError, RuntimeError, OSError) as exc:
            raise MineAbort("spur terrain unreadable") from exc

    def _verify(self, expected):
        live = self.state()
        if (time.monotonic() >= self.deadline or live["cell"] != expected
                or live["dimension"] != "minecraft:overworld" or live.get("is_on_ground") is not True
                or live.get("is_pathing") is not False or live.get("path_calculating") is not False
                or not _supported_open_cell(expected, self.block)):
            raise MineAbort("spur position unverified")

    @tunnel_work.supervised
    def walk(self, here, route):
        self._joining = True  # Never start a second rejoin after combat displacement.
        self._verify(here)
        emit_diagnostic("tunnel_rejoin", position=here, target=route[-1], steps=len(route))
        self._hop(route, timeout=8, returning=True, return_deadline=self.deadline)
        self._verify(route[-1])


def anchor(client, live, spine):
    """Return a proven stair index, and whether the player straddles its edge."""
    from .tunnel_waypoint import _on_lip

    here = live["cell"]
    if (live["dimension"] != "minecraft:overworld" or live.get("is_dead") is not False
            or live.get("is_on_ground") is not True or live.get("is_pathing") is not False
            or live.get("path_calculating") is not False):
        return None

    def read(p):
        return pearl_recovery._block(client, p)

    try:
        if here in spine:
            return (spine.index(here), False) if _supported_open_cell(here, read) else None
        x, y, z = here
        near = [i for i, p in enumerate(spine) if p[1] == y and abs(p[0] - x) + abs(p[2] - z) == 1]
        if len(near) != 1 or not _supported_open_cell(spine[near[0]], read):
            return None
        index = near[0]
        if _supported_open_cell(here, read):
            return index, False
        # Only a recorded one-block descent under the player's overhang.
        lower = (x, y - 1, z)
        if (index + 1 < len(spine) and spine[index + 1] == lower
                and _on_lip(live, spine[index], lower) and _supported_open_cell(lower, read)
                and read((x, y + 1, z)) in {"minecraft:air", "minecraft:cave_air"}):
            return index, True
    except INTERRUPTS:
        raise
    except (ValueError, TypeError, KeyError, RuntimeError, OSError):
        return None
    return None


@tunnel_work.supervised
def recenter(miner, spine, index):
    """One guarded move onto the overlapping tread. Never try the lower step."""
    from . import navigation, pearl_shelter
    from .tunnel_travel_defense import CorridorStepDefense
    from .tunnel_waypoint import _settled

    target, lower = spine[index:index + 2]
    with pearl_shelter.movement_guard(miner.client):
        live = miner.check(returning=True)
        guard = CorridorStepDefense(miner.client, target, lower, miner.block)
        if (anchor(miner.client, live, spine) != (index, True) or not guard.preflight()
                or time.monotonic() >= miner.deadline):
            raise MineAbort("tunnel stair lip changed")
        arrival = None
        try:
            navigation.goto(miner.client, *target, timeout=8, check_interval=.25,
                            tolerance=.25, on_defense=guard)
            if guard.abort_reason or getattr(miner.client, "_last_navigation_survival_abort", False):
                raise MineAbort(guard.abort_reason or "stair recovery interrupted")
            arrival = miner.check(returning=True)
            if (arrival["cell"] != target or not _settled(arrival, target, lower)
                    or not _supported_open_cell(target, miner.block) or time.monotonic() >= miner.deadline):
                raise MineAbort("tunnel stair recenter unverified")
        finally:
            guard.finish(arrival)
