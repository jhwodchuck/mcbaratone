"""Which animals live in the home pen, so that no hunt kills them.

A pen only keeps a breeding stock if the bot's own hunts leave it alone.
Every food and loot hunt picks its target through ``find_entity_by_type``
or the starvation search's ``select_target``; both ask ``penned`` first.

The pen's position is in the checkpoint, which the hunts never see, so the
scheduler hands it over on every observation (``remember``). Hostile mobs
inside the pen are still fair game: only the farm animals are kept.
"""

from __future__ import annotations

import math
from typing import Any, Dict, Mapping, Optional, Sequence, Tuple

from .combat_targeting import normalize_mob_type

#: Farm animals a pen keeps, by exact registry path (``pig`` is not ``piglin``).
FARM_ANIMALS = frozenset({"pig", "cow", "mooshroom", "sheep", "chicken", "rabbit", "goat"})

Origin = Tuple[int, int, int]

#: id(client) -> (client, pen origin, pen size). The client is held so its id is never reused.
_PENS: Dict[int, Tuple[Any, Origin, int]] = {}


def remember(client: Any, origin: Optional[Sequence[int]], size: int) -> None:
    """Record (or, with no origin, forget) the pen whose animals are kept."""
    if origin is None:
        _PENS.pop(id(client), None)
        return
    _PENS[id(client)] = (client, (int(origin[0]), int(origin[1]), int(origin[2])), int(size))


def pen_of(client: Any) -> Optional[Tuple[Origin, int]]:
    entry = _PENS.get(id(client))
    return None if entry is None else (entry[1], entry[2])


def _position(entity: Mapping[str, Any]) -> Optional[Tuple[float, float, float]]:
    pos = entity.get("position")
    source = pos if isinstance(pos, Mapping) else entity
    try:
        return float(source["x"]), float(source["y"]), float(source["z"])
    except (KeyError, TypeError, ValueError):
        return None


def inside(origin: Origin, size: int, entity: Mapping[str, Any], *, ring: bool = False) -> bool:
    """Whether ``entity`` stands in the pen's yard (or, with ``ring``, its fence line too).

    The open gate is a ring cell: an animal standing in it is still the pen's.
    """
    position = _position(entity)
    if position is None:
        return False
    ox, oy, oz = origin
    edge = 0 if ring else 1
    x, z = math.floor(position[0]), math.floor(position[2])
    return (ox + edge <= x <= ox + size - 1 - edge and oz + edge <= z <= oz + size - 1 - edge
            and oy <= position[1] <= oy + 3)


def penned(client: Any, entity: Mapping[str, Any]) -> bool:
    """A farm animal in this client's pen: never a hunt target."""
    pen = pen_of(client)
    if pen is None or not isinstance(entity, Mapping):
        return False
    if normalize_mob_type(entity.get("type")) not in FARM_ANIMALS:
        return False
    return inside(pen[0], pen[1], entity, ring=True)


__all__ = ["FARM_ANIMALS", "inside", "pen_of", "penned", "remember"]
