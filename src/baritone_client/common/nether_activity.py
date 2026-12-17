"""Name the Nether activity each death interrupted.

Blaze hunts ``mark`` what they are doing; the phase executor's death handler
and the scheduler's opportunity runner call ``emit_death_context``, which
pairs the death with the latest mark and its distances to the nearest portal,
fortress and spawner. Held in memory only: a restart forgets the mark, and the
death then reads ``unknown``.
"""

from __future__ import annotations

import math
import time
from typing import Any, Mapping, Optional

from ..observability import emit_diagnostic

#: A mark older than this no longer explains a death.
FRESH_SECONDS = 1800.0

_LAST = {"activity": None, "at": None, "spawner": None, "target": None}


def _cell(value: Any) -> Optional[list]:
    if isinstance(value, Mapping):
        value = [value.get(axis) for axis in "xyz"]
    if isinstance(value, (list, tuple)) and len(value) == 3 and all(
            type(v) in (int, float) and math.isfinite(v) for v in value):
        return [math.floor(v) for v in value]
    return None


def mark(activity: str, *, spawner=None, target=None) -> None:
    """Remember the current Nether activity; never raises, never calls the bridge."""
    try:
        _LAST.update(activity=str(activity), at=time.time(), spawner=_cell(spawner), target=_cell(target))
        emit_diagnostic("nether_activity", activity=_LAST["activity"], spawner=_LAST["spawner"],
                        target=_LAST["target"])
    except Exception:
        pass


def _nearest(state, category: str, here) -> Optional[float]:
    rows = state.get_locations(category).get(category, []) if state is not None else []
    distances = [math.dist(here, cell) for row in rows if isinstance(row, Mapping)
                 and "nether" in str(row.get("dimension", "")).lower()
                 for cell in [_cell(row)] if cell is not None]
    return round(min(distances), 1) if distances else None


def emit_death_context(client, state) -> None:
    """Emit ``nether_death_context`` for a death in the Nether; never raises."""
    try:
        try:
            from .nether import _unwrap

            snapshot = _unwrap(client.transport.dispatch("get_state", {}))
        except Exception:
            snapshot = {}
        dimension = str(snapshot.get("dimension") or "").lower()
        now = time.time()
        age = now - _LAST["at"] if _LAST["at"] is not None else None
        fresh = age is not None and age < FRESH_SECONDS
        # Only top-level death recovery respawns, so a known dimension is
        # where the bot died. A fresh mark stands in only for an unknown one.
        if dimension and "nether" not in dimension:
            _clear()
            return
        if not dimension and not fresh:
            return
        here = _cell(snapshot.get("block_position", snapshot.get("position")))
        spawner = _LAST["spawner"]

        def distance(finder):
            try:
                return finder() if here is not None else None
            except Exception:
                return None

        emit_diagnostic(
            "nether_death_context",
            activity=_LAST["activity"] if fresh else "unknown",
            activity_age_s=round(age, 1) if age is not None else None,
            spawner=spawner, target=_LAST["target"],
            dimension=dimension or None, death_pos=here,
            d_portal=distance(lambda: _nearest(state, "nether_portal", here)),
            d_fortress=distance(lambda: _nearest(state, "nether_fortress", here)),
            d_spawner=distance(lambda: round(math.dist(here, spawner), 1) if spawner else None),
        )
        # A later death, perhaps in the overworld after respawning, is not
        # explained by the activity this one interrupted.
        _clear()
    except Exception:
        pass


def _clear() -> None:
    _LAST.update(activity=None, at=None, spawner=None, target=None)


def emit_if_death(exc: BaseException, client, state) -> None:
    """``emit_death_context`` for a death a caller is about to swallow."""
    from .tasks import PlayerDeathDetected

    if isinstance(exc, PlayerDeathDetected):
        emit_death_context(client, state)
