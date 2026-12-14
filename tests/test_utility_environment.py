import pytest

from baritone_client.common import utility_environment as env


class Fake:
    def __init__(self, routes):
        self.routes = routes
        self.calls = []
        self.transport = self

    def dispatch(self, route, payload):
        self.calls.append((route, payload))
        value = self.routes[route]
        return value.pop(0) if isinstance(value, list) else value


def block(block_id, state=None):
    return {"data": {"id": block_id, "loaded": True, "state": state or {}}}


def test_observes_exact_passive_block_transition(monkeypatch):
    pos = [1, 2, 3]
    b = [block("minecraft:oak_sapling"), block("minecraft:oak_log", {"axis": "y"})]
    c = Fake({"get_dimension": {"data": {"dimension": "minecraft:overworld"}}, "get_block": b})
    monkeypatch.setattr(env.time, "sleep", lambda _: None)
    result = env.run_environment(
        c,
        {
            "family": "sapling",
            "action": "observe_transition",
            "position": pos,
            "expected_before": {"id": "minecraft:oak_sapling"},
            "expected_after": {"id": "minecraft:oak_log", "state": {"axis": "y"}},
            "polls": 2,
        },
        guard=lambda: None,
    )
    assert result["verified"] and result["after"]["id"] == "minecraft:oak_log"


def test_sponge_requires_requested_cells_to_dry(monkeypatch):
    calls = {"n": 0}

    def inspect(_client, *pos):
        calls["n"] += 1
        if pos == (0, 1, 1):
            return {
                "loaded": True,
                "id": "minecraft:air" if calls["n"] == 1 else "minecraft:wet_sponge",
                "state": {},
            }
        if pos == (2, 1, 1):
            return {
                "loaded": True,
                "id": "minecraft:water" if calls["n"] < 4 else "minecraft:air",
                "state": {},
            }
        return {"loaded": True, "id": "minecraft:wet_sponge", "state": {}}

    monkeypatch.setattr(env, "inspect_block", inspect)
    monkeypatch.setattr(env, "place_on_face", lambda *a, **k: {"placed": True})
    monkeypatch.setattr(env, "select_item", lambda *a, **k: True)
    monkeypatch.setattr(env.time, "sleep", lambda _: None)
    c = Fake({"get_dimension": {"data": {"dimension": "minecraft:overworld"}}})
    result = env.run_environment(
        c,
        {
            "family": "sponge",
            "action": "absorb",
            "position": [0, 1, 1],
            "support_face": "up",
            "cells": [[2, 1, 1]],
            "polls": 3,
        },
        guard=lambda: None,
    )
    assert result["verified"] and result["dried_cells"] == [[2, 1, 1]]


def test_hydration_requires_new_nearby_ghastling(monkeypatch):
    blocks = iter(
        [
            {"loaded": True, "id": "minecraft:dried_ghast", "state": {}},
            {"loaded": True, "id": "minecraft:dried_ghast", "state": {}},
            {"loaded": True, "id": "minecraft:air", "state": {}},
        ]
    )
    monkeypatch.setattr(env, "inspect_block", lambda *_: next(blocks))
    old = {
        "uuid": "old",
        "type": "minecraft:happy_ghast",
        "is_baby": True,
        "position": {"x": 1.5, "y": 1.5, "z": 1.5},
    }
    baby = {
        "uuid": "new",
        "type": "minecraft:happy_ghast",
        "is_baby": True,
        "position": {"x": 1.5, "y": 1.5, "z": 1.5},
    }
    entity_frames = iter([[old], [old], [old, baby]])
    monkeypatch.setattr(env, "_entities", lambda *_: next(entity_frames))
    monkeypatch.setattr(env.time, "sleep", lambda _: None)

    # water cell evidence is checked before entity baseline
    def inspect(_client, *pos):
        if pos == (1, 1, 1):
            return {"loaded": True, "id": "minecraft:dried_ghast", "state": {}}
        if pos == (2, 1, 1):
            return {"loaded": True, "id": "minecraft:water", "state": {}}
        return {"loaded": True, "id": "minecraft:air", "state": {}}

    # Calls for the target need to progress from dried block to air.
    target_reads = iter(["minecraft:dried_ghast", "minecraft:dried_ghast", "minecraft:air"])

    def inspect_progress(_client, *pos):
        if pos != (1, 1, 1):
            return {"loaded": True, "id": "minecraft:water", "state": {}}
        return {"loaded": True, "id": next(target_reads), "state": {}}

    monkeypatch.setattr(env, "inspect_block", inspect_progress)
    result = env.run_environment(
        Fake({"get_dimension": {"data": {"dimension": "minecraft:overworld"}}}),
        {
            "family": "dried_ghast",
            "action": "hydrate",
            "position": [1, 1, 1],
            "cells": [[2, 1, 1]],
            "polls": 2,
        },
        guard=lambda: None,
    )
    assert result["verified"] and result["ghastling"]["uuid"] == "new"


def test_anchor_charge_rejects_other_dimension_before_mutation():
    c = Fake({"get_dimension": {"data": {"dimension": "minecraft:overworld"}}})
    with pytest.raises(ValueError, match="Nether"):
        env.run_environment(
            c,
            {"family": "respawn_anchor", "action": "charge", "position": [0, 1, 0]},
            guard=lambda: None,
        )
    assert [route for route, _ in c.calls] == ["get_dimension"]


def test_guard_failure_happens_before_any_observation():
    c = Fake({})

    def blocked():
        raise RuntimeError("guarded")

    with pytest.raises(RuntimeError, match="guarded"):
        env.run_environment(
            c, {"family": "sapling", "action": "observe_growth", "position": [0, 0, 0]}, guard=blocked
        )
    assert c.calls == []


def test_transition_rejects_identical_before_after_without_io():
    c = Fake({})
    with pytest.raises(ValueError, match="must differ"):
        env.run_environment(
            c,
            {
                "family": "sapling",
                "action": "observe_transition",
                "position": [0, 0, 0],
                "expected_before": {"id": "minecraft:oak_sapling"},
                "expected_after": {"id": "minecraft:oak_sapling"},
            },
            guard=lambda: None,
        )
    assert not c.calls


def test_water_bucket_targets_only_adjacent_air_cell(monkeypatch):
    monkeypatch.setattr(env, "select_item", lambda *_a, **_k: True)

    class BucketFake(Fake):
        placed = False

        def dispatch(self, route, payload):
            if route == "use_bucket":
                self.placed = True
                self.calls.append((route, payload))
                return {"data": {"water_source_observed": True, "bucket_effect_verified": True}}
            return super().dispatch(route, payload)

    c = BucketFake(
        {
            "get_dimension": {"data": {"dimension": "minecraft:overworld"}},
            "get_entities": {"data": {"entities": []}},
        }
    )

    def inspect(_c, x, y, z):
        is_target = (x, y, z) == (0, 0, 0)
        return {
            "loaded": True,
            "id": (
                "minecraft:dried_ghast"
                if is_target
                else ("minecraft:water" if c.placed else "minecraft:air")
            ),
            "state": {},
        }

    monkeypatch.setattr(env, "inspect_block", inspect)
    with pytest.raises(TimeoutError):
        env.run_environment(
            c,
            {
                "family": "dried_ghast",
                "action": "hydrate",
                "position": [0, 0, 0],
                "cells": [[1, 0, 0]],
                "water_position": [1, 0, 0],
                "polls": 1,
            },
            guard=lambda: None,
        )
    payload = next(payload for route, payload in c.calls if route == "use_bucket")
    assert payload == {"x": 1, "y": 0, "z": 0, "operation": "place"}


def test_charge_accepts_actual_processing_receipt_without_spawn_credit(monkeypatch):
    c = Fake(
        {
            "get_dimension": {"dimension": "minecraft:the_nether"},
            "get_block": block("minecraft:respawn_anchor", {"charges": "0"}),
        }
    )
    monkeypatch.setattr(
        env,
        "charge_respawn_anchor",
        lambda *_: {"ok": True, "status": "charged", "charges": 1, "spawn_established": False},
    )
    result = env.run_environment(
        c, {"family": "respawn_anchor", "action": "charge", "position": [1, 2, 3]}, guard=lambda: None
    )
    assert result["verified"] and result["charges"] == 1 and not result["spawn_established"]
