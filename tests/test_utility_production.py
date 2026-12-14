import pytest

from baritone_client.common import utility_production as production


class Client:
    def __init__(self, block, inventory):
        self.block = dict(block)
        self.inventory = dict(inventory)
        self.calls = []
        self.selected_slot = 0

        def dispatch(route, payload):
            self.calls.append((route, payload))
            if route == "get_version":
                return {"capabilities": {"utility_blocks_v1": True}}
            if route == "get_block":
                return dict(self.block)
            if route == "get_inventory":
                rows = [{"slot": slot, "id": "minecraft:air", "count": 0} for slot in range(36)]
                for index, (item, count) in enumerate(self.inventory.items(), start=9):
                    if index < 36 and count:
                        rows[index] = {"slot": index, "id": item, "count": count}
                return {"selected_slot": self.selected_slot, "inventory": rows}
            if route == "select_slot":
                self.selected_slot = payload["slot"]
                return {"selected_slot": self.selected_slot}
            return {"success": True}

        self.transport = type("Transport", (), {"dispatch": staticmethod(dispatch)})()


def setup_inventory(monkeypatch):
    monkeypatch.setattr(production, "get_inventory", lambda client: dict(client.inventory))
    monkeypatch.setattr(
        production,
        "select_item",
        lambda client, item, allow_swap=True: client.inventory.get(item, 0) > 0,
    )


def test_campfire_process_requires_inventory_gain_and_preserves_exact_job_evidence(monkeypatch):
    client = Client(
        {"id": "minecraft:campfire", "state": {"lit": "true"}},
        {"minecraft:beef": 1, "minecraft:cooked_beef": 0},
    )
    setup_inventory(monkeypatch)

    def add(c, pos, item):
        c.inventory[item] -= 1
        return {"placed": True}

    def complete(c, pos, item, timeout):
        c.inventory["minecraft:cooked_beef"] += 1
        return {"cooking_complete": True}

    monkeypatch.setattr(production, "add_campfire_item", add)
    monkeypatch.setattr(production, "poll_campfire_completion", complete)
    result = production.run_production(
        client,
        {
            "family": "campfire",
            "position": [1, 2, 3],
            "action": "process",
            "quantity": 1,
            "item_id": "minecraft:beef",
            "expected_output": "minecraft:cooked_beef",
            "pickup_timeout": 0,
        },
        guard=lambda: None,
    )
    assert result["verified"] is True and result["completed"] == 1
    assert result["evidence"]["inventory_before"]["minecraft:cooked_beef"] == 0
    assert result["evidence"]["inventory_after"]["minecraft:cooked_beef"] == 1


def test_campfire_fails_when_input_is_observed_but_output_is_not_collected(monkeypatch):
    client = Client(
        {"id": "minecraft:soul_campfire", "state": {"lit": "true"}},
        {"minecraft:salmon": 1, "minecraft:cooked_salmon": 0},
    )
    setup_inventory(monkeypatch)
    monkeypatch.setattr(production, "add_campfire_item", lambda *args: {"placed": True})
    monkeypatch.setattr(
        production, "poll_campfire_completion", lambda *args: {"cooking_complete": True}
    )
    with pytest.raises(TimeoutError):
        production.run_production(
            client,
            {
                "family": "soul_campfire",
                "position": [0, 64, 0],
                "action": "process",
                "item_id": "minecraft:salmon",
                "expected_output": "minecraft:cooked_salmon",
                "pickup_timeout": 0,
            },
            guard=lambda: None,
        )


def test_composter_consumption_and_collection_require_inventory_evidence(monkeypatch):
    client = Client(
        {"id": "minecraft:composter", "state": {"level": "2"}},
        {"minecraft:wheat_seeds": 1, "minecraft:bone_meal": 0},
    )
    setup_inventory(monkeypatch)

    def compost(c, pos, item):
        c.inventory[item] -= 1
        c.block = {"id": "minecraft:composter", "state": {"level": "3"}}
        return {"status": "composted", "compost_success": True}

    monkeypatch.setattr(production, "compost_item", compost)
    result = production.run_production(
        client,
        {
            "family": "composter",
            "position": [1, 2, 3],
            "action": "process",
            "item_id": "minecraft:wheat_seeds",
            "quantity": 1,
        },
        guard=lambda: None,
    )
    assert result["verified"] is True and result["input_consumed"] == 1

    client.block = {"id": "minecraft:composter", "state": {"level": "8"}}
    monkeypatch.setattr(
        production, "extract_compost", lambda c, p: {"ok": True, "extraction_attempted": True}
    )
    with pytest.raises(TimeoutError):
        production.run_production(
            client,
            {
                "family": "composter",
                "position": [1, 2, 3],
                "action": "collect",
                "pickup_timeout": 0,
            },
            guard=lambda: None,
        )


def test_cauldron_transfer_needs_both_state_and_inventory_postconditions(monkeypatch):
    client = Client(
        {"id": "minecraft:cauldron", "state": {}}, {"minecraft:water_bucket": 1, "minecraft:bucket": 0}
    )
    setup_inventory(monkeypatch)

    def fill(c, pos, bucket):
        c.block = {"id": "minecraft:water_cauldron", "state": {"level": "3"}}
        c.inventory[bucket] -= 1
        c.inventory["minecraft:bucket"] += 1
        return {"ok": True}

    monkeypatch.setattr(production, "use_cauldron_bucket", fill)
    result = production.run_production(
        client,
        {
            "family": "cauldron",
            "position": [1, 2, 3],
            "action": "process",
            "content": "water",
            "item_id": "minecraft:water_bucket",
            "pickup_timeout": 0,
        },
        guard=lambda: None,
    )
    assert result["verified"] is True
    assert result["evidence"]["output_id"] == "minecraft:bucket"


def test_cauldron_selects_exact_bucket_without_hotbar_swap(monkeypatch):
    client = Client(
        {"id": "minecraft:cauldron", "state": {}}, {"minecraft:lava_bucket": 1, "minecraft:bucket": 0}
    )
    setup_inventory(monkeypatch)
    selected = []
    monkeypatch.setattr(
        production,
        "select_item",
        lambda c, item, allow_swap: selected.append((item, allow_swap)) or True,
    )
    monkeypatch.setattr(production, "use_cauldron_bucket", lambda *a: {"ok": True})
    monkeypatch.setattr(
        production,
        "_snapshot",
        lambda c, ids: {item: (0 if item == "minecraft:bucket" else 1) for item in ids},
    )
    with pytest.raises(TimeoutError):
        production.run_production(
            client,
            {
                "family": "cauldron",
                "position": [1, 2, 3],
                "action": "process",
                "content": "lava",
                "item_id": "minecraft:lava_bucket",
                "pickup_timeout": 0,
            },
            guard=lambda: None,
        )
    assert selected == [("minecraft:lava_bucket", False)]


def test_campfire_batch_checks_all_inputs_before_first_mutation(monkeypatch):
    client = Client(
        {"id": "minecraft:campfire", "state": {"lit": "true"}},
        {"minecraft:beef": 1, "minecraft:cooked_beef": 0},
    )
    setup_inventory(monkeypatch)
    mutate = []
    monkeypatch.setattr(
        production, "add_campfire_item", lambda *a: mutate.append(a) or {"placed": True}
    )
    with pytest.raises(RuntimeError, match="Insufficient campfire input"):
        production.run_production(
            client,
            {
                "family": "campfire",
                "position": [1, 2, 3],
                "action": "process",
                "item_id": "minecraft:beef",
                "expected_output": "minecraft:cooked_beef",
                "quantity": 2,
            },
            guard=lambda: None,
        )
    assert mutate == []


def test_composter_extract_requires_ok_and_empty_hand(monkeypatch):
    client = Client(
        {"id": "minecraft:composter", "state": {"level": "8"}},
        {"minecraft:bone_meal": 0, "minecraft:stick": 1},
    )
    setup_inventory(monkeypatch)
    receipt = []

    def extract(c, pos):
        receipt.append(c.selected_slot)
        c.inventory["minecraft:bone_meal"] += 1
        c.block = {"id": "minecraft:composter", "state": {"level": "0"}}
        return {"ok": True, "extraction_attempted": True}

    monkeypatch.setattr(production, "extract_compost", extract)
    result = production.run_production(
        client, {"family": "composter", "position": [1, 2, 3], "action": "collect"}, guard=lambda: None
    )
    assert result["verified"] and result["evidence"]["bone_meal_gain"] == 1
    assert receipt == [0]


def test_composter_extract_rejects_failed_receipt_even_if_attempted(monkeypatch):
    client = Client({"id": "minecraft:composter", "state": {"level": "8"}}, {"minecraft:bone_meal": 0})
    setup_inventory(monkeypatch)
    monkeypatch.setattr(
        production, "extract_compost", lambda *a: {"ok": False, "extraction_attempted": True}
    )
    with pytest.raises(RuntimeError, match="Composter extraction failed"):
        production.run_production(
            client,
            {"family": "composter", "position": [1, 2, 3], "action": "collect"},
            guard=lambda: None,
        )


def test_guard_and_job_validation_fail_before_mutation(monkeypatch):
    client = Client(
        {"id": "minecraft:composter", "state": {"level": "0"}}, {"minecraft:wheat_seeds": 1}
    )
    setup_inventory(monkeypatch)
    called = []

    def forbidden(*args):
        called.append(True)
        raise AssertionError("must not reach mutation")

    monkeypatch.setattr(production, "compost_item", forbidden)
    with pytest.raises(RuntimeError, match="unsafe"):
        production.run_production(
            client,
            {
                "family": "composter",
                "position": [1, 2, 3],
                "action": "process",
                "item_id": "minecraft:wheat_seeds",
            },
            guard=lambda: (_ for _ in ()).throw(RuntimeError("unsafe")),
        )
    assert called == []
    with pytest.raises(ValueError):
        production.run_production(
            client,
            {
                "family": "composter",
                "position": [1, True, 3],
                "action": "process",
                "item_id": "minecraft:wheat_seeds",
            },
            guard=lambda: None,
        )
