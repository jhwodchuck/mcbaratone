"""Observed Overworld foot traffic, scoped to the controller's world checkpoint."""

from __future__ import annotations

import math
import os
import threading
import time

from .. import observability

KEY = "path_traffic"
MAX_CELLS = 2048
DEFAULT_VISITS = 3
REARM_DISTANCE = 4
RECHECK_SECONDS = 1800
RETRY_SECONDS = 90


def _threshold():
    try:
        value = int(os.environ.get("MC_PATH_LIGHT_VISITS", DEFAULT_VISITS))
        return value if 1 <= value <= 10000 else DEFAULT_VISITS
    except ValueError:
        return DEFAULT_VISITS


def _valid_cell(cell):
    return (isinstance(cell, (list, tuple)) and len(cell) == 3
            and all(type(x) is int and abs(x) <= 30_000_000 for x in cell))


def walking_cell(live):
    if (not isinstance(live, dict) or live.get("error") or live.get("success") is False
            or live.get("status") in ("error", "failed") or live.get("snapshot_valid") is False
            or live.get("dimension") != "minecraft:overworld" or live.get("is_dead") is not False
            or live.get("is_on_ground") is not True or live.get("game_mode") != "survival"):
        return None
    health = live.get("health")
    if type(health) not in (float, int) or not 0 < health <= 2048:
        return None
    p = live.get("block_position")
    if not isinstance(p, dict):
        return None
    values = tuple(p.get(k) for k in "xyz")
    if any(type(x) not in (float, int) or not -30_000_000 <= x <= 30_000_000
           or int(x) != x for x in values):
        return None
    return tuple(map(int, values))


def _distance(a, b):
    return max(abs(x - y) for x, y in zip(a, b))


class PathTraffic:
    """Count a return only after leaving the area, even across a restart.

    Safety and navigation may sample the same walk. Publish a new checkpoint
    value on each change so a concurrent save never iterates a mutating map.
    """

    def __init__(self, state):
        self.state = state
        self.lock = threading.Lock()
        self.threshold = _threshold()
        self.next_scan = 0.0
        self.latest_tick = -1
        self.last = None
        self.cells = {}
        self.near = set()
        saved = state.custom_data.get(KEY)
        if not isinstance(saved, dict) or not isinstance(saved.get("cells"), list):
            return
        if _valid_cell(saved.get("last")):
            self.last = tuple(saved["last"])
        now = time.time()
        for row in saved["cells"][-MAX_CELLS:]:
            if not isinstance(row, list) or len(row) != 5 or not _valid_cell(row[:3]):
                continue
            cell, count, due = tuple(row[:3]), row[3], row[4]
            if type(count) is int and 0 < count <= 1_000_000:
                if type(due) not in (float, int) or not 0 <= due <= now + RECHECK_SECONDS:
                    due = 0
                self.cells[cell] = (count, due)
        if isinstance(saved.get("near"), list):
            for pos in saved["near"][-MAX_CELLS:]:
                if _valid_cell(pos) and tuple(pos) in self.cells:
                    self.near.add(tuple(pos))

    def _publish(self):
        self.state.custom_data[KEY] = {
            "threshold": self.threshold,
            "last": self.last,
            "near": list(self.near),
            "cells": [[*p, *v] for p, v in self.cells.items()],
        }

    def observe(self, live):
        cell = walking_cell(live)
        if cell is None:
            return
        with self.lock:
            tick = live.get("snapshot_tick")
            if type(tick) is int:
                if tick < self.latest_tick:
                    return
                self.latest_tick = tick
            if self.last == cell:
                return
            self.last = cell
            self.near = {p for p in self.near if _distance(p, cell) < REARM_DISTANCE}
            if cell in self.near:
                return
            self.near.add(cell)
            visits, due = self.cells.pop(cell, (0, 0))
            visits = min(1_000_000, visits + 1)
            self.cells[cell] = (visits, due)
            if len(self.cells) > MAX_CELLS:
                oldest = next(iter(self.cells))
                del self.cells[oldest]
                self.near.discard(oldest)
            self._publish()
        if visits == self.threshold:
            observability.emit_event("path_light_due", position=cell, visits=visits)

    def claim(self, here, now, *, outbound=False, previous=None):
        """A verified outbound tunnel stop can light the first passage too."""
        with self.lock:
            if now < self.next_scan:
                return None
            eligible = []
            mine = self.state.custom_data.get("iron_stockpile")
            entrance = mine.get("entrance") if isinstance(mine, dict) else None
            entrance = tuple(entrance) if _valid_cell(entrance) else None
            for cell in self.near:
                if previous is not None and cell != previous:
                    continue
                visits, due = self.cells[cell]
                if ((outbound or cell == entrance or visits >= self.threshold) and due <= now
                        and abs(cell[0] - here[0]) + abs(cell[2] - here[2]) == 1
                        and abs(cell[1] - here[1]) <= 1):
                    eligible.append((cell != entrance, due, -visits, math.dist(here, cell), cell))
            if not eligible:
                return None
            _, _, neg, _, cell = min(eligible)
            self.next_scan = now + 5
            self.cells[cell] = (-neg, now + RETRY_SECONDS)
            self._publish()
            return cell, -neg

    def covered(self, cells, now):
        with self.lock:
            for cell in cells:
                if cell in self.cells:
                    self.cells[cell] = (self.cells[cell][0], now + RECHECK_SECONDS)
            self._publish()


def observe_walk(client, live):
    traffic = getattr(client, "_path_traffic", None)
    if isinstance(traffic, PathTraffic):
        traffic.observe(live)
