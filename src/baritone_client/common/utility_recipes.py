"""Single-attempt, evidence-checked utility workstation jobs.

Jobs are explicit JSON-shaped dictionaries. Each job names one block position,
one workstation family/action, exact ingredient IDs/counts and an exact expected
output. The runner never chooses a substitute ingredient or repeats a mutation.
"""

from __future__ import annotations

import time

from .utility_blocks import inspect_block, response_data
from .utility_menus import (
    collect_expected_output,
    get_screen,
    place_known_input,
    workstation_action,
)

_MENUS = {
    "stonecutter": ("StonecutterMenu", "stonecutter_select"),
    "loom": ("LoomMenu", "loom_select"),
    "anvil": ("AnvilMenu", None),
    "smithing_table": ("SmithingMenu", None),
    "grindstone": ("GrindstoneMenu", None),
    "cartography_table": ("CartographyTableMenu", None),
}
RECIPE_STATIONS = frozenset(_MENUS)
_BLOCKS = {
    "stonecutter": "minecraft:stonecutter",
    "loom": "minecraft:loom",
    "anvil": ("minecraft:anvil", "minecraft:chipped_anvil", "minecraft:damaged_anvil"),
    "smithing_table": "minecraft:smithing_table",
    "grindstone": "minecraft:grindstone",
    "cartography_table": "minecraft:cartography_table",
}


def _data(raw):
    data = response_data(raw)
    if data is None:
        raise RuntimeError("Invalid workstation response")
    return data


def _wait_menu(client, expected):
    for _ in range(30):
        row = _data(client.transport.dispatch("get_screen", {}))
        if row.get("type") == expected and row.get("cursor_empty") is True:
            return row
        if row.get("sync_id") != 0:
            raise RuntimeError("An unexpected menu opened")
        time.sleep(0.075)
    raise TimeoutError("Menu did not open")


def _validate(job):
    if not isinstance(job, dict) or job.get("family") not in _MENUS or job.get("action") != "craft":
        raise ValueError("job requires a supported family and action='craft'")
    pos = job.get("position")
    if not isinstance(pos, list) or len(pos) != 3 or any(type(n) is not int for n in pos):
        raise ValueError("position must be [x, y, z]")
    inputs = job.get("inputs")
    expected = job.get("expected")
    if (
        not isinstance(inputs, list)
        or not inputs
        or not isinstance(expected, dict)
        or not isinstance(expected.get("item_id"), str)
        or type(expected.get("count")) is not int
        or expected["count"] < 1
    ):
        raise ValueError("explicit inputs and expected item_id/count required")
    for row in inputs:
        if (
            not isinstance(row, dict)
            or type(row.get("slot")) is not int
            or not isinstance(row.get("item_id"), str)
            or type(row.get("count")) is not int
            or row["count"] < 1
        ):
            raise ValueError("each input needs slot, item_id, count")
    if len({row["slot"] for row in inputs}) != len(inputs):
        raise ValueError("input slots must be unique")
    if job["family"] == "loom" and (
        not isinstance(job.get("pattern"), str) or not job["pattern"].startswith("minecraft:")
    ):
        raise ValueError("loom jobs require the exact registered pattern ID")
    if job["family"] == "anvil" and job.get("operation", "repair") not in ("repair", "rename"):
        raise ValueError("anvil operation must be repair or rename")
    if (
        job["family"] == "anvil"
        and job.get("operation", "repair") == "rename"
        and not isinstance(job.get("name"), str)
    ):
        raise ValueError("anvil rename requires name")
    family = job["family"]
    if family == "anvil":
        budget = job.get("budget", {}).get("max_levels")
        if type(budget) is not int or budget < 0:
            raise ValueError("Anvil requires a nonnegative level budget")
    if any(
        not row["item_id"].startswith("minecraft:")
        or row["count"] > 64
        or row["item_id"] == "minecraft:air"
        for row in inputs
    ):
        raise ValueError("Invalid ingredient")
    if not expected["item_id"].startswith("minecraft:") or not 1 <= expected["count"] <= 64:
        raise ValueError("Invalid expected stack")
    return job


def _choice(screen, family, expected, job):
    """Resolve only a unique live menu option matching requested output."""
    if family == "stonecutter":
        choices = screen.get("visible_recipes")
        if not isinstance(choices, list):
            raise ValueError("Stonecutter preview evidence is missing")
        matches = [
            row["slot"]
            for row in choices
            if isinstance(row, dict)
            and row.get("id") == expected["item_id"]
            and all(
                row.get("components", {}).get(k) == v for k, v in expected.get("components", {}).items()
            )
        ]
    else:
        patterns = screen.get("selectable_patterns")
        if not isinstance(patterns, list):
            raise ValueError("Loom pattern evidence is missing")
        matches = [i for i, pattern in enumerate(patterns) if pattern == job["pattern"]]
    if len(matches) != 1:
        raise ValueError("Expected one unambiguous workstation choice")
    return matches[0]


def _source_slot(screen, item_id, count):
    candidates = [
        s["slot"]
        for s in screen["slots"]
        if s["id"] == item_id and s["count"] >= count and s["slot"] >= screen["total_slots"] - 36
    ]
    if len(candidates) != 1:
        raise ValueError("Ingredient source must be uniquely identified in inventory")
    return candidates[0]


def run_recipe(client, job, *, guard):
    """Run one reviewed workstation operation, returning proof or raising.

    Schema: ``{family, position:[x,y,z], action:'craft', inputs:[{slot,
    item_id,count}], expected:{item_id,count,components?}, pattern?, budget?}``.
    Source inventory is selected by exact item ID from observed player slots;
    menu input slots are explicit. ``guard()`` is called before each mutation.
    """
    job = _validate(job)
    family = job["family"]
    x, y, z = job["position"]
    block = inspect_block(client, x, y, z)
    accepted = _BLOCKS[family]
    if (
        block is None
        or block.get("loaded") is not True
        or block.get("id") not in ((accepted,) if isinstance(accepted, str) else accepted)
    ):
        raise RuntimeError("Target workstation identity is unverified")
    initial = _data(client.transport.dispatch("get_screen", {}))
    if (
        initial.get("type") not in ("InventoryMenu", "PlayerScreenHandler")
        or initial.get("cursor_empty") is not True
        or initial.get("sync_id") != 0
    ):
        raise RuntimeError("Start with no open menu and an empty cursor")
    guard()
    opened = _data(
        client.transport.dispatch(
            "interact_block",
            {"x": x, "y": y, "z": z, "expected_block": block["id"], "expected_item": "minecraft:air"},
        )
    )
    if opened.get("accepted") is not True:
        raise RuntimeError("Workstation interaction was declined")
    menu_type, choice_action = _MENUS[family]
    initial = _wait_menu(client, menu_type)
    screen = get_screen(client)
    if (
        screen["type"] != menu_type
        or screen["sync_id"] != initial.get("sync_id")
        or not screen["cursor_empty"]
    ):
        raise RuntimeError("Expected workstation menu did not open")
    grid = screen["total_slots"] - 36
    if any(s["count"] for s in screen["slots"][:grid]) or any(
        not 0 <= row["slot"] < grid - 1 for row in job["inputs"]
    ):
        raise ValueError("Nonempty station or invalid input slot")
    # Validate every source and aggregate duplicate ingredients before the first pickup.
    requirements = {}
    for row in job["inputs"]:
        requirements[row["item_id"]] = requirements.get(row["item_id"], 0) + row["count"]
    for item_id, amount in requirements.items():
        _source_slot(screen, item_id, amount)
    prepared = []
    for row in job["inputs"]:
        guard()
        source = _source_slot(screen, row["item_id"], row["count"])
        screen = place_known_input(
            client, screen, source, row["slot"], item_id=row["item_id"], count=row["count"]
        )
        prepared.append({"slot": row["slot"], "item_id": row["item_id"], "count": row["count"]})
    if family == "anvil":
        cost = screen.get("anvil_level_cost")
        player_level = screen.get("player_level")
        cap = job.get("budget", {}).get("max_levels")
        if (
            type(cap) is not int
            or cap < 0
            or type(cost) is not int
            or cost < 0
            or type(player_level) is not int
            or cost > cap
            or cost > player_level
        ):
            raise ValueError("Anvil level cost exceeds explicit budget or available XP")
        if job.get("operation") == "rename":
            guard()
            screen = workstation_action(
                client,
                "anvil_rename",
                sync_id=screen["sync_id"],
                workstation_token=screen["workstation_token"],
                name=job["name"],
            )
    if choice_action:
        index = _choice(screen, family, job["expected"], job)
        guard()
        screen = workstation_action(
            client,
            choice_action,
            sync_id=screen["sync_id"],
            workstation_token=screen["workstation_token"],
            index=index,
        )
    expected = job["expected"]
    # One output interaction only. The menu helper verifies costs, item identity,
    # requested components and actual inventory transfer before returning.
    guard()
    for _ in range(25):
        if screen["slots"][grid - 1]["count"] > 0:
            break
        time.sleep(0.08)
        screen = get_screen(client)
        if screen["sync_id"] != initial["sync_id"] or screen["type"] != menu_type:
            raise RuntimeError("Station changed while waiting for preview")
    if family == "loom":
        layers = screen["slots"][grid - 1].get("components", {}).get("minecraft:banner_patterns", [])
        if not layers or layers[-1].get("pattern") != job["pattern"]:
            raise ValueError("Unexpected banner pattern")
    guard()
    screen = collect_expected_output(
        client,
        screen,
        item_id=expected["item_id"],
        count=expected["count"],
        components=expected.get("components"),
        max_levels=job.get("budget", {}).get("max_levels"),
        name=job.get("name") if family == "anvil" and job.get("operation") == "rename" else None,
        max_damage=job.get("max_damage"),
        enchantments=job.get("enchantments"),
    )
    if not screen["cursor_empty"]:
        raise RuntimeError("Result cursor is not empty after collection")
    guard()
    _data(client.transport.dispatch("close_screen", {}))
    final = _data(client.transport.dispatch("get_screen", {}))
    if final.get("sync_id") != 0 or final.get("cursor_empty") is not True:
        raise RuntimeError("Station close was not confirmed")
    return {
        "verified": True,
        "family": family,
        "position": [x, y, z],
        "inputs": prepared,
        "output": {
            "item_id": expected["item_id"],
            "count": expected["count"],
            "components": expected.get("components", {}),
        },
        "choice_index": index if choice_action else None,
        "closed": True,
    }
