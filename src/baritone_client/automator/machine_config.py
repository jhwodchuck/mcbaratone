"""Read local, world-bound home machine permissions after checkpoint restore."""

import json
import logging
from pathlib import Path

KEYS = frozenset({"cane_machine", "crafter_machine", "iron_farm_work", "xp_farm"})
_FIELDS = {
    "cane_machine": {"origin"},
    "crafter_machine": {"origin", "recipe"},
    "iron_farm_work": {"approved_output", "farm_location", "structure_witnesses"},
    "xp_farm": {"target_level"},
}
log = logging.getLogger(__name__)


def _position(value):
    return (isinstance(value, list) and len(value) == 3 and all(type(n) is int for n in value)
            and -64 <= value[1] <= 319 and max(abs(value[0]), abs(value[2])) < 30_000_000)


def reserved_sites(state, own_key):
    """Keep adjacent stands clear, including when a built machine is paused."""
    yield from _sites(getattr(state, "custom_data", None) or {}, own_key)


def _sites(data, own_key):
    for key in ("cane_machine", "crafter_machine", "iron_farm_work"):
        entry = data.get(key)
        if not isinstance(entry, dict) or key == own_key:
            continue
        pos = entry.get("approved_output" if key == "iron_farm_work" else "origin")
        if _position(pos):
            x, _, z = pos
            yield x - 2, z - 2, x + 2, z + (3 if key == "cane_machine" else 2)


def _unique(pairs):
    if len(dict(pairs)) != len(pairs):
        raise ValueError("duplicate JSON keys")
    return dict(pairs)


def _validated(raw, signature, data):
    if not isinstance(raw, dict) or set(raw) - KEYS - {"world_signature"}:
        raise ValueError("unknown home machine settings")
    if not isinstance(signature, str) or not signature or raw.get("world_signature") != signature:
        raise ValueError("current world signature unavailable or different")
    proposed = {}
    for key in KEYS.intersection(raw):
        settings = raw[key]
        if not isinstance(settings, dict) or set(settings) - _FIELDS[key] - {"enabled"}:
            raise ValueError(f"invalid {key} parameters")
        if settings.get("enabled") is False:
            continue
        if settings.get("enabled") is not True:
            raise ValueError(f"{key} needs a boolean enabled field")
        previous = data.get(key, {})
        if not isinstance(previous, dict):
            raise ValueError(f"unreadable {key} ledger")
        if key in ("cane_machine", "crafter_machine") and "origin" in settings:
            if not _position(settings.get("origin")):
                raise ValueError(f"{key} needs integer XYZ coordinates")
            if "origin" in previous and previous["origin"] != settings["origin"]:
                raise ValueError(f"refusing to move an existing {key} ledger")
        if key == "crafter_machine" and settings.get("recipe") not in ("gold_ingot", "iron_ingot", "hay_block"):
            raise ValueError("unsupported crafter recipe")
        if key == "xp_farm":
            level = settings.get("target_level", 33)
            if type(level) is not int or not 1 <= level <= 33:
                raise ValueError("invalid XP target")
        if key == "iron_farm_work":
            if not _position(settings.get("approved_output")):
                raise ValueError("explicit iron output approval required")
            if "farm_location" in settings or "structure_witnesses" in settings:
                if not _position(settings.get("farm_location")) or not isinstance(settings.get("structure_witnesses"), dict):
                    raise ValueError("incomplete iron site")
        proposed[key] = {k: v for k, v in previous.items() if k not in _FIELDS[key]}
        if key in ("cane_machine", "crafter_machine") and "origin" not in settings and "origin" in previous:
            proposed[key]["origin"] = previous["origin"]  # a site the controller chose (machine_sites)
        proposed[key].update(settings)
    for key in proposed.keys() - {"xp_farm"}:
        own = next(_sites({key: proposed[key]}, None), None)
        if own is None:
            continue  # the controller will choose a site clear of the others
        x1, z1, x2, z2 = own
        for left, top, right, bottom in _sites({**data, **proposed}, key):
            if x1 <= right and x2 >= left and z1 <= bottom and z2 >= top:
                raise ValueError("overlapping machine sites")
    return proposed


def configure_machines(state, identity):
    """Checkpoint data stores progress. Only local settings authorize a job."""
    data = getattr(state, "custom_data", None)
    if not isinstance(data, dict):
        return
    for key in KEYS:
        if isinstance(data.get(key), dict):
            data[key]["enabled"] = False
    directory = getattr(state, "checkpoint_dir", None)
    if not isinstance(directory, (str, Path)):
        return
    path = Path(directory) / "home_machines.json"
    try:
        with path.open("rb") as stream:
            payload = stream.read(65537)
        if len(payload) > 65536:
            raise ValueError("settings exceed 64 KiB")
        if getattr(identity, "strength", None) != "strong":
            raise ValueError("world needs a seed and a name or endpoint")
        raw = json.loads(payload, object_pairs_hook=_unique)
        data.update(_validated(raw, getattr(identity, "stable_hash", None), data))
    except FileNotFoundError:
        return
    except (OSError, ValueError, RecursionError) as exc:
        log.warning("Home machines disabled (%s)", exc)


def checkpoint_data(data):
    """Persist the evidence ledger without granting a future run permission."""
    result = dict(data)
    for key in KEYS:
        if isinstance(data.get(key), dict):
            result[key] = {**data[key], "enabled": False}
    return result
