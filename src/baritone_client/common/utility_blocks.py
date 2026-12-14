"""Vanilla utility-block IDs and observed bridge workflows.

IDs describe block-state registry entries, not guaranteed behavior in a given
world. Command acceptance is never treated as a world effect.
"""

from dataclasses import dataclass
from typing import Any, Dict, Iterable, Mapping, Optional, Tuple


@dataclass(frozen=True)
class BlockFamily:
    name: str
    ids: Tuple[str, ...]
    operation: str
    verification: str
    detection: str = "find_blocks (loaded chunks; bounded scan)"
    inspection: str = "get_block (id and state)"
    placement: str = "place_block (attempt; verify with get_block)"
    interaction: str = "interact_block (attempt; inspect screen/state)"


_WOOD = "oak spruce birch jungle acacia dark_oak mangrove cherry pale_oak bamboo crimson warped".split()
_COLORS = "white orange magenta light_blue yellow lime pink gray light_gray cyan purple blue brown green red black".split()
_AGES = [wax + age for wax in ("", "waxed_") for age in ("", "exposed_", "weathered_", "oxidized_")]
_VARIANTS = {
    "bed": [f"{color}_bed" for color in _COLORS],
    "shulker_box": ["shulker_box", *(f"{color}_shulker_box" for color in _COLORS)],
    "anvil": ["anvil", "chipped_anvil", "damaged_anvil"],
    "cauldron": ["cauldron", "water_cauldron", "lava_cauldron", "powder_snow_cauldron"],
    "redstone_torch": ["redstone_torch", "redstone_wall_torch"],
    "weighted_pressure_plate": ["light_weighted_pressure_plate", "heavy_weighted_pressure_plate"],
}
for _name in ("copper_chest", "copper_bulb", "copper_golem_statue", "lightning_rod"):
    _VARIANTS[_name] = [age + _name for age in _AGES]
for _name in ("sign", "hanging_sign"):
    _VARIANTS[_name] = [f"{wood}_{wall}{_name}" for wood in _WOOD for wall in ("", "wall_")]
for _name in ("button", "pressure_plate"):
    _VARIANTS[_name] = [f"{material}_{_name}" for material in [*_WOOD, "stone", "polished_blackstone"]]

# Families can share an operation while exposing different observable effects.
_GROUPS = [
    ("crafting_table", "place_recipe / click_recipe", "Recipe result and inventory gain"),
    (
        "anvil",
        "anvil_rename / collect_expected_output",
        "Cost cap, output properties and inventory gain",
    ),
    ("stonecutter", "stonecutter_select", "Visible recipe, selected index and result"),
    ("loom", "loom_select", "Pattern index and banner layers"),
    (
        "smithing_table grindstone cartography_table",
        "place_known_input / collect_expected_output",
        "Compare preview and collected item components",
    ),
    (
        "fletching_table",
        "establish_villager_profession",
        "Observe fletcher profession, ownership unknown",
    ),
    (
        "crafter",
        "crafter_set_slot / trigger_crafter",
        "Disabled slot flags, trigger and output increase",
    ),
    ("furnace blast_furnace smoker", "smelt_items", "Input, fuel, progress and output"),
    ("campfire soul_campfire", "add_campfire_item", "Observe cooking slots separately from pickup"),
    ("composter", "compost_item / extract_compost", "Level change"),
    ("brewing_stand", "brew_once", "Potion identity and ingredient consumption"),
    ("enchanting_table", "select_enchantment", "Result, XP and lapis"),
    ("cauldron", "use_cauldron_bucket / empty_cauldron", "Block ID and fill level"),
    ("bookshelf", "enchanting room layout", "Check clearances and shelf positions"),
    ("beacon", "beacon_effect", "Payment and selected effects"),
    ("conduit", "check_power", "Client active flag and player effect"),
    (
        "respawn_anchor",
        "charge_respawn_anchor / use_respawn_anchor",
        "Nether charge count, spawn unconfirmed",
    ),
    (
        "chest trapped_chest barrel ender_chest shulker_box copper_chest hopper dispenser dropper",
        "open_utility_storage / verified_transfer",
        "Both inventories and cursor",
    ),
    ("chiseled_bookshelf", "use_bookshelf_slot", "Requested slot occupancy"),
    ("decorated_pot", "deposit_in_pot", "Inventory decrease, contents unknown"),
    ("lectern", "lectern_set_page / lectern_take_book", "Book and page"),
    ("jukebox", "use_jukebox", "Record occupancy"),
    ("note_block", "step_note_pitch", "Observed note"),
    ("bell", "ring_bell", "Client shaking flag"),
    ("sign hanging_sign", "edit_sign", "Visible lines on requested side"),
    ("lodestone", "bind_compass", "Compass dimension and target"),
    ("copper_golem_statue", "cycle_statue_pose", "Pose change"),
    ("lever", "toggle_lever", "Powered state"),
    ("button", "pulse_button", "Powered state"),
    ("repeater", "set_repeater_delay", "Delay after each step"),
    ("comparator", "set_comparator_mode", "Mode after interaction"),
    ("daylight_detector", "set_daylight_mode", "Inversion flag"),
    (
        "target redstone_block redstone_torch observer pressure_plate weighted_pressure_plate "
        "tripwire_hook sculk_sensor calibrated_sculk_sensor lightning_rod detector_rail",
        "sample_signal",
        "Client signal samples where the block emits power",
    ),
    (
        "piston sticky_piston redstone_lamp copper_bulb",
        "wait_for_block",
        "Extended, lit or powered state",
    ),
    ("rail powered_rail activator_rail", "run_rail", "Track shape, rider and destination observations"),
    ("bed", "sleep_through_night", "Sleep and time observations"),
    ("end_portal_frame", "activate_end_portal", "Eye properties and portal blocks"),
    ("sponge", "absorb", "Wet sponge and removal of selected water cells"),
    (
        "scaffolding ladder slime_block honey_block",
        "place_on_face",
        "Block and orientation, movement separate",
    ),
    ("dried_ghast", "observe_growth", "Block disappearance and a new nearby ghastling"),
    ("tnt", "inspect_block", "Block ID and state only"),
]

FAMILIES: Mapping[str, BlockFamily] = {
    name: BlockFamily(
        name, tuple("minecraft:" + v for v in _VARIANTS.get(name, [name])), operation, verification
    )
    for names, operation, verification in _GROUPS
    for name in names.split()
}
_BY_ID = {block_id: family for family in FAMILIES.values() for block_id in family.ids}


def resolve_block(value: str) -> Optional[BlockFamily]:
    """Resolve a canonical family or exact vanilla ID; never fuzzy-match."""
    if not isinstance(value, str):
        return None
    key = value.strip().lower()
    if key in FAMILIES:
        return FAMILIES[key]
    if ":" not in key:
        key = "minecraft:" + key
    return _BY_ID.get(key)


def _valid_response(response: Any) -> bool:
    if not isinstance(response, dict):
        return False
    if response.get("success", True) is not True or response.get("status") == "error":
        return False
    if response.get("error") or response.get("errors"):
        return False
    return True


def response_data(raw: Any) -> Optional[Dict[str, Any]]:
    """Accept TCP payloads or successful envelopes, including vanilla placement status strings."""
    if not _valid_response(raw):
        return None
    value = raw.get("data", raw)
    return value if _valid_response(value) else None


def _positions(response: Any, accepted_ids: Iterable[str]) -> Tuple[Dict[str, Any], ...]:
    response = response_data(response)
    if response is None:
        return ()
    ids = set(accepted_ids)
    found = response.get("found")
    if not isinstance(found, list):
        return ()
    results = []
    for value in found:
        if not isinstance(value, dict) or value.get("block") not in ids:
            continue
        coordinates = (value.get("x"), value.get("y"), value.get("z"))
        if any(type(c) is not int for c in coordinates):
            continue
        results.append(dict(value))
    return tuple(results)


def _find(client: Any, ids: Iterable[str], radius: int, limit: int) -> Tuple[Dict[str, Any], ...]:
    try:
        request = {
            "blocks": list(ids),
            "radius": max(0, min(128, int(radius))),
            "limit": max(1, min(4096, int(limit))),
        }
        response = client.transport.dispatch("find_blocks", request)
    except Exception:
        return ()
    return _positions(response, request["blocks"])


def detect_blocks(
    client: Any, family: str, *, radius: int = 32, limit: int = 128
) -> Tuple[Dict[str, Any], ...]:
    """Search loaded chunks for one family. An empty result cannot prove absence."""
    resolved = resolve_block(family)
    return () if resolved is None else _find(client, resolved.ids, radius, limit)


def find_blocks(
    client: Any, families: Iterable[str], *, radius: int = 32, limit: int = 128
) -> Tuple[Dict[str, Any], ...]:
    """Batch named families in one bridge request; unknown names fail closed."""
    resolved = [resolve_block(value) for value in families]
    if not resolved or any(family is None for family in resolved):
        return ()
    ids = tuple(dict.fromkeys(block_id for family in resolved for block_id in family.ids))
    return _find(client, ids, radius, limit)


def inspect_block(client: Any, x: int, y: int, z: int) -> Optional[Dict[str, Any]]:
    """Read one block; malformed/error envelopes fail closed."""
    if any(type(v) is not int for v in (x, y, z)):
        return None
    try:
        result = client.transport.dispatch("get_block", {"x": x, "y": y, "z": z})
    except Exception:
        return None
    result = response_data(result)
    if result is None or result.get("loaded") is False or not isinstance(result.get("id"), str):
        return None
    return dict(result)


get_block = inspect_block
