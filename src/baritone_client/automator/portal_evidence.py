"""Dimension-local evidence for persisted Nether portal coordinates."""

from collections.abc import Mapping

from ..common.tasks import PlayerDeathDetected, SurvivalRecoveryRequired
from .state_manager import Phase


def _dimension(value):
    return {
        "overworld": "overworld", "minecraft:overworld": "overworld",
        "nether": "the_nether", "the_nether": "the_nether", "minecraft:the_nether": "the_nether",
    }.get(str(value).lower())


def _valid(payload):
    return (isinstance(payload, Mapping) and not payload.get("error")
            and payload.get("success") is not False and payload.get("status") != "error")


def _live_dimension(state):
    if _valid(state) and not state.get("is_dead"):
        return _dimension(state.get("dimension"))
    return None


def portal_locations(evidence):
    """Only match persisted locations, never an uncommitted handler claim."""
    dimension = _live_dimension(evidence.state)
    if not dimension:
        return ()
    groups = (evidence.custom("locations", "nether_portal"), evidence.custom("nether_portal"),
              evidence.manager.get_phase_payload(Phase.NETHER_AND_BLAZE).get("portal_pair"))
    locations = {}
    for group in groups:
        for row in group if isinstance(group, list) else [group]:
            if not isinstance(row, Mapping) or _dimension(row.get("dimension")) != dimension:
                continue
            xyz = tuple(row.get(key) for key in "xyz")
            if any(type(n) is not int for n in xyz):
                continue
            tags = row.get("tags")
            active = isinstance(tags, list) and "active" in tags
            locations[xyz] = locations.get(xyz, False) or active
    return tuple(sorted(locations, key=lambda xyz: not locations[xyz]))


def _probes(origin):
    # An adopted portal may name the interior itself. A constructed one
    # names a corner of its frame, one across AND one up from the interior.
    x, y, z = origin
    yield origin, None
    for dy in (1, 0, -1):
        for step in (1, -1):
            yield (x + step, y + dy, z), "x"
            yield (x, y + dy, z + step), "z"
        if dy:
            yield (x, y + dy, z), None


def portal_verified(evidence):
    """Require fresh, loaded portal material next to a saved point on its plane."""
    dispatch = evidence.client.transport.dispatch
    observations = {}
    for origin in portal_locations(evidence):
        for pos, axis in _probes(origin):
            if pos not in observations:
                try:
                    raw = dispatch("get_block", dict(zip("xyz", pos)))
                    block = evidence._unwrap(raw)
                except (PlayerDeathDetected, SurvivalRecoveryRequired):
                    raise
                except (OSError, RuntimeError, ValueError):
                    raw, block = {}, {}
                if (not _valid(raw) or not _valid(block) or block.get("loaded") is not True
                        or not block.get("id") or block["id"] == "minecraft:void_air"):
                    evidence.unreadable_positions.append(pos)
                    block = {}
                observations[pos] = block
            block = observations[pos]
            if block.get("id") != "minecraft:nether_portal":
                continue
            state = block.get("state")
            actual = state.get("axis") if isinstance(state, Mapping) else None
            if actual not in ("x", "z") or (axis and axis != actual):
                continue
            raw = dispatch("get_state", {})
            return (_valid(raw) and _live_dimension(evidence._unwrap(raw))
                    == _live_dimension(evidence.state))
    return False
