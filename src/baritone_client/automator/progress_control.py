"""Durable, strategy-level evidence for autonomous progression control."""

from __future__ import annotations

import hashlib
import json
from enum import Enum
from typing import Any, Mapping

from ..common.tasks import PlayerDeathDetected, SurvivalRecoveryRequired
from ..inventory_evidence import inventory_counts, valid_inventory
from .end_readiness import GATEWAY_PEARLS
from .phase_verifier_support import SHULKER_BOXES
from .state_manager import Phase


_EXPEDITION_PHASES = {Phase.NETHER_AND_BLAZE, Phase.WORLD_UNLOCK}


_CUSTOM_PROGRESS_KEYS = {
    "base_location",
    "bootstrap_base_location",
    "completed_objectives",
    "end_city",
    "end_readiness",
    "end_portal",
    "farm_location",
    "locations",
    "megabase_location",
    "milestones",
    "nether_portal",
    "phase_payloads",
    "stronghold_coords",
    "structures",
    "terraform",
    "terraform_plan",
    "wheat_farm",
}

_EXACT_PROGRESSION_ITEMS = {
    "minecraft:beacon",
    "minecraft:blaze_powder",
    "minecraft:blaze_rod",
    "minecraft:bookshelf",
    "minecraft:cobblestone",
    "minecraft:elytra",
    "minecraft:ender_eye",
    "minecraft:ender_pearl",
    "minecraft:enchanting_table",
    "minecraft:iron_ingot",
    "minecraft:obsidian",
    "minecraft:shield",
    "minecraft:shulker_box",
}

_PROGRESSION_SUFFIXES = (
    "_axe",
    "_boots",
    "_chestplate",
    "_helmet",
    "_hoe",
    "_leggings",
    "_log",
    "_pickaxe",
    "_planks",
    "_shovel",
    "_sword",
)


def _json_safe(value: Any) -> Any:
    """Return deterministic JSON data without volatile timestamps."""
    if isinstance(value, Enum):
        return value.name
    if isinstance(value, Mapping):
        return {
            str(_json_safe(key)): _json_safe(item)
            for key, item in sorted(value.items(), key=lambda pair: str(pair[0]))
            if str(key).lower() not in {"timestamp", "updated_at", "last_seen"}
        }
    if isinstance(value, set):
        return [_json_safe(item) for item in sorted(value, key=str)]
    if isinstance(value, (list, tuple)):
        return [_json_safe(item) for item in value]
    if isinstance(value, (str, int, float, bool)) or value is None:
        return value
    return repr(value)


def _progression_inventory(observations: Mapping[str, Any]) -> dict[str, int]:
    result = {}
    for item_id, count in observations.items():
        path = str(item_id).split(":", 1)[-1]
        if (
            str(item_id) in _EXACT_PROGRESSION_ITEMS
            or path.startswith(("cooked_", "diamond_"))
            or path.endswith(_PROGRESSION_SUFFIXES)
        ):
            result[str(item_id)] = int(count or 0)
    return result


def progression_fingerprint(state: Any) -> str:
    """Hash durable capability evidence while ignoring movement/retry churn."""
    custom_data = getattr(state, "custom_data", {}) or {}
    meaningful_custom = {
        key: custom_data[key]
        for key in _CUSTOM_PROGRESS_KEYS
        if key in custom_data
    }
    evidence = {
        "custom": meaningful_custom,
        "inventory_high_water": _progression_inventory(
            getattr(state, "inventory_observations", {}) or {}
        ),
        "phase_progress": getattr(state, "phase_progress", {}) or {},
    }
    return _fingerprint(evidence)


def _fingerprint(evidence: Mapping[str, Any]) -> str:
    encoded = json.dumps(
        _json_safe(evidence),
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _amount(values: Mapping[str, Any], key: str) -> int:
    value = values.get(key)
    return max(0, int(value)) if type(value) in (int, bool) else 0


def _expedition_inventory(phase: Phase, inventory: Mapping[str, int]) -> dict[str, int]:
    rods = _amount(inventory, "minecraft:blaze_rod")
    if phase is Phase.NETHER_AND_BLAZE:
        return {
            "blaze_rods": min(6, rods),
            "portal_obsidian": min(10, _amount(inventory, "minecraft:obsidian")),
            "golden_helmet": min(1, _amount(inventory, "minecraft:golden_helmet")),
        }
    eyes = _amount(inventory, "minecraft:ender_eye")
    pearls = _amount(inventory, "minecraft:ender_pearl")
    powder = _amount(inventory, "minecraft:blaze_powder")
    return {
        "eyes": min(12, eyes),
        "eye_pearls": min(12 + GATEWAY_PEARLS, eyes + pearls),
        "eye_blaze_supply": min(12, eyes + powder + 2 * rods),
        "elytra": min(1, _amount(inventory, "minecraft:elytra")),
        "shulker_boxes": min(5, sum(_amount(inventory, item) for item in SHULKER_BOXES)),
    }


def _expedition_milestones(state: Any, phase: Phase) -> dict[str, int]:
    custom = state.custom_data
    locations = custom.get("locations")
    def entries(name):
        rows = locations.get(name) if isinstance(locations, Mapping) else None
        if isinstance(rows, (list, tuple)):
            for row in rows:
                if isinstance(row, Mapping) and isinstance(row.get("tags"), (list, tuple, set)):
                    yield row

    if phase is Phase.NETHER_AND_BLAZE:
        portals = [
            location for location in entries("nether_portal")
            if "active" in location.get("tags", ())
            and "shared" not in location.get("tags", ())
        ]
        return {
            "overworld_portal": int(any("overworld" in row.get("dimension", "") for row in portals)),
            "nether_portal": int(any("nether" in row.get("dimension", "") for row in portals)),
            "fortress": int(any(
                "verified" in row.get("tags", ())
                for row in entries("nether_fortress")
            )),
        }
    milestones = custom.get("milestones", {})
    milestones = milestones if isinstance(milestones, Mapping) else {}
    return {
        "stronghold_located": int(bool(custom.get("stronghold_coords"))),
        "end_portal_located": int(bool(custom.get("end_portal"))),
        "end_entered": int(milestones.get("end_entered") is True),
        "dragon_defeated": int(milestones.get("dragon_defeated") is True),
        "outer_islands_reached": int(bool(custom.get("outer_end_gateway"))),
        "end_city_located": int(bool(custom.get("end_city"))),
    }


def _fresh_inventory(client: Any) -> dict[str, int] | None:
    try:
        payload = client.transport.dispatch("get_inventory", {}, timeout=0.2)
    except (PlayerDeathDetected, SurvivalRecoveryRequired):
        raise
    except Exception:
        return None
    return inventory_counts(payload) if valid_inventory(payload) else None


def _record_expedition_high_water(
    controller: Any, phase: Phase, inventory: Mapping[str, int] | None
) -> str:
    state = controller.state
    high_water_by_phase = state.custom_data.setdefault("objective_evidence_high_water", {})
    high_water = high_water_by_phase.setdefault(phase.name, {})
    observed = _expedition_milestones(state, phase)
    if inventory is not None:
        supplies = _expedition_inventory(phase, inventory)
        if phase is Phase.NETHER_AND_BLAZE and (
            observed["overworld_portal"] or _amount(high_water, "overworld_portal")
        ):
            supplies.pop("portal_obsidian")
        observed.update(supplies)
    for key, value in observed.items():
        high_water[key] = max(_amount(high_water, key), value)
    return _fingerprint(high_water)


def baseline_objective_evidence(controller: Any, objective: Any) -> bool:
    """Seed existing evidence before an attempt, without crediting a gain."""
    if objective.phase not in _EXPEDITION_PHASES:
        return False
    inventory = _fresh_inventory(controller.client)
    objective.last_evidence = _record_expedition_high_water(
        controller, objective.phase, inventory
    )
    return inventory is not None


def objective_evidence_fingerprint(
    controller: Any, objective: Any, inventory_baselined: bool
) -> str:
    """Record only new phase-specific evidence against the attempt baseline."""
    if objective.phase not in _EXPEDITION_PHASES:
        return progression_fingerprint(controller.state)
    inventory = _fresh_inventory(controller.client) if inventory_baselined else None
    return _record_expedition_high_water(controller, objective.phase, inventory)


def record_attempt_evidence(controller, objective, success, inventory_baselined):
    """Keep interrupted sampling inside the normal controller recovery flow."""
    interruption = controller.executor.interruption_reason
    if not success and interruption == "pacing_hold":
        return success, interruption
    sample = inventory_baselined and interruption not in {"player_death", "survival_recovery"}
    try:
        evidence = objective_evidence_fingerprint(controller, objective, sample)
    except (PlayerDeathDetected, SurvivalRecoveryRequired) as exc:
        success = False
        interruption = "player_death" if isinstance(exc, PlayerDeathDetected) else "survival_recovery"
        evidence = objective_evidence_fingerprint(controller, objective, False)
    progress = bool(evidence and objective.last_evidence and evidence != objective.last_evidence)
    if progress:
        from .verification_backoff import clear
        clear(controller.state, objective.phase, "progress")
    if objective.phase is Phase.WORLD_UNLOCK:
        from .unlock_recovery import record
        record(controller.state, success, progress, interruption)
    controller.planner.record_evidence(objective, evidence)
    return success, interruption
