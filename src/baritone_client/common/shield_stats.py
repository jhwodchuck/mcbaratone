"""Opt-in shield blocking evidence from vanilla player statistics saves.

Point MCBARATONE_STATS_DIR at the connected world's players/stats directory.
The server rounds each blocked amount to tenths before accumulating it. A
delta is raw damage blocked across saves, not hits or post-armour HP saved.
"""
from __future__ import annotations

import json
import os
import time
from pathlib import Path
from typing import Mapping
from uuid import UUID

from .. import observability
from ..world_identity import WorldIdentity

_POLL = 30
_MAX_AGE = 900
_MAX_BYTES = 4 * 1024 * 1024


def _read_counter(path: Path) -> tuple[int, int]:
    if path.is_symlink() or not path.is_file():
        raise OSError
    with path.open("rb") as stream:
        before = os.fstat(stream.fileno())
        raw = stream.read(_MAX_BYTES + 1)
        after = os.fstat(stream.fileno())
    if len(raw) > _MAX_BYTES or len(raw) != before.st_size or (
            before.st_mtime_ns != after.st_mtime_ns or before.st_size != after.st_size):
        raise ValueError
    counter = json.loads(raw)["stats"]["minecraft:custom"]["minecraft:damage_blocked_by_shield"]
    if type(counter) is not int or not 0 <= counter <= 2**31 - 1:
        raise ValueError
    return before.st_mtime_ns, counter


class ShieldStats:
    """One sampler per controller. Never send commands or expose paths or UUIDs."""

    def __init__(self):
        self._directory = os.getenv("MCBARATONE_STATS_DIR")
        self._next = 0.0
        self._previous = None
        self._failure = None

    def _unavailable(self, reason):
        self._previous = None
        if self._failure != reason:
            observability.emit_diagnostic("shield_damage", status="unavailable", reason=reason)
            self._failure = reason

    def sample(self, state: Mapping) -> None:
        if not self._directory:
            return
        now = time.monotonic()
        if now < self._next:
            return
        self._next = now + _POLL
        try:
            if not isinstance(state, Mapping) or state.get("snapshot_valid") is False:
                raise ValueError
            value = state.get("entity_uuid")
            if not isinstance(value, str) or str(UUID(value)) != value.lower():
                raise ValueError
            world = WorldIdentity.from_state(state).stable_hash
            if not world:
                raise ValueError
            identity = (world, value.lower())
        except (TypeError, ValueError, OverflowError, RecursionError):
            self._unavailable("invalid_identity")
            return
        try:
            stamp, total = _read_counter(Path(self._directory) / (identity[1] + ".json"))
        except OSError:
            self._unavailable("stats_unreadable")
            return
        except (TypeError, ValueError, KeyError, RecursionError, OverflowError):
            self._unavailable("invalid_stats")
            return
        saved = stamp / 1e9
        if not 0 <= time.time() - saved <= _MAX_AGE:
            self._unavailable("stale_or_future_save")
            return

        previous = self._previous
        self._previous = identity, stamp, total
        self._failure = None
        fields = dict(total_tenths=total, saved_at=saved)
        if previous is None:
            fields.update(status="baseline")
        elif identity != previous[0]:
            fields.update(status="reset", reason="identity_changed")
        elif stamp < previous[1] or total < previous[2]:
            fields.update(status="reset", reason="counter_or_save_rollback")
        elif stamp == previous[1]:
            if total == previous[2]:
                return
            fields.update(status="reset", reason="ambiguous_save_time")
        else:
            fields.update(status="measured", blocked_hp=(total - previous[2]) / 10,
                          from_saved_at=previous[1] / 1e9)
        observability.emit_diagnostic("shield_damage", **fields)
