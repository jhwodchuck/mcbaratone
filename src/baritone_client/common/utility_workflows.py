"""Allow-listed controller operations with explicit targets and observed results."""

from __future__ import annotations

from types import SimpleNamespace

from .utility_blocks import FAMILIES, response_data
from .utility_interactions import _inventory, place_on_face, wait_for_block
from .utility_redstone import (
    set_repeater_delay,
    set_comparator_mode,
    set_daylight_mode,
    pulse_button,
    toggle_lever,
)
from .inventory import select_item

RECIPES = {"anvil", "cartography_table", "grindstone", "loom", "smithing_table", "stonecutter"}
STORES = {
    "chest",
    "trapped_chest",
    "copper_chest",
    "barrel",
    "ender_chest",
    "hopper",
    "dropper",
    "dispenser",
    "shulker_box",
}
RAILS = {"rail", "powered_rail", "activator_rail", "detector_rail"}
DISPLAY = {
    "chiseled_bookshelf": "bookshelf",
    "decorated_pot": "pot",
    "jukebox": "jukebox",
    "bell": "bell",
    "lectern": "lectern",
    "note_block": "note_pitch",
    "lodestone": "compass",
    "copper_golem_statue": "statue",
    "sign": "sign",
    "hanging_sign": "hanging_sign",
}
CONTROLS = {
    "repeater": (set_repeater_delay, "delay"),
    "comparator": (set_comparator_mode, "mode"),
    "daylight_detector": (set_daylight_mode, "inverted"),
    "lever": (toggle_lever, "powered"),
    "button": (pulse_button, None),
}
CHECKS = {
    "observe_hopper",
    "check_power",
    "diagnose",
    "validate",
    "observe_growth",
    "observe_transition",
    "inspect",
}
HAND_FREE = {
    "craft",
    "lock",
    "trade",
    "route",
    "sort",
    "observe_hopper",
    "switch_assert",
    "switch_sequence",
    "crafter_cycle",
    "configure",
    "mount",
    "travel",
    "activate",
}


def _hand_free(client):
    slots = _inventory(client)
    empty = next((s["slot"] for s in slots[:9] if not s["count"]), None)
    if empty is None:
        raise ValueError("Need an empty hotbar slot")
    client.transport.dispatch("select_slot", {"slot": empty})
    snap = response_data(client.transport.dispatch("get_inventory", {}))
    if (
        not snap
        or snap.get("snapshot_valid") is not True
        or snap.get("selected_slot") != empty
        or snap["inventory"][empty]["count"] != 0
    ):
        raise RuntimeError("Empty hand not confirmed")


def _configure(client, job, *, guard):
    family = job["family"]
    function, key = CONTROLS[family]
    params = {key: job[key]} if key else {}
    if family == "lever" and type(params["powered"]) is not bool:
        raise ValueError("Supply an explicit powered state")
    guard()
    result = function(client, *job["position"], **params)
    if not result or result.get("verified") is not True:
        raise RuntimeError("Control change unverified")
    return result


def _place(client, job, *, guard):
    item, face = job.get("item"), job.get("support_face")
    state = job.get("expected_state", {})
    if (
        item not in FAMILIES[job["family"]].ids
        or "_wall_" in item
        or job["family"] == "cauldron"
        and item != "minecraft:cauldron"
        or face not in {"up", "down", "north", "east", "south", "west"}
        or not isinstance(state, dict)
        or not all(isinstance(k, str) and isinstance(v, str) for k, v in state.items())
    ):
        raise ValueError("Require a placeable family item, support face and string state properties")
    position = job["position"]
    before = response_data(client.transport.dispatch("get_block", dict(zip("xyz", position))))
    if (
        not before
        or before.get("loaded") is not True
        or before.get("id") not in {"minecraft:air", "minecraft:cave_air", "minecraft:void_air"}
    ):
        raise ValueError("Placement requires observed air")

    def count():
        return sum(row["count"] for row in _inventory(client) if row["id"] == item)

    available = count()
    guard()
    if not available or not select_item(client, item, allow_swap=False):
        raise ValueError("Placement requires the exact item in the hotbar")
    guard()
    block = place_on_face(client, position, item, face, expected_state=state)
    if count() != available - 1:
        raise RuntimeError("Placement cost unconfirmed")
    return {"verified": True, "evidence": block, "consumed": 1}


def _inspect(client, job, *, guard):
    requested = job.get("block_id")
    if requested not in FAMILIES[job["family"]].ids:
        raise ValueError("Unknown block variant")
    guard()
    row = wait_for_block(client, job["position"], requested, state=job.get("expected_state"), polls=1)
    return {"verified": True, "evidence": row}


def runner(job):
    """Resolve only supported combinations. A job can never select an arbitrary route."""
    family, action = job["family"], job["action"]
    if family not in FAMILIES:
        raise ValueError("Unknown utility family")
    if action == "inspect":
        return _inspect
    if family == "tnt":
        raise ValueError("Only inspection is available for this family")
    if action == "place" and family not in {"end_portal_frame", "sign", "hanging_sign", "sponge"}:
        return _place
    if action == "configure" and family in CONTROLS:
        return _configure
    if action == "craft" and family in RECIPES:
        from .utility_recipes import run_recipe

        return run_recipe
    if action in {"route", "sort", "observe_hopper"} and family in STORES:
        from .utility_logistics import run_logistics

        if action != "observe_hopper" or family == "hopper":
            return run_logistics
    if action in {"validate", "build", "mount", "dismount", "ride", "travel"} and family in RAILS:
        from .utility_rail import run_rail

        return run_rail
    if action in {"process", "collect"} and family in {
        "campfire",
        "soul_campfire",
        "composter",
        "cauldron",
    }:
        from .utility_production import run_production

        return run_production
    if action in {"assign", "trade", "lock"}:
        from .villager import VILLAGER_WORKSTATIONS
        from .utility_villagers import run_villager

        if "minecraft:" + family in VILLAGER_WORKSTATIONS.values():
            return run_villager
    if (
        action == "crafter_cycle"
        and family == "crafter"
        or action in {"switch_assert", "switch_sequence"}
        and family == "lever"
        or action in {"diagnose", "place_blueprint"}
    ):
        from .utility_circuits import run_circuit

        return run_circuit
    if family in DISPLAY and action == ("edit" if family in {"sign", "hanging_sign"} else "use"):
        from .utility_displays import run_display

        return run_display
    if action in {"activate", "check_power", "build_frame"} and family in {"beacon", "conduit"}:
        from .utility_beacons import run_beacon

        return run_beacon
    if (
        action == "observe_transition"
        or action == "absorb"
        and family == "sponge"
        or action in {"hydrate", "observe_growth"}
        and family == "dried_ghast"
        or action == "charge"
        and family == "respawn_anchor"
    ):
        from .utility_environment import run_environment

        return run_environment
    raise ValueError("Unsupported utility action for this family")


def execute(client, job, *, guard):
    """Recheck safety at every mutation, including individual menu clicks."""
    fn = runner(job)
    guard()
    original = client.transport

    def dispatch(route, payload, **kwargs):
        if route not in {
            "get_block",
            "get_inventory",
            "get_version",
            "get_dimension",
            "get_entities",
            "get_screen",
            "get_state",
            "find_blocks",
        }:
            guard()
        return original.dispatch(route, payload, **kwargs)

    checked = SimpleNamespace(transport=SimpleNamespace(dispatch=dispatch))
    action, family = job["action"], job["family"]
    if action == "observe_transition" and job["expected_before"]["id"] not in FAMILIES[family].ids:
        raise ValueError("Initial block must belong to the requested family")
    if action in {"use", "edit"}:
        if "kind" in job and job["kind"] != DISPLAY[family]:
            raise ValueError("Display kind does not match family")
        job = {**job, "kind": DISPLAY[family]}
    if (
        action in HAND_FREE
        and not (action == "activate" and family == "conduit")
        or action == "check_power"
        and family == "beacon"
    ):
        _hand_free(checked)
    if action == "charge" and not select_item(checked, "minecraft:glowstone", allow_swap=True):
        raise ValueError("Missing glowstone")
    if action == "place_blueprint":
        blocks = job["blocks"]
        if (
            not blocks
            or blocks[0]["position"] != job["position"]
            or blocks[0]["item"] not in FAMILIES[family].ids
        ):
            raise ValueError("Blueprint origin mismatch")
    result = fn(checked, job, guard=guard)
    if not isinstance(result, dict) or result.get("verified") is not True:
        raise RuntimeError("Unconfirmed utility outcome")
    return result
