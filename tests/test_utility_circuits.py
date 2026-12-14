import pytest

from baritone_client.common import utility_circuits as circuits


class Client:
    def __init__(self, blocks):
        self.blocks = blocks
        self.transport = self
        self.calls = []

    def dispatch(self, route, payload):
        self.calls.append((route, payload))
        pos = (payload.get("x"), payload.get("y"), payload.get("z"))
        if route == "get_block":
            return dict(self.blocks[pos])
        if route == "get_inventory":
            slots = getattr(
                self, "inventory", [{"slot": i, "id": "minecraft:air", "count": 0} for i in range(36)]
            )
            return {
                "snapshot_valid": True,
                "inventory": slots,
                "selected_slot": getattr(self, "selected_slot", 0),
            }
        if route == "select_slot":
            self.selected_slot = payload["slot"]
            return {"success": True}
        if route == "inventory_click":
            return {"success": True}
        raise AssertionError(route)


def block(block_id, **state):
    return {"id": block_id, "state": state, "loaded": True}


def test_diagnose_reads_bounded_targets_and_preserves_signal_evidence():
    client = Client(
        {(0, 64, 0): {**block("minecraft:redstone_lamp", lit="true"), "redstone_signal": 9}}
    )
    result = circuits.run_circuit(
        client, {"action": "diagnose", "targets": [[0, 64, 0]]}, guard=lambda: None
    )
    assert result["verified"] is True
    assert result["evidence"][0]["redstone_signal"] == 9


def test_blueprint_preflights_all_positions_before_any_placement(monkeypatch):
    client = Client({(0, 64, 0): block("minecraft:air"), (1, 64, 0): block("minecraft:stone")})
    placed = []
    monkeypatch.setattr(
        circuits, "place_on_face", lambda *a, **k: placed.append(a) or {"verified": True}
    )
    job = {
        "action": "place_blueprint",
        "blocks": [
            {"position": [0, 64, 0], "item": "minecraft:lever", "support_face": "up"},
            {"position": [1, 64, 0], "item": "minecraft:redstone_torch", "support_face": "up"},
        ],
    }
    with pytest.raises(RuntimeError, match="occupied"):
        circuits.run_circuit(client, job, guard=lambda: None)
    assert placed == []


def test_blueprint_rejects_tnt_and_bounds_size():
    client = Client({})
    with pytest.raises(ValueError, match="allowed"):
        circuits.run_circuit(
            client,
            {
                "action": "place_blueprint",
                "blocks": [{"position": [0, 0, 0], "item": "minecraft:tnt", "support_face": "up"}],
            },
            guard=lambda: None,
        )
    with pytest.raises(ValueError, match="one to eight"):
        circuits.run_circuit(client, {"action": "place_blueprint", "blocks": []}, guard=lambda: None)


def test_switch_assert_requires_transition_and_verifies_target(monkeypatch):
    client = Client(
        {
            (0, 64, 0): block("minecraft:lever", powered="false"),
            (1, 64, 0): block("minecraft:redstone_lamp", lit="false"),
        }
    )

    def toggle(client, x, y, z, *, powered):
        client.blocks[(x, y, z)] = block("minecraft:lever", powered=str(powered).lower())
        client.blocks[(1, 64, 0)] = block("minecraft:redstone_lamp", lit="true")
        return {"verified": True}

    monkeypatch.setattr(circuits, "toggle_lever", toggle)
    result = circuits.run_circuit(
        client,
        {
            "action": "switch_assert",
            "position": [0, 64, 0],
            "target": [1, 64, 0],
            "powered": True,
            "expected_state": {"lit": "true"},
        },
        guard=lambda: None,
    )
    assert result["verified"] is True
    assert result["evidence"]["target_before"]["state"]["lit"] == "false"


def test_switch_assert_fails_when_target_does_not_change(monkeypatch):
    client = Client(
        {
            (0, 64, 0): block("minecraft:lever", powered="false"),
            (1, 64, 0): block("minecraft:redstone_lamp", lit="false"),
        }
    )
    monkeypatch.setattr(circuits, "toggle_lever", lambda *a, **k: {"verified": True})
    with pytest.raises((TimeoutError, RuntimeError)):
        circuits.run_circuit(
            client,
            {
                "action": "switch_assert",
                "position": [0, 64, 0],
                "target": [1, 64, 0],
                "powered": True,
                "expected_state": {"lit": "true"},
            },
            guard=lambda: None,
        )


def test_guard_runs_before_mutation_and_crafter_resets_lever(monkeypatch):
    client = Client(
        {
            (0, 64, 0): block("minecraft:crafter", triggered="false"),
            (1, 64, 0): block("minecraft:lever", powered="false"),
        }
    )
    counts = iter((1, 2))
    monkeypatch.setattr(circuits, "_inventory_count", lambda client, item: next(counts))
    monkeypatch.setattr(
        "baritone_client.common.utility_redstone.trigger_crafter", lambda *a, **k: {"verified": True}
    )
    monkeypatch.setattr(
        circuits, "toggle_lever", lambda client, x, y, z, *, powered: {"verified": powered is False}
    )
    guarded = []
    result = circuits.run_circuit(
        client,
        {
            "action": "crafter_cycle",
            "position": [0, 64, 0],
            "switch": [1, 64, 0],
            "output_item": "minecraft:stone",
        },
        guard=lambda: guarded.append(True),
    )
    assert result["verified"] is True and result["evidence"]["lever_reset"]["verified"] is True
    assert len(guarded) >= 3


def test_guard_exception_fails_closed():
    with pytest.raises(RuntimeError, match="unsafe"):
        circuits.run_circuit(
            Client({}),
            {"action": "diagnose", "targets": [[0, 0, 0]]},
            guard=lambda: (_ for _ in ()).throw(RuntimeError("unsafe")),
        )


def test_blueprint_selects_each_requested_item_with_swap_enabled(monkeypatch):
    client = Client({(0, 64, 0): block("minecraft:air"), (1, 64, 0): block("minecraft:air")})
    client.inventory = [{"slot": i, "id": "minecraft:air", "count": 0} for i in range(36)]
    client.inventory[0].update(id="minecraft:lever", count=1)
    client.inventory[1].update(id="minecraft:redstone_torch", count=1)
    calls = []

    def select(c, item, allow_swap=False):
        calls.append((item, allow_swap))
        c.selected_slot = 0 if item == "minecraft:lever" else 1
        return True

    monkeypatch.setattr("baritone_client.common.inventory.select_item", select)
    monkeypatch.setattr(circuits, "place_on_face", lambda *_a, **_k: {"id": "minecraft:lever"})
    result = circuits.run_circuit(
        client,
        {
            "action": "place_blueprint",
            "blocks": [
                {"position": [0, 64, 0], "item": "minecraft:lever", "support_face": "up"},
                {"position": [1, 64, 0], "item": "minecraft:redstone_torch", "support_face": "up"},
            ],
        },
        guard=lambda: None,
    )
    assert result["verified"] and calls == [
        ("minecraft:lever", True),
        ("minecraft:redstone_torch", True),
    ]


def test_blueprint_requires_loaded_air_and_rejects_non_circuit_blocks():
    client = Client({(0, 0, 0): {**block("minecraft:air"), "loaded": False}})
    with pytest.raises(RuntimeError, match="Missing block/state"):
        circuits.run_circuit(
            client,
            {
                "action": "place_blueprint",
                "blocks": [{"position": [0, 0, 0], "item": "minecraft:lever", "support_face": "up"}],
            },
            guard=lambda: None,
        )
    with pytest.raises(ValueError, match="allowed"):
        circuits.run_circuit(
            Client({}),
            {
                "action": "place_blueprint",
                "blocks": [{"position": [0, 0, 0], "item": "minecraft:chest", "support_face": "up"}],
            },
            guard=lambda: None,
        )


def test_switch_sequence_allows_inverse_target_state(monkeypatch):
    client = Client(
        {
            (0, 64, 0): block("minecraft:lever", powered="false"),
            (1, 64, 0): block("minecraft:redstone_lamp", lit="false"),
        }
    )

    def toggle(c, x, y, z, *, powered):
        c.blocks[(x, y, z)] = block("minecraft:lever", powered=str(powered).lower())
        c.blocks[(1, 64, 0)] = block("minecraft:redstone_lamp", lit=str(powered).lower())
        return {"verified": True}

    monkeypatch.setattr(circuits, "toggle_lever", toggle)
    result = circuits.run_circuit(
        client,
        {
            "action": "switch_sequence",
            "position": [0, 64, 0],
            "steps": [
                {"target": [1, 64, 0], "powered": True, "expected_state": {"lit": "true"}},
                {"target": [1, 64, 0], "powered": False, "expected_state": {"lit": "false"}},
            ],
        },
        guard=lambda: None,
    )
    assert result["verified"] and client.blocks[(1, 64, 0)]["state"]["lit"] == "false"


def test_wire_blueprint_checks_preflight_and_verifies_wire_and_redstone_delta(monkeypatch):
    client = Client({(0, 65, 0): block("minecraft:air"), (0, 64, 0): block("minecraft:stone")})
    client.inventory = [{"slot": i, "id": "minecraft:air", "count": 0} for i in range(36)]
    client.inventory[0].update(id="minecraft:redstone", count=2)
    monkeypatch.setattr(circuits, "_select", lambda *_: None)

    def place(c, pos, expected_state=None):
        c.blocks[pos] = block("minecraft:redstone_wire", **(expected_state or {"power": "0"}))
        c.inventory[0]["count"] -= 1
        return c.blocks[pos]

    monkeypatch.setattr(circuits, "_place_wire", place)
    result = circuits.run_circuit(
        client,
        {
            "action": "place_blueprint",
            "blocks": [
                {"position": [0, 65, 0], "item": "minecraft:redstone_wire", "support_face": "up"}
            ],
        },
        guard=lambda: None,
    )
    assert result["verified"] and result["evidence"][0]["observed"]["id"] == "minecraft:redstone_wire"
