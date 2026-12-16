"""Fleet focus and durable evidence for the next End expedition.

The objective graph models one bot's dependencies.  A fleet needs one more
layer: stable roles so every controller does not rotate through the same
post-iron objectives, plus a small material scoreboard that distinguishes
movement from progress toward the End.
"""

from __future__ import annotations

import os
import re
import time
from enum import Enum
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping, Sequence

from .role_profile import load_role_profile
from .state_manager import Phase


GATEWAY_PEARLS = 2


class FleetRole(str, Enum):
    """Stable post-iron work assignments for the active fleet."""

    BALANCED = "balanced"
    END_RUNNER = "end_runner"
    NETHER_SUPPLY = "nether_supply"
    ENCHANTING = "enchanting"
    VILLAGE_FOOD = "village_food"
    WOOD_SUPPLY = "wood_supply"
    IRON_SUPPLY = "iron_supply"
    QUARTERMASTER = "quartermaster"


_ROLE_BY_REMAINDER = {
    3: FleetRole.END_RUNNER,
    0: FleetRole.NETHER_SUPPLY,
    1: FleetRole.ENCHANTING,
    2: FleetRole.VILLAGE_FOOD,
}

_ROLE_FOCUS = {
    FleetRole.END_RUNNER: (
        Phase.NETHER_AND_BLAZE,
        Phase.WORLD_UNLOCK,
    ),
    FleetRole.NETHER_SUPPLY: (Phase.NETHER_AND_BLAZE,),
    FleetRole.ENCHANTING: (Phase.ENCHANTING_PIPELINE,),
    FleetRole.VILLAGE_FOOD: (Phase.VILLAGER_INFRA,),
}

PREPARED_FOOD_ITEMS = (
    "minecraft:cooked_beef",
    "minecraft:cooked_porkchop",
    "minecraft:cooked_chicken",
    "minecraft:cooked_mutton",
    "minecraft:cooked_rabbit",
    "minecraft:baked_potato",
    "minecraft:bread",
    "minecraft:golden_carrot",
    "minecraft:golden_apple",
)
#: Convert carrots to bread-sized meals by hunger restored.
CARROT = "minecraft:carrot"
CARROT_HUNGER = 3
BREAD_HUNGER = 5


def prepared_food_reserve(count: Callable[[str], int]) -> int:
    """Expedition food carried, in bread-sized meals, from ``count(item)``."""
    prepared = sum(count(item) for item in PREPARED_FOOD_ITEMS)
    return prepared + count(CARROT) * CARROT_HUNGER // BREAD_HUNGER


def _count(inventory: Mapping[str, Any], item_id: str) -> int:
    try:
        return max(0, int(inventory.get(item_id, 0) or 0))
    except (TypeError, ValueError):
        return 0


def bot_name(state: Any) -> str:
    """Resolve BotNN from its isolated checkpoint directory or environment."""
    checkpoint_dir = getattr(state, "checkpoint_dir", None)
    if checkpoint_dir:
        path = Path(checkpoint_dir)
        candidate = (
            path.parent.name if path.name.lower() == "controller" else path.name
        )
        if re.fullmatch(r"Bot\d{2}", candidate, re.IGNORECASE):
            return f"Bot{int(candidate[-2:]):02d}"
    candidate = str(os.environ.get("MC_BOT_NAME", ""))
    if re.fullmatch(r"Bot\d{2}", candidate, re.IGNORECASE):
        return f"Bot{int(candidate[-2:]):02d}"
    return ""


def default_fleet_role(name: str) -> FleetRole:
    """Return the deterministic fallback role for a BotNN identity."""
    if not re.fullmatch(r"Bot\d{2}", str(name), re.IGNORECASE):
        return FleetRole.BALANCED
    return _ROLE_BY_REMAINDER[int(str(name)[-2:]) % 4]


def fleet_role(state: Any) -> FleetRole:
    """Return an explicit role, or a deterministic BotNN sharding fallback."""
    explicit = str(os.environ.get("MC_FLEET_ROLE", "")).strip().lower()
    try:
        if explicit:
            return FleetRole(explicit)
    except ValueError:
        pass
    checkpoint_dir = getattr(state, "checkpoint_dir", None)
    if checkpoint_dir:
        fallback = default_fleet_role(bot_name(state))
        try:
            profile = load_role_profile(
                checkpoint_dir,
                primary_role=fallback.value,
                env={},
            )
            return FleetRole(profile.primary_role)
        except ValueError:
            try:
                configured = (Path(checkpoint_dir) / "fleet-role.txt").read_text(
                    encoding="utf-8"
                ).strip().lower()
                if configured:
                    return FleetRole(configured)
            except (OSError, ValueError):
                pass
    name = bot_name(state)
    if not name:
        return FleetRole.BALANCED
    return default_fleet_role(name)


def role_focused_candidates(
    candidates: Sequence[Any],
    objectives: Iterable[Any],
    completed: Iterable[Phase],
    role: FleetRole,
) -> tuple[list[Any], str, bool]:
    """Keep a post-iron bot on its assigned objective until it is verified.

    Returning an empty list is deliberate when the focused objective is
    abandoned.  The automator's bounded re-arm path then reopens it instead of
    silently selecting a different sibling and restarting the old phase churn.
    """
    completed_set = set(completed)
    available = list(candidates)
    if role is FleetRole.QUARTERMASTER and Phase.BOOT_SEQUENCE in completed_set:
        return [], "fleet role quartermaster is maintaining shared storage", True
    if role is FleetRole.WOOD_SUPPLY and Phase.BOOT_SEQUENCE in completed_set:
        return [], "fleet role wood_supply is assigned to renewable forestry", True
    iron_worker_ready = {
        Phase.SPAWN_BOOTSTRAP,
        Phase.INITIAL_GATHERING,
    }.issubset(completed_set)
    if role is FleetRole.IRON_SUPPLY and iron_worker_ready:
        return [], "fleet role iron_supply is assigned to bounded team mining", True
    if Phase.FOOD_AND_IRON not in completed_set or role is FleetRole.BALANCED:
        return available, "", False

    if role is FleetRole.VILLAGE_FOOD:
        return [], "fleet role village_food is waiting for recurring food production", True

    by_phase = {objective.phase: objective for objective in objectives}
    focus = _ROLE_FOCUS.get(role, ())
    for phase in focus:
        if phase in completed_set:
            continue
        if phase not in by_phase:
            continue
        focused = [candidate for candidate in available if candidate.phase is phase]
        return focused, f"fleet role {role.value} is locked to {phase.name}", False
    if focus:
        return [], f"fleet role {role.value} is waiting for a safe recurring supply cycle", True
    return available, "", False


def allows_local_work(role: FleetRole) -> bool:
    """Roles may run bounded work once their graph assignment is complete."""
    return role in {
        FleetRole.BALANCED,
        FleetRole.ENCHANTING,
        FleetRole.VILLAGE_FOOD,
        FleetRole.WOOD_SUPPLY,
        FleetRole.IRON_SUPPLY,
        FleetRole.QUARTERMASTER,
        FleetRole.END_RUNNER,
        FleetRole.NETHER_SUPPLY,
    }


def readiness_snapshot(
    inventory: Mapping[str, Any],
    *,
    role: FleetRole,
    completed: Iterable[Phase] = (),
    known_portal: bool = False,
) -> dict[str, Any]:
    """Build an explainable current-inventory End-readiness snapshot."""
    supplies = {
        "blaze_rods": _count(inventory, "minecraft:blaze_rod"),
        "blaze_powder": _count(inventory, "minecraft:blaze_powder"),
        "ender_pearls": _count(inventory, "minecraft:ender_pearl"),
        "eyes": _count(inventory, "minecraft:ender_eye"),
        "obsidian": _count(inventory, "minecraft:obsidian"),
        "iron": _count(inventory, "minecraft:iron_ingot"),
        "diamonds": _count(inventory, "minecraft:diamond"),
        "prepared_food": prepared_food_reserve(lambda item: _count(inventory, item)),
    }
    completed_names = sorted(phase.name for phase in set(completed))
    craftable_eyes = min(
        supplies["ender_pearls"],
        supplies["blaze_powder"] + supplies["blaze_rods"] * 2,
    )
    eye_path_total = supplies["eyes"] + craftable_eyes

    armor_ready = all(
        any(
            _count(inventory, f"minecraft:{material}_{piece}") >= 1
            for material in ("iron", "diamond", "netherite")
        )
        for piece in ("helmet", "chestplate", "leggings", "boots")
    )
    sword_ready = any(
        _count(inventory, f"minecraft:{material}_sword") >= 1
        for material in ("iron", "diamond", "netherite")
    )
    pickaxe_ready = any(
        _count(inventory, f"minecraft:{material}_pickaxe") >= 1
        for material in ("iron", "diamond", "netherite")
    )
    combat_loadout = {
        "full_iron_or_better": armor_ready,
        "shield": _count(inventory, "minecraft:shield") >= 1,
        "sword": sword_ready,
        "pickaxe": pickaxe_ready,
        "bow": _count(inventory, "minecraft:bow") >= 1,
        "arrows_32": _count(inventory, "minecraft:arrow") >= 32,
        "water_bucket": _count(inventory, "minecraft:water_bucket") >= 1,
        "prepared_food_32": supplies["prepared_food"] >= 32,
    }
    portal_ready = bool(known_portal or supplies["obsidian"] >= 10)
    launch_ready = bool(
        eye_path_total >= 12
        and portal_ready
        and all(combat_loadout.values())
    )

    missing = []
    if supplies["blaze_rods"] < 6 and supplies["blaze_powder"] < 12:
        missing.append("6 blaze rods")
    if eye_path_total < 12:
        missing.append(f"{12 - eye_path_total} pearl/Eye components")
    if not portal_ready:
        missing.append("verified portal or 10 obsidian")
    missing.extend(name for name, ready in combat_loadout.items() if not ready)

    category_score = sum(
        (
            supplies["blaze_rods"] >= 6 or supplies["blaze_powder"] >= 12,
            eye_path_total >= 12,
            portal_ready,
            supplies["iron"] >= 24,
            supplies["prepared_food"] >= 64,
            armor_ready and combat_loadout["shield"],
            all(combat_loadout.values()),
        )
    )
    return {
        "version": 1,
        "role": role.value,
        "supplies": supplies,
        "craftable_eye_total": eye_path_total,
        "known_portal": bool(known_portal),
        "combat_loadout": combat_loadout,
        "launch_ready": launch_ready,
        "score": int(category_score),
        "score_max": 7,
        "missing": missing,
        "verified_objectives": completed_names,
        "verified_objective_count": len(completed_names),
    }


def _readiness_progress(snapshot: Mapping[str, Any]) -> dict[str, int]:
    """Measure bounded expedition supplies and capabilities independently."""
    supplies = snapshot.get("supplies", {})
    supplies = supplies if isinstance(supplies, Mapping) else {}
    loadout = snapshot.get("combat_loadout", {})
    loadout = loadout if isinstance(loadout, Mapping) else {}
    completed = snapshot.get("verified_objectives", ())
    completed = completed if isinstance(completed, (list, tuple)) else ()
    rods = _count(supplies, "blaze_rods")
    blaze_supply = 2 * rods + _count(supplies, "blaze_powder")
    eyes = _count(supplies, "eyes")
    pearls = _count(supplies, "ender_pearls")
    return {
        "nether_objective": int(Phase.NETHER_AND_BLAZE.name in completed),
        "end_objective": int(Phase.WORLD_UNLOCK.name in completed),
        "blaze_rods": min(6, rods),
        "blaze_supply": min(12, blaze_supply),
        "eyes": min(12, eyes),
        "eye_pearls": min(12 + GATEWAY_PEARLS, eyes + pearls),
        "craftable_eye_total": min(12, eyes + min(pearls, blaze_supply)),
        "portal": int(bool(snapshot.get("known_portal") or _count(supplies, "obsidian") >= 10)),
        "known_portal": int(snapshot.get("known_portal") is True),
        "iron_reserve": int(_count(supplies, "iron") >= 24),
        "food_reserve": int(_count(supplies, "prepared_food") >= 64),
        **{name: int(ready is True) for name, ready in loadout.items()},
    }


def record_readiness(
    state: Any,
    inventory: Mapping[str, Any],
    *,
    completed: Iterable[Phase],
    known_portal: bool,
    now: float | None = None,
) -> dict[str, Any]:
    """Persist current totals, a rollout baseline, and net change."""
    observed_at = time.time() if now is None else float(now)
    snapshot = readiness_snapshot(
        inventory,
        role=fleet_role(state),
        completed=completed,
        known_portal=known_portal,
    )
    custom = getattr(state, "custom_data", None)
    if not isinstance(custom, dict):
        custom = {}
        state.custom_data = custom
    previous = custom.get("end_readiness", {})
    previous = previous if isinstance(previous, Mapping) else {}
    baseline = previous.get("baseline")
    if not isinstance(baseline, Mapping):
        baseline = {
            "recorded_at": observed_at,
            "supplies": dict(snapshot["supplies"]),
            "verified_objective_count": snapshot["verified_objective_count"],
        }
    baseline_supplies = baseline.get("supplies", {})
    baseline_supplies = baseline_supplies if isinstance(baseline_supplies, Mapping) else {}
    snapshot["baseline"] = dict(baseline)
    snapshot["net_since_baseline"] = {
        item: count - _count(baseline_supplies, item)
        for item, count in snapshot["supplies"].items()
    }
    try:
        baseline_objectives = int(baseline.get("verified_objective_count", 0) or 0)
    except (TypeError, ValueError):
        baseline_objectives = 0
    snapshot["net_verified_objectives"] = (
        snapshot["verified_objective_count"] - baseline_objectives
    )
    previous_high_water = previous.get("progress_high_water")
    if not isinstance(previous_high_water, Mapping):
        # Older checkpoints retained only a baseline and the latest sample.
        previous_high_water = _readiness_progress(previous)
        for key, value in _readiness_progress(baseline).items():
            previous_high_water[key] = max(value, previous_high_water.get(key, 0))
    observed = _readiness_progress(snapshot)
    high_water = {
        key: max(value, _count(previous_high_water, key))
        for key, value in observed.items()
    }
    last_progress_at = previous.get("last_progress_at", observed_at)
    if any(value > _count(previous_high_water, key) for key, value in observed.items()):
        last_progress_at = observed_at
    snapshot["progress_high_water"] = high_water
    snapshot["last_progress_at"] = float(last_progress_at)
    snapshot["updated_at"] = observed_at
    custom["end_readiness"] = snapshot
    return snapshot


__all__ = [
    "FleetRole",
    "PREPARED_FOOD_ITEMS",
    "allows_local_work",
    "bot_name",
    "default_fleet_role",
    "fleet_role",
    "prepared_food_reserve",
    "readiness_snapshot",
    "record_readiness",
    "role_focused_candidates",
]
