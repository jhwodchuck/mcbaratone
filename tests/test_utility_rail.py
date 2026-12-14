import pytest

from baritone_client.common.utility_rail import run_rail, validate_route
from baritone_client.common import utility_rail


class Transport:
    def __init__(self, handler):
        self.handler = handler
        self.calls = []

    def dispatch(self, command, params):
        self.calls.append((command, params))
        return self.handler(command, params)


class Client:
    def __init__(self, handler):
        self.transport = Transport(handler)


def ok(data):
    return {"success": True, "data": data}


def test_route_shape_covers_corner_and_uphill_slope():
    path = validate_route([[0, 0, 0], [1, 0, 0], [1, 0, 1], [1, 1, 2]])
    assert [row["shape"] for row in path] == [
        "east_west",
        "south_west",
        "ascending_south",
        "north_south",
    ]


@pytest.mark.parametrize(
    "route",
    [
        [[0, 0, 0]],
        [[0, 0, 0], [2, 0, 0]],
        [[0, 0, 0], [1, 2, 0]],
        [[0, 0, 0], [1, 0, 0], [0, 0, 0]],
        [[0, 0, 0], [0, 1, 0]],
        [[0, 0, 0], [1, 1, 0], [1, 1, 1]],
    ],
)
def test_invalid_or_unbounded_rail_geometry_fails_closed(route):
    with pytest.raises(ValueError):
        validate_route(route)


def test_build_preflights_all_cells_then_places_and_verifies_exact_shapes():
    route = [[0, 5, 0], [1, 5, 0]]
    expected = {tuple(row["position"]): row["shape"] for row in validate_route(route)}

    def handler(command, params):
        if command == "get_inventory":
            return ok(
                {"inventory": [{"id": "minecraft:rail", "count": 8, "slot": 0}], "selected_slot": 0}
            )
        if command == "select_slot":
            return ok({"selected_slot": params["slot"]})
        if command == "get_version":
            return ok({"capabilities": {"utility_blocks_v1": True}})
        if command == "get_block":
            pos = (params["x"], params["y"], params["z"])
            if pos in expected:
                shape = (
                    expected[pos]
                    if any(
                        call[0] == "place_block"
                        and (call[1]["x"], call[1]["y"], call[1]["z"]) in expected
                        for call in client.transport.calls
                    )
                    else None
                )
                return ok(
                    {
                        "loaded": True,
                        "id": "minecraft:rail" if shape else "minecraft:air",
                        "state": {"shape": shape} if shape else {},
                    }
                )
            return ok({"loaded": True, "id": "minecraft:stone", "state": {}})
        if command == "place_block":
            return ok({"placed": True, "postcondition_verified": True})
        raise AssertionError(command)

    client = Client(handler)
    # Place evidence is followed by a get_block pass; this fake marks each target as placed.
    result = run_rail(
        client,
        {"family": "rail", "action": "build", "route": route, "max_blocks": 2},
        guard=lambda: None,
    )
    assert result["verified"] is True
    assert len(result["placements"]) == 2


def test_build_refuses_occupied_target_before_any_placement():
    client = Client(
        lambda command, params: ok(
            {"capabilities": {"utility_blocks_v1": True}}
            if command == "get_version"
            else (
                {"inventory": [{"id": "minecraft:rail", "count": 8, "slot": 0}], "selected_slot": 0}
                if command == "get_inventory"
                else {"loaded": True, "id": "minecraft:rail", "state": {"shape": "east_west"}}
            )
        )
    )
    with pytest.raises(RuntimeError, match="empty targets"):
        run_rail(
            client,
            {"family": "rail", "action": "build", "route": [[0, 1, 0], [1, 1, 0]], "max_blocks": 2},
            guard=lambda: None,
        )
    assert not any(command == "place_block" for command, _ in client.transport.calls)


def test_route_requires_explicit_cells_and_per_cell_family_list():
    client = Client(lambda command, params: ok({"capabilities": {"utility_blocks_v1": True}}))
    with pytest.raises(ValueError, match="explicit route"):
        run_rail(
            client, {"family": "rail", "action": "validate", "position": [0, 0, 0]}, guard=lambda: None
        )
    with pytest.raises(ValueError, match="one supported rail family"):
        run_rail(
            client,
            {
                "family": "rail",
                "action": "validate",
                "route": [[0, 0, 0], [1, 0, 0]],
                "families": ["rail"],
            },
            guard=lambda: None,
        )


def test_mount_requires_exact_uuid_and_verified_rider_postcondition():
    client = Client(
        lambda command, params: ok(
            {"capabilities": {"utility_blocks_v1": True}}
            if command == "get_version"
            else {
                "minecart_uuid": "cart-a",
                "riding": True,
                "player_riding": True,
                "occupied": True,
                "postcondition_verified": True,
            }
        )
    )
    result = run_rail(
        client,
        {
            "family": "rail",
            "action": "mount",
            "route": [[0, 0, 0], [1, 0, 0]],
            "minecart_uuid": "cart-a",
        },
        guard=lambda: None,
    )
    assert result["verified"] is True
    assert result["rider"]["player_riding"] is True

    wrong = Client(
        lambda command, params: ok(
            {"capabilities": {"utility_blocks_v1": True}}
            if command == "get_version"
            else {
                "minecart_uuid": "cart-b",
                "riding": True,
                "player_riding": True,
                "occupied": True,
                "postcondition_verified": True,
            }
        )
    )
    with pytest.raises(RuntimeError, match="not verified"):
        run_rail(
            wrong,
            {
                "family": "rail",
                "action": "mount",
                "route": [[0, 0, 0], [1, 0, 0]],
                "minecart_uuid": "cart-a",
            },
            guard=lambda: None,
        )


def test_guard_failure_prevents_mount_request():
    client = Client(lambda command, params: ok({"capabilities": {"utility_blocks_v1": True}}))

    def reject():
        raise RuntimeError("unsafe")

    with pytest.raises(RuntimeError, match="unsafe"):
        run_rail(
            client,
            {
                "family": "rail",
                "action": "mount",
                "route": [[0, 0, 0], [1, 0, 0]],
                "minecart_uuid": "cart-a",
            },
            guard=reject,
        )
    assert not any(command == "minecart_rider" for command, _ in client.transport.calls)


def test_ride_requires_observed_track_and_exact_cart_rider_to_destination(monkeypatch):
    route = [[0, 0, 0], [1, 0, 0]]
    statuses = iter(
        [
            {
                "minecart_uuid": "cart-a",
                "position": {"x": 0.5, "y": 0, "z": 0.5},
                "riding": True,
                "player_riding": True,
                "occupied": True,
            },
            {
                "minecart_uuid": "cart-a",
                "position": {"x": 1.5, "y": 0, "z": 0.5},
                "riding": True,
                "player_riding": True,
                "occupied": True,
            },
        ]
    )

    def handler(command, params):
        if command == "get_version":
            return ok({"capabilities": {"utility_blocks_v1": True}})
        if command == "get_block":
            x = params["x"]
            return ok({"loaded": True, "id": "minecraft:rail", "state": {"shape": "east_west"}})
        if command == "minecart_rider":
            return ok(next(statuses))
        raise AssertionError(command)

    ticks = iter([0.0, 0.1, 0.2, 0.3])
    monkeypatch.setattr(utility_rail.time, "monotonic", lambda: next(ticks, 0.3))
    monkeypatch.setattr(utility_rail.time, "sleep", lambda _duration: None)
    client = Client(handler)
    result = run_rail(
        client,
        {"family": "rail", "action": "ride", "route": route, "minecart_uuid": "cart-a", "timeout": 1},
        guard=lambda: None,
    )
    assert result["verified"] is True
    assert result["rider_verified"] is True
    assert result["position"] == {"x": 1.5, "y": 0, "z": 0.5}


def test_ride_aborts_if_minecart_uuid_changes_mid_route(monkeypatch):
    responses = iter(
        [
            {
                "minecart_uuid": "cart-a",
                "position": {"x": 0.5, "y": 0, "z": 0.5},
                "riding": True,
                "player_riding": True,
                "occupied": True,
            },
            {
                "minecart_uuid": "cart-b",
                "position": {"x": 1.5, "y": 0, "z": 0.5},
                "riding": True,
                "player_riding": True,
                "occupied": True,
            },
        ]
    )

    def handler(command, params):
        if command == "get_version":
            return ok({"capabilities": {"utility_blocks_v1": True}})
        if command == "get_block":
            return ok({"loaded": True, "id": "minecraft:rail", "state": {"shape": "east_west"}})
        if command == "minecart_rider":
            return ok(next(responses))
        raise AssertionError(command)

    ticks = iter([0.0, 0.1, 0.2])
    monkeypatch.setattr(utility_rail.time, "monotonic", lambda: next(ticks, 0.2))
    monkeypatch.setattr(utility_rail.time, "sleep", lambda _duration: None)
    client = Client(handler)
    with pytest.raises(RuntimeError, match="identity or rider state changed"):
        run_rail(
            client,
            {
                "family": "rail",
                "action": "ride",
                "route": [[0, 0, 0], [1, 0, 0]],
                "minecart_uuid": "cart-a",
                "timeout": 1,
            },
            guard=lambda: None,
        )


@pytest.mark.parametrize("sample_x", [[0.5, 1.5], [0.5, 1.24, 1.4, 1.5], [1.5]])
def test_travel_mounts_rides_to_confirmed_destination_then_dismounts_once(monkeypatch, sample_x):
    route = [[0, 0, 0], [1, 0, 0]]
    idle = {
        "minecart_uuid": "cart-a",
        "position": {"x": 0.5, "y": 0, "z": 0.5},
        "riding": False,
        "player_riding": False,
        "occupied": False,
    }
    aboard = {**idle, "riding": True, "player_riding": True, "occupied": True}
    samples = [{**aboard, "position": {"x": x, "y": 0, "z": 0.5}} for x in sample_x]
    statuses = iter([idle, *samples])
    actions = []

    def handler(command, params):
        if command == "get_version":
            return ok({"capabilities": {"utility_blocks_v1": True}})
        if command == "get_block":
            return ok({"loaded": True, "id": "minecraft:rail", "state": {"shape": "east_west"}})
        if command == "minecart_rider":
            actions.append(params["action"])
            if params["action"] == "status":
                return ok(next(statuses))
            if params["action"] == "mount":
                return ok({**aboard, "postcondition_verified": True})
            if params["action"] == "dismount":
                return ok({**idle, "postcondition_verified": True})
        raise AssertionError(command)

    ticks = iter([0.0, 0.1, 0.2, 0.3])
    monkeypatch.setattr(utility_rail.time, "monotonic", lambda: next(ticks, 0.3))
    monkeypatch.setattr(utility_rail.time, "sleep", lambda _duration: None)
    guard_calls = []
    result = run_rail(
        Client(handler),
        {"family": "rail", "action": "travel", "route": route, "minecart_uuid": "cart-a", "timeout": 1},
        guard=lambda: guard_calls.append("checked"),
    )
    assert result["verified"] is True
    assert result["destination_confirmed"] is True
    assert actions == ["status", "mount"] + ["status"] * len(sample_x) + ["dismount"]
    assert len(guard_calls) >= 4


def test_travel_does_not_dismount_if_destination_is_uncertain(monkeypatch):
    idle = {
        "minecart_uuid": "cart-a",
        "position": {"x": 0.5, "y": 0, "z": 0.5},
        "riding": False,
        "player_riding": False,
        "occupied": False,
    }
    aboard = {**idle, "riding": True, "player_riding": True, "occupied": True}
    statuses = iter([idle, aboard])
    stale_progress = {**aboard, "position": {"x": 0.75, "y": 0, "z": 0.5}}
    actions = []

    def handler(command, params):
        if command == "get_version":
            return ok({"capabilities": {"utility_blocks_v1": True}})
        if command == "get_block":
            return ok({"loaded": True, "id": "minecraft:rail", "state": {"shape": "east_west"}})
        if command == "minecart_rider":
            actions.append(params["action"])
            if params["action"] == "status":
                return ok(next(statuses, stale_progress))
            if params["action"] == "mount":
                return ok({**aboard, "postcondition_verified": True})
        raise AssertionError(command)

    ticks = iter([0.0, 0.1, 0.2, 0.4, 0.6, 0.8, 1.0, 1.2])
    monkeypatch.setattr(utility_rail.time, "monotonic", lambda: next(ticks, 1.2))
    monkeypatch.setattr(utility_rail.time, "sleep", lambda _duration: None)
    client = Client(handler)
    with pytest.raises(TimeoutError):
        run_rail(
            client,
            {
                "family": "rail",
                "action": "travel",
                "route": [[0, 0, 0], [1, 0, 0]],
                "minecart_uuid": "cart-a",
                "timeout": 1,
            },
            guard=lambda: None,
        )
    assert "dismount" not in actions


def test_only_lower_rail_slopes_in_a_run_of_rises():
    path = validate_route([[0, 0, 0], [1, 1, 0], [2, 2, 0], [3, 2, 0]])
    assert [row["shape"] for row in path] == [
        "ascending_east",
        "ascending_east",
        "east_west",
        "east_west",
    ]
