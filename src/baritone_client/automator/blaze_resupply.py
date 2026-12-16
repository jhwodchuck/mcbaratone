"""Service a World Unlock blaze shortage through the supervised Nether route."""

from ..common import TaskResult
from ..common.inventory import get_inventory
from ..common.tasks import PlayerDeathDetected, SurvivalRecoveryRequired
from .expedition_observation import observed_data, verified_active_portal
from ..observability import emit_diagnostic

_REQUEST = "world_unlock_blaze_resupply"


def request_resupply(state, rods_needed: int) -> None:
    """Remember the total rod target after a verified shortage and bank check."""
    if type(rods_needed) is not int or not 1 <= rods_needed <= 6:
        raise ValueError("Eye resupply requires a total of one to six blaze rods")
    state.custom_data[_REQUEST] = rods_needed


def pending(state) -> bool:
    target = state.custom_data.get(_REQUEST)
    return type(target) is int and 1 <= target <= 6


def clear_resupply(state) -> None:
    """Clear a request when live progress has removed the need for rods."""
    state.custom_data.pop(_REQUEST, None)


def requires_trip(client, state, signals) -> bool:
    """A re-verified active portal can retire an obsolete gold hold."""
    if not pending(state):
        return False
    if (signals.observed and signals.inventory_observed and state.custom_data.get("end_portal")
            and signals.dimension in ("minecraft:overworld", "overworld")):
        try:
            snapshot = observed_data(client.transport.dispatch("get_state", {}))
            if snapshot and verified_active_portal(client, state, snapshot):
                clear_resupply(state)
                return False
        except (PlayerDeathDetected, SurvivalRecoveryRequired):
            raise
        except Exception:
            # A failed optional observation cannot release an existing gate.
            return True
    return True


def _dimension(client) -> str:
    snapshot = observed_data(client.transport.dispatch("get_state", {}))
    if not snapshot:
        return ""
    if snapshot.get("is_dead") or float(snapshot.get("health", 20) or 0) <= 0:
        raise PlayerDeathDetected("Player died during blaze resupply")
    return str(snapshot.get("dimension", "")).lower().removeprefix("minecraft:")


def _needs(client):
    from .gameplay_plan import eye_needs

    inventory = get_inventory(client)
    return eye_needs(
        inventory.get("minecraft:ender_eye", 0),
        inventory.get("minecraft:ender_pearl", 0),
        inventory.get("minecraft:blaze_powder", 0),
        inventory.get("minecraft:blaze_rod", 0),
    )


def service_resupply(client, state) -> TaskResult | None:
    """Resolve a request, or report an ordinary failure to the objective's retry policy."""
    if not pending(state):
        return None
    dimension = _dimension(client)
    if dimension == "the_end":
        state.custom_data.pop(_REQUEST, None)
        return None

    from .phases.nether_prep import NetherAndBlazeHandler

    handler = NetherAndBlazeHandler()
    if dimension in ("the_nether", "nether"):
        # An interrupted trip must finish its return before another departure.
        return _finish_resupply(client, state, handler, dimension)
    if dimension != "overworld":
        return TaskResult.fail("Blaze resupply requires a verified dimension")

    needs = _needs(client)
    if not needs.rods_missing:
        state.custom_data.pop(_REQUEST, None)
        return None
    request_resupply(state, needs.rods_needed)
    emit_diagnostic("nether_attempt", blaze_rods=needs.rods_needed - needs.rods_missing, goal="WORLD_UNLOCK")
    result = handler.resupply(client, state, needs.rods_needed)
    return _finish_resupply(client, state, handler, _dimension(client), result)


def _finish_resupply(client, state, handler, dimension, result=None):
    if dimension in ("the_nether", "nether"):
        handler.return_from_expedition(client, state)
        dimension = _dimension(client)
    if dimension != "overworld":
        return TaskResult.fail("Could not verify an Overworld return from blaze resupply")

    needs = _needs(client)
    if not needs.rods_missing:
        state.custom_data.pop(_REQUEST, None)
        return None
    request_resupply(state, needs.rods_needed)
    if result is not None and not result.success:
        return TaskResult.fail(result.reason)
    return TaskResult.fail("Verified inventory still lacks blaze supply for Eyes of Ender")
