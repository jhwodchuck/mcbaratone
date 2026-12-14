"""Evidence-driven observation of environmental utility block effects."""

from __future__ import annotations

import time

from .utility_blocks import inspect_block, response_data
from .utility_processing import charge_respawn_anchor
from .utility_interactions import place_on_face
from .inventory import select_item

_WATER = {"minecraft:water", "minecraft:flowing_water"}


def _pos(value):
    if not isinstance(value, list) or len(value) != 3 or any(type(v) is not int for v in value):
        raise ValueError("position must contain three integer coordinates")
    return value


def _dimension(client):
    result = response_data(client.transport.dispatch("get_dimension", {}))
    if not result or not isinstance(result.get("dimension"), str):
        raise RuntimeError("Current dimension is unavailable")
    return result["dimension"]


def _block(client, position):
    row = inspect_block(client, *position)
    if row is None or row.get("loaded") is not True:
        raise RuntimeError("Target block is unloaded or unverified")
    return row


def _entities(client, radius):
    data = response_data(client.transport.dispatch("get_entities", {"radius": radius}))
    rows = data.get("entities") if data else None
    if not isinstance(rows, list):
        raise RuntimeError("Entity evidence unavailable")
    return rows


def _has_state(block, state):
    return isinstance(state, dict) and all(block.get("state", {}).get(k) == v for k, v in state.items())


def _near_block(entity, position, radius):
    point = entity.get("position") if isinstance(entity, dict) else None
    if not isinstance(point, dict) or any(
        type(point.get(k)) not in (int, float) for k in ("x", "y", "z")
    ):
        return False
    return (
        sum((point[k] - (position[i] + 0.5)) ** 2 for i, k in enumerate(("x", "y", "z"))) <= radius**2
    )


def _validate(job):
    if not isinstance(job, dict) or not isinstance(job.get("family"), str):
        raise ValueError("family is required")
    _pos(job.get("position"))
    action = job.get("action")
    if action not in {"absorb", "hydrate", "observe_growth", "observe_transition", "charge"}:
        raise ValueError("unsupported environmental action")
    polls = job.get("polls", 25)
    if type(polls) is not int or not 1 <= polls <= 15000:
        raise ValueError("polls must be between 1 and 15000")
    radius = job.get("radius", 16)
    if type(radius) is not int or not 1 <= radius <= 64:
        raise ValueError("radius must be between 1 and 64")
    cells = job.get("cells", [])
    if not isinstance(cells, list) or any(not isinstance(c, list) for c in cells):
        raise ValueError("cells must be block coordinate triples")
    for cell in cells:
        _pos(cell)
    if action == "observe_transition":
        before, after = job.get("expected_before"), job.get("expected_after")
        if not isinstance(before, dict) or not isinstance(after, dict):
            raise ValueError("expected_before and expected_after required")
        ids = [s.get("id") for s in (before, after) if isinstance(s, dict)]
        unsafe = {
            "minecraft:tnt",
            "minecraft:respawn_anchor",
            "minecraft:bedrock",
            "minecraft:end_portal_frame",
        }
        if any(
            not isinstance(block_id, str) or not block_id.startswith("minecraft:") or block_id in unsafe
            for block_id in ids
        ):
            raise ValueError("Unsupported or unsafe block IDs cannot be observed as transitions")
        if before.get("id") == after.get("id") and before.get("state") == after.get("state"):
            raise ValueError("Transition before and after must differ")
    return job


def run_environment(client, job, *, guard):
    """Observe or perform one explicitly named, bounded environment operation.

    ``absorb`` places a sponge with ``support_face`` after verifying the target
    and exact water cells. ``hydrate`` observes a dried ghast surrounded by requested water
    cells and proves a new nearby ghastling entity. ``observe_transition`` uses
    exact ``expected_before``/``expected_after`` ID and optional state mappings.
    Respawn anchor ``charge`` is permitted only in the Nether and never claims
    a saved spawn point.
    """
    job = _validate(job)
    family, action, pos = job["family"], job["action"], job["position"]
    guard()
    dimension = _dimension(client)
    if action == "charge":
        if family != "respawn_anchor" or dimension != "minecraft:the_nether":
            raise ValueError("Only explicit respawn-anchor charging in the Nether is supported")
        block = _block(client, pos)
        if block["id"] != "minecraft:respawn_anchor":
            raise ValueError("Expected a loaded respawn anchor")
        result = charge_respawn_anchor(client, tuple(pos))
        if (
            result.get("ok") is not True
            or result.get("status") != "charged"
            or result.get("spawn_established") is not False
        ):
            raise RuntimeError("Anchor charge or its postcondition was not verified")
        return {
            "verified": True,
            "action": action,
            "position": pos,
            "dimension": dimension,
            "charges": result.get("charges"),
            "spawn_established": False,
        }

    if action == "absorb":
        if family != "sponge" or not job.get("cells"):
            raise ValueError("Sponge absorption requires explicit surrounding water cells")
        if job.get("support_face") not in {"up", "down", "north", "east", "south", "west"}:
            raise ValueError("Sponge placement requires support_face")
        before = _block(client, pos)
        if before["id"] not in {"minecraft:air", "minecraft:water", "minecraft:flowing_water"}:
            raise ValueError("Sponge target must be air or water")
        cells_before = [_block(client, c) for c in job["cells"]]
        if any(b["id"] not in _WATER for b in cells_before):
            raise ValueError("Every requested absorption cell must currently contain water")
        guard()
        if not select_item(client, "minecraft:sponge", allow_swap=False):
            raise ValueError("Sponge must already be in the hotbar")
        placed = place_on_face(client, pos, "minecraft:sponge", job["support_face"], expect_wet=True)
        for _ in range(job.get("polls", 25)):
            guard()
            after = _block(client, pos)
            cells_after = [_block(client, c) for c in job["cells"]]
            if after["id"] == "minecraft:wet_sponge" and all(
                b["id"] == "minecraft:air" for b in cells_after
            ):
                return {
                    "verified": True,
                    "action": action,
                    "position": pos,
                    "dimension": dimension,
                    "sponge": after,
                    "placement": placed,
                    "dried_cells": job["cells"],
                }
            time.sleep(0.08)
        raise TimeoutError("Sponge absorption was not observed; no repeated action was sent")

    if action == "hydrate":
        if family != "dried_ghast" or not job.get("cells"):
            raise ValueError("Dried-ghast hydration requires explicit water cells")
        before = _block(client, pos)
        if before["id"] != "minecraft:dried_ghast":
            raise ValueError("Expected dried ghast block")
        water = [_block(client, c) for c in job["cells"]]
        if not any(b["id"] in _WATER or b.get("state", {}).get("waterlogged") == "true" for b in water):
            water_position = job.get("water_position")
            if water_position is None:
                raise ValueError("No water observed; specify an adjacent water_position to place water")
            water_position = _pos(water_position)
            if sum(abs(a - b) for a, b in zip(water_position, pos)) != 1:
                raise ValueError("Water placement must target an adjacent cell")
            target = _block(client, water_position)
            if target["id"] != "minecraft:air":
                raise ValueError("Water target must be observed air")
            guard()
            if not select_item(client, "minecraft:water_bucket", allow_swap=False):
                raise ValueError("Water bucket must already be in the hotbar")
            receipt = response_data(
                client.transport.dispatch(
                    "use_bucket", {**dict(zip(("x", "y", "z"), water_position)), "operation": "place"}
                )
            )
            if (
                not receipt
                or receipt.get("water_source_observed") is not True
                or receipt.get("bucket_effect_verified") is not True
            ):
                raise RuntimeError("Water bucket placement was not verified")
            if _block(client, water_position)["id"] not in _WATER:
                raise RuntimeError("Water source did not appear at the requested adjacent position")
        baseline = _entities(client, job.get("radius", 16))
        old_ids = {e.get("uuid", e.get("id")) for e in baseline if isinstance(e, dict)}
        for _ in range(job.get("polls", 25)):
            guard()
            block = _block(client, pos)
            entities = _entities(client, job.get("radius", 16))
            new = [
                e
                for e in entities
                if isinstance(e, dict)
                and e.get("type") == "minecraft:happy_ghast"
                and e.get("is_baby") is True
                and isinstance(e.get("uuid"), str)
                and e["uuid"]
                and e["uuid"] not in old_ids
                and _near_block(e, pos, job.get("radius", 16))
            ]
            if block["id"] != "minecraft:dried_ghast" and new:
                return {
                    "verified": True,
                    "action": action,
                    "position": pos,
                    "dimension": dimension,
                    "block_after": block,
                    "ghastling": new[0],
                    "entity_count": len(new),
                }
            time.sleep(0.08)
        raise TimeoutError("Hydration growth or new ghastling was not observed")

    if action == "observe_transition":
        before_spec, after_spec = job.get("expected_before"), job.get("expected_after")
        if not isinstance(before_spec, dict) or not isinstance(after_spec, dict):
            raise ValueError("expected_before and expected_after are required")
        if not all(isinstance(s.get("id"), str) for s in (before_spec, after_spec)):
            raise ValueError("Each transition state needs an exact block ID")
        before = _block(client, pos)
        if before["id"] != before_spec["id"] or not _has_state(before, before_spec.get("state", {})):
            raise ValueError("Initial block state did not match the requested state")
        if before["id"] == after_spec["id"] and _has_state(before, after_spec.get("state", {})):
            raise ValueError("Transition before and after must differ")
        for _ in range(job.get("polls", 25)):
            guard()
            after = _block(client, pos)
            if after["id"] == after_spec["id"] and _has_state(after, after_spec.get("state", {})):
                return {
                    "verified": True,
                    "action": action,
                    "position": pos,
                    "dimension": dimension,
                    "before": before,
                    "after": after,
                }
            time.sleep(0.08)
        raise TimeoutError("Requested block transition was not observed")

    if action == "observe_growth":
        if family != "dried_ghast":
            raise ValueError("observe_growth is currently supported for dried ghast only")
        if "water_position" in job:
            raise ValueError("Observation cannot place water")
        job = {**job, "action": "hydrate"}
        return run_environment(client, job, guard=guard)

    raise ValueError("Unsupported environment operation")
