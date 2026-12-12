"""Bring a farm worker to a planned plot site before its terrain is judged."""

from __future__ import annotations

from math import hypot, isfinite
from typing import Any, Sequence
from .home_surface import protect_home_route
from .tasks import PlayerDeathDetected, SurvivalRecoveryRequired
from .water_hazards import FENCE_RADIUS, drowning_spots


#: `get_view` only reports a small cube around the player, so a planned site
#: can only be resolved to terrain once the worker is standing near it.
CANDIDATE_VIEW_DISTANCE = 6.0
#: Candidates sit within the siting radius of base, so from base this is a
#: short walk; a site that cannot be reached in this time is a poor site.
CANDIDATE_TRAVEL_TIMEOUT = 60


def _fenced(spots, x, z):
    return any(hypot(x - hx, z - hz) <= FENCE_RADIUS for hx, _, hz in spots)


def farm_site_fenced(state: Any, target: Sequence[int]) -> bool:
    """Filter optional farm destinations before site selection or inspection."""
    return _fenced(drowning_spots(state, repeated_only=True), target[0], target[2])


def farm_position_fenced(client, x, z):
    return _fenced(getattr(client, "_repeated_drowning_spots", ()), x, z)


def _farm_trip(client, move, *coordinates, **kwargs):
    """Fence only this goal. Defense, surfacing and return routes stay independent."""
    spots = getattr(client, "_repeated_drowning_spots", ())
    if not spots:
        return move(client, *coordinates, **kwargs)
    x, z = coordinates[0], coordinates[-1]
    if _fenced(spots, x, z):
        print(f"FARM: skipping destination {(x, z)} near repeated drownings")
        return False

    # A trip starting inside a fence may walk out, but may not move closer
    # to the hazard or walk back into it after reaching the perimeter.
    previous = {}

    def safe(live):
        here = live["block_position"]
        for spot in spots:
            distance = hypot(here["x"] - spot[0], here["z"] - spot[2])
            if distance <= FENCE_RADIUS and distance < previous.get(spot, 0):
                print(f"FARM: stopping route at the drowning fence around {spot}")
                surface_if_wet(client, live)
                return False
            previous[spot] = distance
        return True

    return move(client, *coordinates, route_guard=safe, **kwargs)


def surface_if_wet(client, live):
    """A bare cancellation after a late poll could strand the player underwater."""
    from .combat import _head_block_is_water, _player_is_in_water, _surface_after_aquatic_hunt

    if _player_is_in_water(client, live) or _head_block_is_water(client, live):
        _surface_after_aquatic_hunt(client, timeout=12.0)


def farm_goto(client, x, y, z, *, traveler=None, **kwargs):
    """Use the supervised farm guard for harvest, irrigation and planting trips."""
    from .navigation import goto

    return _farm_trip(client, traveler or goto, x, y, z, **kwargs)


def horizontal_distance(client: Any, target: Sequence[int]) -> float:
    """Horizontal distance from the worker to a point, NaN when unknown."""
    try:
        snapshot = client.transport.dispatch("get_state", {})
        position = snapshot.get("block_position", snapshot.get("position", {})) or {}
        return hypot(
            float(position["x"]) - float(target[0]),
            float(position["z"]) - float(target[2]),
        )
    except (PlayerDeathDetected, SurvivalRecoveryRequired):
        raise
    except Exception:
        return float("nan")


def approach_candidate(client: Any, candidate: Sequence[int]) -> bool:
    """Walk to a planned site so its terrain is inside the observed view.

    Siting used to resolve the candidate from wherever the worker stood. The
    view is a few blocks around the player, so every site further away read
    as "no tillable ground" and was blacklisted. A worker hundreds of blocks
    from base rejected every site around it that way, then held progression
    for weeks waiting on a farm it could never site.
    """
    if farm_position_fenced(client, candidate[0], candidate[2]):
        return False
    separation = horizontal_distance(client, candidate)
    if not isfinite(separation):
        return False
    if separation <= CANDIDATE_VIEW_DISTANCE:
        return True
    try:
        anchor = getattr(client, "_protected_home_anchor", None)
        return bool(_surface_candidate_trip(client, int(candidate[0]),
                                            int(anchor[1] if anchor else candidate[1]),
                                            int(candidate[2])))
    except (PlayerDeathDetected, SurvivalRecoveryRequired):
        raise
    except Exception:
        return False


@protect_home_route(surface_work=True)
def _surface_candidate_trip(client, x, y, z):
    from .navigation import goto_xz

    return _farm_trip(client, goto_xz, x, z, timeout=CANDIDATE_TRAVEL_TIMEOUT,
                      tolerance=CANDIDATE_VIEW_DISTANCE - 2)


__all__ = [
    "CANDIDATE_TRAVEL_TIMEOUT",
    "CANDIDATE_VIEW_DISTANCE",
    "approach_candidate",
    "farm_goto",
    "farm_position_fenced",
    "farm_site_fenced",
    "horizontal_distance",
    "surface_if_wet",
]
