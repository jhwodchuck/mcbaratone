"""Keep results for individual shelters across rotations and restarts."""

import math
import time

from .path_lighting import INTERRUPTS, _read
from .pearl_shelter import _point


def rested_sites(scout):
    now = time.time()
    rows = scout.get("resting", []) if isinstance(scout, dict) else []
    if not isinstance(rows, list):
        return []
    return [point for row in rows[-4:] if isinstance(row, dict)
            and type(row.get("until")) in (int, float) and now < row["until"] <= now + 7200
            and (point := _point(row.get("center")))]


def note_watch(scout, center, reason, hunt, gained):
    """Count empty nights, never weather, an interrupted walk or a failed scan."""
    if gained:
        scout["empty_watches"] = 0
        scout.pop("resting", None)
        scout.pop("last_empty_site", None)
        return
    if not center or reason not in ("barren", "dawn") or hunt.counts["encounter"]:
        return
    prior = scout.get("empty_watches", 0)
    scout["empty_watches"] = min(99, prior + 1) if type(prior) is int and prior >= 0 else 1
    previous = _point(scout.get("last_empty_site"))
    scout["last_empty_site"] = list(center)
    if scout["dry"] < 2 or previous != center:
        return
    scout.pop("last_empty_site", None)
    rows = scout.get("resting")
    active = rested_sites(scout)
    keep = [r for r in rows if isinstance(r, dict) and _point(r.get("center")) in active
            and _point(r.get("center")) != center] if isinstance(rows, list) else []
    scout["resting"] = keep[-3:] + [dict(center=list(center), until=time.time() + 7200)]
    hunt.record("rest_site", position=center, reason="no encounter on repeated dry watches")


def clearings(client, home, here, rested):
    """Use loaded open-biome samples only as survey origins, never as walk goals."""
    if not rested or not home:
        return []
    try:
        data = _read(client, "scan_biomes", radius=96, step=8)
        points = []
        for row in data["biomes"]:
            if row["id"] not in ("minecraft:plains", "minecraft:sunflower_plains",
                                 "minecraft:meadow", "minecraft:desert", "minecraft:savanna"):
                continue
            p = _point([row["position"][k] for k in "xyz"])
            if (p and math.dist(p, home) <= 96 and math.dist(p, here) <= 96
                    and abs(p[1] - home[1]) <= 18):
                points.append(p)
        return points[:3]
    except INTERRUPTS:
        raise
    except Exception:
        return []
