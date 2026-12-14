import pytest

from baritone_client.common import utility_beacons as beacons


class Client:
    def __init__(self, blocks=None, inventory=None, state=None, screen=None):
        self.blocks = blocks or {}
        self.inventory = inventory or []
        self.state = state or {"effects": []}
        self.screen = screen or {}
        self.calls = []
        self.selected_slot = 0
        self.transport = self

    def dispatch(self, route, payload):
        self.calls.append((route, payload))
        if route == "get_block":
            return dict(self.blocks[tuple(payload[k] for k in ("x", "y", "z"))])
        if route == "get_inventory":
            return {
                "snapshot_valid": True,
                "selected_slot": self.selected_slot,
                "inventory": self.inventory,
            }
        if route == "get_state":
            return self.state
        if route == "get_screen":
            return self.screen
        if route == "select_slot":
            self.selected_slot = payload["slot"]
            return {"selected_slot": payload["slot"]}
        if route == "place_block":
            pos = tuple(payload[k] for k in ("x", "y", "z"))
            self.blocks[pos] = {"id": payload["block"], "state": {}, "loaded": True}
            stack = self.inventory[self.selected_slot]
            stack["count"] -= 1
            if stack["count"] == 0:
                stack["id"] = "minecraft:air"
            return {"placed": True, "postcondition_verified": True}
        raise AssertionError(route)


def block(block_id, **state):
    return {"id": block_id, "state": state, "loaded": True, "block_entity": {"active": True}}


def slots(item="minecraft:air", count=0):
    return [
        {"slot": i, "id": item if i == 0 else "minecraft:air", "count": count if i == 0 else 0}
        for i in range(36)
    ]


def test_conduit_activation_requires_active_block_and_player_effect():
    client = Client(
        {(0, 64, 0): block("minecraft:conduit")},
        state={"effects": [{"id": "minecraft:conduit_power", "duration": 100, "amplifier": 0}]},
    )
    result = beacons.run_beacon(
        client, {"family": "conduit", "position": [0, 64, 0], "action": "activate"}, guard=lambda: None
    )
    assert result["verified"] is True
    assert result["evidence"]["active"] is True


def test_conduit_does_not_claim_activation_without_effect():
    client = Client({(0, 64, 0): block("minecraft:conduit")})
    with pytest.raises(RuntimeError, match="effect"):
        beacons.run_beacon(
            client,
            {"family": "conduit", "position": [0, 64, 0], "action": "check_power"},
            guard=lambda: None,
        )


def test_beacon_requires_exact_payment_and_menu_levels():
    client = Client({(0, 64, 0): block("minecraft:beacon")}, inventory=slots())
    with pytest.raises(ValueError, match="payment"):
        beacons.run_beacon(
            client,
            {
                "family": "beacon",
                "position": [0, 64, 0],
                "action": "activate",
                "payment": "minecraft:stick",
                "source_slot": 0,
                "primary_effect": "minecraft:speed",
            },
            guard=lambda: None,
        )


def test_beacon_activation_stages_exact_payment_and_verifies_effect(monkeypatch):
    client = Client({(0, 64, 0): block("minecraft:beacon")})
    menu = {
        "type": "BeaconMenu",
        "levels": 2,
        "primary_effect": "",
        "secondary_effect": "",
        "sync_id": 7,
        "workstation_token": "token",
        "total_slots": 37,
    }
    selected = {**menu, "primary_effect": "minecraft:speed", "secondary_effect": ""}
    source_indexes = []
    monkeypatch.setattr(
        beacons,
        "place_known_input",
        lambda client, screen, source, target, **kw: source_indexes.append(source)
        or {**screen, "slots": [{"id": kw["item_id"], "count": 1}]},
    )
    monkeypatch.setattr(beacons, "workstation_action", lambda *a, **kw: selected)
    inventories = iter(
        (
            {"inventory": [{"id": "minecraft:iron_ingot", "count": 1}], "snapshot_valid": True},
            {"inventory": [{"id": "minecraft:iron_ingot", "count": 0}], "snapshot_valid": True},
        )
    )
    monkeypatch.setattr(beacons, "_inventory", lambda client: next(inventories))
    states = iter(
        (
            {"main_hand": "minecraft:air", "off_hand": "minecraft:air", "effects": []},
            {"effects": []},
            {"effects": [{"id": "minecraft:speed", "duration": 100, "amplifier": 0}]},
        )
    )

    def dispatch(client, route, payload):
        if route == "get_screen":
            return {"type": "InventoryMenu", "sync_id": 0, "cursor_empty": True}
        if route == "get_state":
            return next(states)
        if route == "interact_block":
            return {"accepted": True}
        if route == "close_screen":
            return {}
        raise AssertionError(route)

    monkeypatch.setattr(beacons, "_dispatch", dispatch)
    screens = iter((menu, selected))
    monkeypatch.setattr(beacons, "get_screen", lambda client: next(screens))
    result = beacons.run_beacon(
        client,
        {
            "family": "beacon",
            "position": [0, 64, 0],
            "action": "activate",
            "payment": "minecraft:iron_ingot",
            "source_slot": 0,
            "primary_effect": "minecraft:speed",
        },
        guard=lambda: None,
    )
    assert result["verified"] is True
    assert result["evidence"]["payment_count_before"] == 1
    assert result["evidence"]["closed_screen"]["sync_id"] == 0
    assert source_indexes == [28]


def test_build_frame_preflights_all_empty_positions_and_explicit_costs(monkeypatch):
    client = Client(
        {
            (0, 64, 0): block("minecraft:beacon"),
            (0, 63, 0): block("minecraft:air"),
            (1, 63, 0): block("minecraft:stone"),
        },
        inventory=slots("minecraft:iron_block", 2),
    )
    with pytest.raises(RuntimeError, match="occupied"):
        beacons.run_beacon(
            client,
            {
                "family": "beacon",
                "position": [0, 64, 0],
                "action": "build_frame",
                "blocks": [
                    {
                        "position": [0, 63, 0],
                        "item": "minecraft:iron_block",
                        "support_face": "up",
                        "hotbar_slot": 0,
                    },
                    {
                        "position": [1, 63, 0],
                        "item": "minecraft:iron_block",
                        "support_face": "up",
                        "hotbar_slot": 0,
                    },
                ],
                "costs": {"minecraft:iron_block": 2},
            },
            guard=lambda: None,
        )
    assert not any(route == "place_block" for route, _ in client.calls)


def test_build_frame_rejects_out_of_pyramid_bounds_and_cost_mismatch():
    client = Client({(0, 64, 0): block("minecraft:beacon")})
    job = {
        "family": "beacon",
        "position": [0, 64, 0],
        "action": "build_frame",
        "blocks": [
            {
                "position": [5, 63, 0],
                "item": "minecraft:iron_block",
                "support_face": "up",
                "hotbar_slot": 0,
            }
        ],
        "costs": {"minecraft:iron_block": 1},
    }
    with pytest.raises(ValueError, match="pyramid"):
        beacons.run_beacon(client, job, guard=lambda: None)


def test_build_frame_places_allowlisted_material_and_checks_cost():
    client = Client(
        {(0, 64, 0): block("minecraft:beacon"), (0, 63, 0): block("minecraft:air")},
        inventory=slots("minecraft:iron_block", 1),
    )
    result = beacons.run_beacon(
        client,
        {
            "family": "beacon",
            "position": [0, 64, 0],
            "action": "build_frame",
            "blocks": [
                {
                    "position": [0, 63, 0],
                    "item": "minecraft:iron_block",
                    "support_face": "up",
                    "hotbar_slot": 0,
                }
            ],
            "costs": {"minecraft:iron_block": 1},
        },
        guard=lambda: None,
    )
    assert result["verified"] is True
    assert result["evidence"]["placements"][0]["block"]["id"] == "minecraft:iron_block"


def test_beacon_open_requires_empty_hands_and_inventory_menu():
    client = Client()
    client.state = {"main_hand": "minecraft:diamond", "off_hand": "minecraft:air"}
    with pytest.raises(RuntimeError, match="empty main hand"):
        beacons._open_beacon(client, (0, 64, 0), lambda: None)
    assert not any(route == "interact_block" for route, _ in client.calls)


def test_guard_runs_before_world_mutation():
    client = Client()
    with pytest.raises(RuntimeError, match="unsafe"):
        beacons.run_beacon(
            client,
            {
                "family": "beacon",
                "position": [0, 64, 0],
                "action": "build_frame",
                "blocks": [],
                "costs": {},
            },
            guard=lambda: (_ for _ in ()).throw(RuntimeError("unsafe")),
        )
    assert client.calls == []


def test_conduit_uses_water_on_frame_rings_only():
    item = "minecraft:prismarine"
    client = Client(
        {(0, 64, 0): block("minecraft:conduit"), (2, 64, 1): block("minecraft:water")},
        inventory=slots(item, 1),
    )
    entry = {"item": item, "support_face": "up", "hotbar_slot": 0}
    job = {
        "family": "conduit",
        "position": [0, 64, 0],
        "action": "build_frame",
        "blocks": [entry],
        "costs": {item: 1},
    }
    for point in ([2, 65, 1], [1, 64, 1]):
        entry["position"] = point
        with pytest.raises(ValueError, match="rings"):
            beacons.run_beacon(client, job, guard=lambda: None)
    assert client.calls == []
    entry["position"] = [2, 64, 1]
    assert beacons.run_beacon(client, job, guard=lambda: None)["verified"]


@pytest.mark.parametrize("requested", ["minecraft:speed", "minecraft:haste"])
def test_power_check_opens_and_closes_without_payment(monkeypatch, requested):
    client = Client(
        {(0, 64, 0): block("minecraft:beacon")}, state={"effects": [{"id": requested, "duration": 100}]}
    )
    events = []

    def opened(client, position, guard):
        events.append("open")
        return {"primary_effect": "minecraft:speed", "levels": 1}

    monkeypatch.setattr(beacons, "_open_beacon", opened)
    monkeypatch.setattr(beacons, "_close_beacon", lambda client: events.append("close"))
    job = {"action": "check_power", "family": "beacon", "effect": requested, "position": [0, 64, 0]}
    if requested == "minecraft:speed":
        assert beacons.run_beacon(client, job, guard=lambda: None)["verified"]
    else:
        with pytest.raises(ValueError, match="not selected"):
            beacons.run_beacon(client, job, guard=lambda: None)
    assert events == ["open", "close"]
    assert all(route in {"get_block", "get_state"} for route, _ in client.calls)
