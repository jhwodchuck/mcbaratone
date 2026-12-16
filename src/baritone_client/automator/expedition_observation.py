"""Read-only evidence shared by expedition admission and execution."""

from ..world_identity import WorldIdentity
from .state_manager import Phase, StateManager


def observed_data(response) -> dict | None:
    if not isinstance(response, dict):
        return None
    data = response.get("data", response)
    for layer in (response, data):
        if (
            not isinstance(layer, dict)
            or layer.get("success", True) is not True
            or layer.get("error")
            or layer.get("snapshot_valid") is False
            or str(layer.get("status", "")).lower() in ("error", "failed", "failure")
        ):
            return None
    return data


def expedition_identity(state: StateManager, snapshot: dict) -> WorldIdentity | None:
    """Use a configured seed only for the live server pinned during this run."""
    data = observed_data(snapshot)
    if not data:
        return None
    try:
        live = WorldIdentity.from_state(data)
    except (TypeError, ValueError, OverflowError):
        return None
    bound = getattr(state, "bound_world_identity", None)
    if live.seed is not None:
        if live.strength != "strong":
            return None
        # Integrated worlds report seed and name. The controller also records
        # the bridge endpoint, which must not change the proof hash mid-trip.
        if bound and bound.strength == "strong":
            if not bound.matches(live):
                return None
            if live.world_name and live.world_name == bound.world_name and not live.server_address:
                return bound
        return live

    scope = getattr(state, "_expedition_seed_scope", None)
    if (not scope or not bound or not live.server_address
            or not scope.server_address or not bound.server_address
            or scope.strength != "strong" or scope.stable_hash != bound.stable_hash
            or not scope.matches(live)):
        return None
    return scope


def verified_active_portal(client, state: StateManager, snapshot: dict) -> bool:
    if snapshot.get("dimension") not in ("overworld", "minecraft:overworld"):
        return False
    bound = getattr(state, "bound_world_identity", None)
    if not bound or bound.strength != "strong":
        return False
    payload = state.get_phase_payload(Phase.WORLD_UNLOCK)
    eyes = payload.get("eyes_ready")
    stronghold = payload.get("stronghold_coords")
    portal = state.custom_data.get("end_portal")
    if (
        type(eyes) is not int or eyes < 12
        or not isinstance(stronghold, (list, tuple)) or len(stronghold) != 2
        or any(type(coord) is not int for coord in stronghold)
        or stronghold != state.custom_data.get("stronghold_coords")
        or not isinstance(portal, (list, tuple)) or len(portal) != 3
        or any(type(coord) is not int for coord in portal)
    ):
        return False
    live = expedition_identity(state, snapshot)
    if not live or not bound.matches(live) or not (
        (bound.world_name and live.world_name)
        or (bound.server_address and live.server_address)
    ):
        return False
    block = observed_data(client.transport.dispatch(
        "get_block", dict(zip(("x", "y", "z"), portal)),
    ))
    return (
        block is not None
        and block.get("loaded") is True
        and block.get("id") == "minecraft:end_portal"
    )
