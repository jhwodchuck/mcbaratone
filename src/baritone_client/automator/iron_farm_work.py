"""Tend a dedicated, explicitly approved iron farm output near home.

The first visit establishes a baseline. Only a later increase at that output
is evidence of replenishment. Neither a golem sighting nor old stock proves it.
"""
from __future__ import annotations

import time
from math import dist
from typing import Mapping

from ..common.chest_pairs import _data, complete_screen
from ..common.container_reads import open_verified_container
from ..common.container_transfer import verified_quick_move
from ..common.iron_farm import entities_near, verify_farm_structure_witnesses
from ..common.storage_catalog import catalog_for
from ..common.tasks import PlayerDeathDetected, SurvivalRecoveryRequired
from ..observability import emit_diagnostic
from .house_upkeep import _house_origin
from .local_opportunity import LocalOpportunity, OpportunityKind
from .spent_gear import reserved_home_cells
from .state_manager import Phase

KEY = "iron_farm_work"
IRON = "minecraft:iron_ingot"
POPPY = "minecraft:poppy"
CHECK_SECONDS = 900
BLOCKED_SECONDS = 3600


def _pos(value):
    if (isinstance(value, (list, tuple)) and len(value) == 3
            and all(type(i) is int and abs(i) < 30_000_000 for i in value)
            and -64 <= value[1] <= 319):
        return tuple(value)
    return None


def _site(state):
    record = (getattr(state, "custom_data", None) or {}).get(KEY)
    if not isinstance(record, dict) or record.get("enabled") is not True:
        return None
    source = record
    if "farm_location" not in record and "structure_witnesses" not in record:
        reader = getattr(state, "get_phase_payload", None)
        source = reader(Phase.IRON_FARM) if callable(reader) else None
        if not isinstance(source, Mapping) or source.get("structure_verified") is not True:
            return None
    anchor = _pos(source.get("farm_location"))
    chest = _pos(record.get("approved_output"))
    house = _house_origin(state)
    witnesses = source.get("structure_witnesses")
    if not (anchor and chest and house and isinstance(witnesses, Mapping)
            and dist(house, anchor) <= 32 and dist(house, chest) <= 32 and abs(chest[1] - house[1]) <= 3
            and _pos(witnesses.get("chest")) == chest):
        return None
    cells = [_pos(witnesses.get(key)) for key in ("chest", "hopper", "water_source", "lava_source")]
    for key, minimum, maximum in (("beds", 3, 8), ("spawn_platform", 9, 128)):
        group = witnesses.get(key)
        if not isinstance(group, list) or not minimum <= len(group) <= maximum:
            return None
        cells.extend(_pos(pos) for pos in group)
    if (None in cells or len(set(cells)) != len(cells)
            or any(dist(anchor, cell) > 16 for cell in cells)):
        return None
    return record, anchor, witnesses, chest


def select(state, signals, cooldown_ready, now=None):
    if not cooldown_ready or not getattr(signals, "safe_for_local_work", False):
        return None
    site = _site(state)
    if site is None:
        return None
    record, _, _, chest = site
    current = time.time() if now is None else now
    due = record.get("next_check", 0)
    if not isinstance(due, (int, float)) or not current >= due:
        return None
    return LocalOpportunity(OpportunityKind.IRON_FARM_WORK, 116, "inspect iron farm and clear output",
                            location=chest, target_item=IRON)


def _inspect(client, state, anchor, witnesses, chest, evidence):
    player = _data(client.transport.dispatch("get_state", {}))
    if (player.get("dimension") not in ("minecraft:overworld", "overworld")
            or player.get("is_dead") is not False or player.get("game_mode") != "survival"
            or player.get("is_on_ground") is not True or player.get("is_pathing") is not False
            or type(player.get("health")) not in (float, int) or not 16 <= player["health"] <= 20
            or type(player.get("food_level")) is not int or not 14 <= player["food_level"] <= 20):
        raise ValueError("unsafe player state")
    position = player.get("block_position") or player.get("position")
    if not dist([position[k] for k in "xyz"], chest) <= 32 or abs(position["y"] - chest[1]) > 3:
        raise ValueError("output too far away")
    if chest in reserved_home_cells(catalog_for(client, state), include_machines=False):
        raise ValueError("output is protected or reserved")
    blocks = {}

    def lookup(cell):
        data = _data(client.transport.dispatch("get_block", dict(zip("xyz", cell))))
        blocks[cell] = data
        if data.get("loaded") is not True or not isinstance(data.get("id"), str):
            raise ValueError(f"unreadable block at {cell}")
        return data["id"]

    if not verify_farm_structure_witnesses(lookup, anchor, witnesses):
        raise ValueError("bed, platform, fluid or collector missing")
    parts = {blocks[tuple(cell)]["state"]["part"] for cell in witnesses["beds"]}
    if parts not in ({"head"}, {"foot"}):
        raise ValueError("use a consistent bed half for every witness")
    if blocks[chest]["id"] != "minecraft:chest" or blocks[chest]["state"]["type"] != "single":
        raise ValueError("requires a dedicated single chest")
    hopper = _pos(witnesses["hopper"])
    flow = blocks[hopper]["state"]
    offset = tuple(c - h for c, h in zip(chest, hopper))
    directions = {"down": (0, -1, 0), "west": (-1, 0, 0), "east": (1, 0, 0),
                  "north": (0, 0, -1), "south": (0, 0, 1)}
    if directions.get(flow.get("facing")) != offset or str(flow.get("enabled")).lower() != "true":
        raise ValueError("hopper locked or not feeding output")
    _population(client, anchor, evidence)


def _population(client, anchor, evidence):
    raw = _data(client.transport.dispatch("get_entities", {"radius": 64}))
    if raw.get("serialization_errors"):
        raise ValueError("incomplete population snapshot")
    entities = raw["entities"]
    adults = {e["id"] for e in entities_near(entities, anchor, "minecraft:villager", 8)
              if e.get("is_baby") is False and type(e.get("id")) is int}
    zombies = entities_near(entities, anchor, "minecraft:zombie", 8)
    evidence.update(adults=len(adults), zombies=len(zombies))
    if len(adults) < 3 or not zombies:
        raise ValueError("missing adult villagers or zombie")
    if any(e.get("is_aggressive") for e in entities) or any(
            z.get("can_see_player") is not False or z.get("is_aggressive") is not False for z in zombies):
        raise ValueError("unsafe farm population")


def _snapshot(raw, sync=None):
    screen = complete_screen(raw, 27)
    live = screen.get("sync_id", raw.get("sync_id"))
    if type(live) is not int or live <= 0 or (sync is not None and live != sync):
        raise ValueError("output screen changed")
    slots = screen["slots"]
    output = [s for s in slots if s["slot"] < 27 and s["count"]]
    if any(s["id"] not in (IRON, POPPY) or s["count"] > 64 for s in output):
        raise ValueError("unexpected contents in output")
    pack = [s for s in slots if s["slot"] >= 27]
    return live, output, pack


def _count(items, key):
    return sum(s["count"] for s in items if s["id"] == key)


def _collect(client, anchor, chest, record, evidence):
    raw = open_verified_container(client, chest, attempts=1, allow_recovery_access=False)
    sync, output, pack = _snapshot(raw)
    _population(client, anchor, evidence)
    found = _count(output, IRON)
    previous = record.get("remaining_iron") if record.get("last_output") == list(chest) else None
    added = max(0, found - previous) if type(previous) is int and previous >= 0 else None
    evidence.update(observed_iron=found, replenished_iron=added)
    record.pop("remaining_iron", None)
    for key, label in ((IRON, "iron_collected"), (POPPY, "poppies_cleared")):
        if getattr(client, "_storage_survival_abort", False):
            raise ValueError("storage interrupted")
        stack = next((s for s in output if s["id"] == key), None)
        if not stack:
            continue
        if sum(s["count"] == 0 for s in pack) < 2:
            raise ValueError("insufficient pack space")
        moved = verified_quick_move(client, slot=stack["slot"], item_id=key,
                                    before_count=stack["count"], sync_id=sync)
        _, remaining, updated = _snapshot(client.transport.dispatch("get_screen", {}), sync)
        if not (0 < moved <= stack["count"] and _count(updated, key) - _count(pack, key) == moved
                and _count(output, key) - _count(remaining, key) == moved):
            raise ValueError(f"unverified {key} transfer")
        evidence[label] = moved
        output, pack = remaining, updated
    record.update(last_output=list(chest), remaining_iron=_count(output, IRON))


def run(client, state):
    site = _site(state)
    if site is None:
        return False, "iron farm needs a verified site and approved output", 0, 0
    record, anchor, witnesses, chest = site
    evidence = dict(output=list(chest), iron_collected=0, poppies_cleared=0)
    try:
        _inspect(client, state, anchor, witnesses, chest, evidence)
        try:
            _collect(client, anchor, chest, record, evidence)
        finally:
            client.transport.dispatch("close_screen", {})
    except (PlayerDeathDetected, SurvivalRecoveryRequired):
        raise
    except Exception as exc:
        evidence["blocker"] = str(exc)[:180] or type(exc).__name__
    current = time.time()
    interval = BLOCKED_SECONDS if "blocker" in evidence else CHECK_SECONDS
    record.update(last_run=current, next_check=current + interval, last_visit=evidence)
    emit_diagnostic("iron_farm_visit", **evidence)
    moved = evidence["iron_collected"] + evidence["poppies_cleared"]
    detail = "iron farm: " + ", ".join(f"{k}={v}" for k, v in evidence.items())
    return moved > 0 and "blocker" not in evidence, detail, 0, moved
