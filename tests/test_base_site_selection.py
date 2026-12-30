from types import SimpleNamespace

import pytest

from baritone_client.automator.phases import base_construction
from baritone_client.automator.phases.base_construction import BaseConstructionHandler
from baritone_client.common import base, surface_recovery
from baritone_client.common.base import _find_flat_site_in_view
from baritone_client.common.tasks import (
    ProgressRecoveryRequired,
    SurvivalRecoveryRequired,
)


def _flat_patch(origin_x, origin_z, size=9, ground_y=63):
    return [
        {"x": x, "y": ground_y, "z": z, "id": "minecraft:grass_block"}
        for x in range(origin_x, origin_x + size)
        for z in range(origin_z, origin_z + size)
    ]


def test_flat_site_selection_returns_nearest_clear_7x7_origin():
    voxels = _flat_patch(-4, -4)

    assert _find_flat_site_in_view(voxels, (0, 64, 0), radius=4, footprint=7) == (
        -3,
        64,
        -3,
    )


def test_flat_site_selection_rejects_liquid_and_overhead_obstruction():
    voxels = _flat_patch(-3, -3, size=7)
    voxels.append({"x": 0, "y": 64, "z": 0, "id": "minecraft:water"})
    assert _find_flat_site_in_view(voxels, (0, 64, 0), radius=3, footprint=7) is None

    voxels[-1] = {"x": 0, "y": 66, "z": 0, "id": "minecraft:cobblestone"}
    assert _find_flat_site_in_view(voxels, (0, 64, 0), radius=3, footprint=7) is None


def test_flat_site_selection_allows_natural_tree_blocks_to_be_cleared():
    voxels = _flat_patch(-3, -3, size=7)
    voxels.append({"x": 0, "y": 66, "z": 0, "id": "minecraft:oak_log"})
    assert _find_flat_site_in_view(voxels, (0, 64, 0), radius=3, footprint=7) == (
        -3,
        64,
        -3,
    )


def test_find_flat_ground_refuses_false_surface_arrival(monkeypatch):
    class Transport:
        def dispatch(self, route, payload):
            if route == "get_state":
                return {"block_position": {"x": -28, "y": 46, "z": 60}}
            if route == "get_block":
                return {
                    "id": (
                        "minecraft:stone"
                        if payload["y"] == 65
                        else "minecraft:air"
                    )
                }
            if route == "get_view":
                raise AssertionError("must not select a site while still underground")
            raise AssertionError(route)

    monkeypatch.setattr(
        "baritone_client.common.automation_utils.safe_goto",
        lambda *_args, **_kwargs: True,
    )

    assert (
        base.find_flat_ground(
            SimpleNamespace(transport=Transport()), radius=24, footprint=7
        )
        is None
    )


def test_find_flat_ground_uses_bounded_surface_recovery(monkeypatch):
    class Transport:
        def __init__(self):
            self.state_reads = 0

        def dispatch(self, route, payload):
            if route == "get_state":
                self.state_reads += 1
                y = 62 if self.state_reads == 1 else 70
                return {"block_position": {"x": 12, "y": y, "z": 8}}
            if route == "get_block":
                return {"id": "minecraft:stone" if payload["y"] == 69 else "minecraft:air"}
            if route == "get_view":
                return {"voxels": _flat_patch(8, 4)}
            if route == "chat":
                return {}
            raise AssertionError(route)

    monkeypatch.setattr(
        "baritone_client.common.automation_utils.safe_goto",
        lambda *_args, **_kwargs: False,
    )
    recovered = []
    monkeypatch.setattr(
        "baritone_client.common.surface_recovery.reach_dry_surface",
        lambda *_args, **_kwargs: recovered.append(True) or (12, 70, 8),
    )

    assert base.find_flat_ground(
        SimpleNamespace(transport=Transport()), radius=24, footprint=7
    ) == (9, 64, 5)
    assert recovered == [True]


def test_surface_recovery_aborts_if_surface_command_moves_downward(monkeypatch):
    class Transport:
        def __init__(self):
            self.state_reads = 0
            self.calls = []

        def dispatch(self, route, payload):
            self.calls.append((route, payload))
            if route == "get_state":
                self.state_reads += 1
                y = 62 if self.state_reads == 1 else 59
                return {"block_position": {"x": 4, "y": y, "z": 4}}
            return {}

    transport = Transport()
    monkeypatch.setattr(
        surface_recovery.time,
        "monotonic",
        iter([0.0, 0.0, 1.0]).__next__,
    )
    monkeypatch.setattr(surface_recovery.time, "sleep", lambda _seconds: None)

    assert surface_recovery.reach_dry_surface(
        SimpleNamespace(transport=transport),
        origin=(4, 62, 4),
        expected_y=70,
        goto=lambda *_args, **_kwargs: False,
        command_timeout=10.0,
    ) is None
    assert ("cancel", {}) in transport.calls


def test_breathing_air_budget_includes_preliminary_shore_attempt(monkeypatch):
    calls = []
    monkeypatch.setattr(
        surface_recovery,
        "_swim_to_loaded_dry_shore",
        lambda *_args, **kwargs: calls.append(kwargs) or None,
    )
    monkeypatch.setattr(
        surface_recovery,
        "_start_loaded_column_ascent",
        lambda *_args, **_kwargs: False,
    )
    clock_values = iter((0.0,))

    class Transport:
        def dispatch(self, route, payload):
            if route == "get_state":
                return {"block_position": {"x": 0, "y": 60, "z": 0}}
            return {}

    assert not surface_recovery.reach_breathing_air(
        SimpleNamespace(transport=Transport()),
        timeout=5.0,
        ensure_alive=lambda *_args: None,
        sleep=lambda _seconds: None,
        clock=lambda: next(clock_values, 6.0),
    )
    assert calls and calls[0]["timeout"] == 5.0
    assert calls[0]["deadline"] == 5.0


def test_breathing_air_does_not_claim_success_with_zero_oxygen(monkeypatch):
    monkeypatch.setattr(
        surface_recovery, "_swim_to_loaded_dry_shore", lambda *_a, **_k: None
    )
    monkeypatch.setattr(
        surface_recovery,
        "_start_loaded_column_ascent",
        lambda *_a, **_k: False,
    )
    states = iter(
        (
            {"block_position": {"x": 0, "y": 60, "z": 0}},
            {
                "block_position": {"x": 0, "y": 64, "z": 0},
                "oxygen": 0,
            },
        )
    )

    last = {"block_position": {"x": 0, "y": 64, "z": 0}, "oxygen": 0}
    clock = iter((0.0, 0.5, 1.0, 1.5))

    class Transport:
        def dispatch(self, route, payload):
            if route == "get_state":
                return next(states, last)
            if route == "get_block":
                return {"id": "minecraft:air"}
            return {}

    assert not surface_recovery.reach_breathing_air(
        SimpleNamespace(transport=Transport()),
        timeout=5.0,
        ensure_alive=lambda *_args: None,
        sleep=lambda _seconds: None,
        clock=lambda: next(clock, 5.0),
    )


def test_surface_recovery_uses_loaded_dry_terrain_before_surface_command():
    class Transport:
        def dispatch(self, route, payload):
            if route == "find_blocks":
                return {"found": [{"x": 20, "y": 69, "z": 4}]}
            if route == "get_state":
                return {"block_position": {"x": 20, "y": 70, "z": 4}}
            if route == "get_block":
                return {"id": "minecraft:air"}
            return {}

    destinations = []
    reached = surface_recovery.reach_dry_surface(
        SimpleNamespace(transport=Transport()),
        origin=(4, 62, 4),
        expected_y=70,
        goto=lambda _client, *position, **_kwargs: destinations.append(position)
        or True,
    )

    assert reached == (20, 70, 4)
    assert destinations == [(20, 70, 4)]


def test_dry_surface_uses_expected_y_ascent_before_horizontal_candidates(
    monkeypatch,
):
    class Transport:
        def __init__(self):
            self.levels = iter((62, 66))
            self.calls = []

        def dispatch(self, route, payload):
            self.calls.append((route, payload))
            if route == "find_blocks":
                return {"found": []}
            if route == "get_state":
                return {
                    "block_position": {
                        "x": 4,
                        "y": next(self.levels),
                        "z": 4,
                    }
                }
            if route == "get_block":
                return {
                    "id": (
                        "minecraft:water"
                        if int(payload["y"]) <= 65
                        else "minecraft:air"
                    )
                }
            return {}

    transport = Transport()
    monkeypatch.setattr(surface_recovery.time, "sleep", lambda _seconds: None)

    assert surface_recovery.reach_dry_surface(
        SimpleNamespace(transport=transport),
        origin=(4, 62, 4),
        expected_y=69,
        goto=lambda *_args, **_kwargs: False,
        command_timeout=10.0,
    ) == (4, 66, 4)
    assert ("goal", {"type": "yLevel", "value": 69}) in transport.calls
    assert not any(route == "find_blocks" for route, _payload in transport.calls)
    assert ("chat", {"message": "#surface"}) not in transport.calls


def test_vertical_progress_keeps_a_loaded_ascent_going():
    class Transport:
        def __init__(self):
            self.calls = []
            self.states = iter(
                (
                    {"block_position": {"x": 4, "y": 60, "z": 4}},
                    {"block_position": {"x": 4, "y": 61, "z": 4}},
                    {"block_position": {"x": 4, "y": 60, "z": 4}},
                    {"block_position": {"x": 4, "y": 62, "z": 4}},
                )
            )

        def dispatch(self, route, payload):
            self.calls.append((route, payload))
            if route == "get_state":
                return next(self.states, {"block_position": {"x": 4, "y": 62, "z": 4}})
            if route == "get_block":
                return {
                    "id": (
                        "minecraft:water"
                        if int(payload["y"]) <= 62
                        else "minecraft:air"
                    )
                }
            return {}

    transport = Transport()
    now = [0.0]

    def pause(seconds):
        # Each poll takes 1.6 s: the third one is past the first 3 s window.
        now[0] += 1.6 if seconds == 0.5 else seconds

    assert surface_recovery.reach_breathing_air(
        SimpleNamespace(transport=transport),
        timeout=10.0,
        ensure_alive=lambda *_args: None,
        sleep=pause,
        clock=lambda: now[0],
    )
    assert ("goal", {"type": "yLevel", "value": 62}) in transport.calls
    # Reaching y=61 resets the ascent progress window; the fallback must not
    # fire merely because the original window elapsed while the route climbed.
    assert ("chat", {"message": "#surface"}) not in transport.calls


def test_breathing_air_reaches_loaded_shore_before_sinking(monkeypatch):
    class Transport:
        def __init__(self):
            self.calls = []
            self.states = iter(
                (
                    {"block_position": {"x": 4, "y": 60, "z": 4}, "eyes_in_water": False},
                )
            )

        def dispatch(self, route, payload):
            self.calls.append((route, payload))
            if route == "get_state":
                return next(self.states)
            if route == "get_block":
                return {
                    "id": (
                        "minecraft:water"
                        if int(payload["y"]) <= 62
                        else "minecraft:air"
                    )
                }
            return {}

    shore_origins = []
    monkeypatch.setattr(
        surface_recovery,
        "_swim_to_loaded_dry_shore",
        lambda _client, origin, **_kwargs: shore_origins.append(origin)
        or (12, 63, 4),
    )

    assert surface_recovery.reach_breathing_air(
        SimpleNamespace(transport=Transport()),
        timeout=10.0,
        ensure_alive=lambda *_args: None,
        sleep=lambda _seconds: None,
        clock=lambda clock=iter((0.0, 0.5)): next(clock, 0.5),
    )
    assert shore_origins == [(4, 60, 4)]


def test_loaded_shore_route_does_not_accept_air_over_water(monkeypatch):
    class Transport:
        def __init__(self):
            self.calls = []
            self.states = iter(
                (
                    {
                        "block_position": {"x": -437, "y": 9, "z": 14},
                        "is_pathing": True,
                    },
                    {
                        "block_position": {"x": -430, "y": 12, "z": 14},
                        "is_pathing": True,
                    },
                )
            )

        def dispatch(self, route, payload):
            self.calls.append((route, payload))
            if route == "get_state":
                return next(self.states)
            if route == "get_block":
                x, y = int(payload["x"]), int(payload["y"])
                if x == -437 and y == 8:
                    return {"id": "minecraft:water"}
                if x == -430 and y == 11:
                    return {"id": "minecraft:stone"}
                return {"id": "minecraft:air"}
            return {}

    transport = Transport()
    monkeypatch.setattr(
        surface_recovery,
        "_loaded_dry_shore_candidates",
        lambda *_args, **_kwargs: [(-430, 12, 14)],
    )
    monkeypatch.setattr(surface_recovery.time, "sleep", lambda _seconds: None)

    reached = surface_recovery._swim_to_loaded_dry_shore(
        SimpleNamespace(transport=transport),
        (-437, 4, 14),
        timeout=5.0,
    )

    assert reached == (-430, 12, 14)
    assert transport.calls.count(("cancel", {})) == 2


def test_stable_surface_recovery_continues_past_air_over_water(monkeypatch):
    class Transport:
        def __init__(self):
            self.calls = []
            self.states = iter(
                (
                    {"block_position": {"x": -437, "y": 4, "z": 14}},
                    {"block_position": {"x": -437, "y": 8, "z": 14}},
                    {"block_position": {"x": -437, "y": 8, "z": 14}},
                    {"block_position": {"x": -430, "y": 12, "z": 14}},
                )
            )

        def dispatch(self, route, payload):
            self.calls.append((route, payload))
            if route == "get_state":
                return next(self.states, {"block_position": {"x": -430, "y": 12, "z": 14}})
            if route == "get_block":
                x, y = int(payload["x"]), int(payload["y"])
                if x == -437 and y == 7:
                    return {"id": "minecraft:water"}
                if x == -430 and y == 11:
                    return {"id": "minecraft:stone"}
                return {"id": "minecraft:air"}
            return {}

    transport = Transport()
    monkeypatch.setattr(
        surface_recovery,
        "_swim_to_loaded_dry_shore",
        lambda *_args, **_kwargs: None,
    )
    monkeypatch.setattr(
        surface_recovery,
        "_start_loaded_column_ascent",
        lambda *_args, **_kwargs: True,
    )

    now = [0.0]

    def pause(seconds):
        now[0] += 7.5 if seconds == 0.5 else seconds  # one poll outlasts the 7 s window

    assert surface_recovery.reach_breathing_air(
        SimpleNamespace(transport=transport),
        timeout=20.0,
        ensure_alive=lambda *_args: None,
        require_stable_support=True,
        sleep=pause,
        clock=lambda: now[0],
    )
    assert ("chat", {"message": "#surface"}) in transport.calls


def test_stable_loaded_ascent_targets_feet_air_above_water():
    class Transport:
        def __init__(self):
            self.calls = []

        def dispatch(self, route, payload):
            self.calls.append((route, payload))
            if route == "get_block":
                return {
                    "id": (
                        "minecraft:water"
                        if int(payload["y"]) <= 8
                        else "minecraft:air"
                    )
                }
            return {}

    transport = Transport()
    assert surface_recovery._start_loaded_column_ascent(
        SimpleNamespace(transport=transport),
        (-437, 4, 14),
        require_stable_support=True,
    )
    assert ("goal", {"type": "yLevel", "value": 9}) in transport.calls


def test_stable_loaded_ascent_skips_one_block_air_gap_below_support(monkeypatch):
    from baritone_client.common import inventory

    class Transport:
        def __init__(self):
            self.calls = []
            self.blocks = {
                7: "minecraft:air",
                8: "minecraft:dirt",
                9: "minecraft:air",
                10: "minecraft:air",
            }

        def dispatch(self, route, payload):
            self.calls.append((route, payload))
            if route == "get_block":
                block_y = int(payload["y"])
                return {"id": self.blocks.get(block_y, "minecraft:water")}
            if route == "break_block":
                self.blocks[int(payload["y"])] = "minecraft:air"
                return {"accepted": True}
            return {}

    transport = Transport()
    monkeypatch.setattr(inventory, "select_item", lambda *_args, **_kwargs: True)
    monkeypatch.setattr(surface_recovery.time, "sleep", lambda _seconds: None)
    assert surface_recovery._start_loaded_column_ascent(
        SimpleNamespace(transport=transport),
        (-437, 4, 14),
        require_stable_support=True,
    )
    assert ("goal", {"type": "yLevel", "value": 9}) in transport.calls
    assert ("break_block", {"x": -437, "y": 8, "z": 14}) in transport.calls


def test_stable_surface_places_carried_support_below_air_pocket(monkeypatch):
    from baritone_client.common import harness_ops, inventory

    class Transport:
        supported = False

        def dispatch(self, route, payload):
            if route == "get_block":
                return {
                    "id": (
                        "minecraft:cobblestone"
                        if self.supported
                        else "minecraft:water"
                    )
                }
            return {}

    transport = Transport()
    client = SimpleNamespace(transport=transport)
    placements = []
    monkeypatch.setattr(
        inventory,
        "get_inventory",
        lambda _client: {"minecraft:cobblestone": 591},
    )
    monkeypatch.setattr(inventory, "select_item", lambda *_args, **_kwargs: True)
    monkeypatch.setattr(harness_ops, "available", lambda: True)

    def place(_client, x, y, z, material, allow_break):
        placements.append((x, y, z, material, allow_break))
        transport.supported = True
        return True

    monkeypatch.setattr(harness_ops, "place_block_exact", place)

    assert surface_recovery._place_support_below_breathing_position(
        client, (-437, 9, 14)
    )
    assert placements == [
        (-437, 8, 14, "minecraft:cobblestone", False)
    ]


def test_stable_surface_excavates_adjacent_supported_ledge(monkeypatch):
    from baritone_client.common import inventory, navigation

    origin = (-437, 9, 14)
    target = (-436, 9, 14)
    blocks = {
        (-436, 8, 14): "minecraft:stone",
        target: "minecraft:stone",
        (-436, 10, 14): "minecraft:stone",
    }
    state = {"block_position": {"x": origin[0], "y": origin[1], "z": origin[2]}}
    calls = []

    class Transport:
        def dispatch(self, route, payload):
            calls.append((route, payload))
            if route == "get_block":
                position = (int(payload["x"]), int(payload["y"]), int(payload["z"]))
                return {"id": blocks.get(position, "minecraft:air")}
            if route == "break_block":
                position = (int(payload["x"]), int(payload["y"]), int(payload["z"]))
                blocks[position] = "minecraft:air"
                return {"accepted": True}
            if route == "get_state":
                return state
            return {}

    client = SimpleNamespace(transport=Transport())
    monkeypatch.setattr(inventory, "select_item", lambda *_args, **_kwargs: True)

    def move(_client, x, y, z, **_kwargs):
        state["block_position"] = {"x": x, "y": y, "z": z}
        return True

    monkeypatch.setattr(navigation, "goto", move)
    monkeypatch.setattr(surface_recovery.time, "sleep", lambda _seconds: None)

    assert surface_recovery._excavate_supported_breathing_ledge(
        client, origin
    ) == target
    broken = [payload for route, payload in calls if route == "break_block"]
    assert broken == [
        {"x": -436, "y": 10, "z": 14},
        {"x": -436, "y": 9, "z": 14},
    ]


def test_loaded_shore_candidates_reject_lower_cave_ledges():
    class Transport:
        def dispatch(self, route, payload):
            if route == "find_blocks":
                return {
                    "found": [
                        {"x": 10, "y": 50, "z": 4},
                        {"x": 12, "y": 62, "z": 4},
                    ]
                }
            if route == "get_block":
                return {"id": "minecraft:air"}
            return {}

    candidates = surface_recovery._loaded_dry_shore_candidates(
        SimpleNamespace(transport=Transport()),
        (4, 62, 4),
    )

    assert candidates == [(12, 63, 4)]


def test_stalled_aquatic_ascent_yields_to_excavation_without_route_retries(
    monkeypatch,
):
    class Transport:
        def __init__(self):
            self.calls = []

        def dispatch(self, route, payload):
            self.calls.append((route, payload))
            if route == "get_state":
                return {"block_position": {"x": 4, "y": 62, "z": 4}}
            if route == "get_block":
                return {"id": "minecraft:water"}
            if route == "get_inventory":
                return {"inventory": []}
            if route == "find_blocks":
                return {"found": []}
            return {}

    transport = Transport()
    monkeypatch.setattr(
        surface_recovery.time,
        "monotonic",
        iter((0.0, 0.0, 13.0)).__next__,
    )
    monkeypatch.setattr(surface_recovery.time, "sleep", lambda _seconds: None)

    assert surface_recovery.reach_dry_surface(
        SimpleNamespace(transport=transport),
        origin=(4, 62, 4),
        expected_y=69,
        goto=lambda *_args, **_kwargs: False,
        command_timeout=90.0,
    ) is None
    assert ("goal", {"type": "yLevel", "value": 69}) in transport.calls
    assert sum(
        route == "find_blocks"
        for route, _payload in transport.calls
    ) == 1
    assert not any(route == "goto" for route, _payload in transport.calls)


def test_stalled_aquatic_ascent_builds_supported_shallow_water_walkway(
    monkeypatch,
):
    class Transport:
        def __init__(self):
            self.calls = []
            self.position = (4, 62, 4)
            self.selected_slot = 2
            self.selected = "minecraft:dirt"
            self.blocks = {
                (x, 60, 4): "minecraft:dirt"
                for x in range(5, 9)
            }
            self.blocks.update(
                {
                    (x, y, 4): "minecraft:water"
                    for x in range(4, 9)
                    for y in (61, 62)
                }
            )

        def dispatch(self, route, payload):
            self.calls.append((route, payload))
            if route == "get_state":
                x, y, z = self.position
                return {"block_position": {"x": x, "y": y, "z": z}}
            if route == "get_block":
                position = (payload["x"], payload["y"], payload["z"])
                return {"id": self.blocks.get(position, "minecraft:air")}
            if route == "get_inventory":
                # select_item verifies the swap landed by re-reading
                # selected_slot, so the mock must report it like the bridge.
                return {
                    "selected_slot": self.selected_slot,
                    "inventory": [
                        {
                            "slot": 2,
                            "id": "minecraft:dirt",
                            "count": 2,
                        },
                        {
                            "slot": 3,
                            "id": "minecraft:dark_oak_planks",
                            "count": 3,
                        },
                        {
                            "slot": 4,
                            "id": "minecraft:dark_oak_log",
                            "count": 3,
                        }
                    ]
                }
            if route == "place_block":
                position = (payload["x"], payload["y"], payload["z"])
                self.blocks[position] = self.selected
                return {"placed": True}
            if route == "select_slot":
                self.selected_slot = payload["slot"]
                self.selected = {
                    2: "minecraft:dirt",
                    3: "minecraft:dark_oak_planks",
                    4: "minecraft:dark_oak_log",
                }[payload["slot"]]
                return {}
            return {}

    transport = Transport()

    def goto(_client, x, y, z, **_kwargs):
        transport.position = (x, y, z)
        return True

    monkeypatch.setattr(
        surface_recovery.time,
        "monotonic",
        iter((0.0, 0.0, 13.0)).__next__,
    )
    monkeypatch.setattr(surface_recovery.time, "sleep", lambda _seconds: None)

    assert surface_recovery.reach_dry_surface(
        SimpleNamespace(transport=transport),
        origin=(4, 62, 4),
        expected_y=63,
        goto=goto,
        command_timeout=90.0,
    ) == (8, 63, 4)
    assert [
        payload
        for route, payload in transport.calls
        if route == "place_block"
    ] == [
        {"x": x, "y": y, "z": 4}
        for x in range(5, 9)
        for y in (61, 62)
    ]


def test_deep_surface_water_uses_verified_loaded_shore_route(monkeypatch):
    class Transport:
        def __init__(self):
            self.calls = []
            self.position = (4, 62, 4)
            self.route_started = False

        def dispatch(self, route, payload):
            self.calls.append((route, payload))
            if route == "get_state":
                if self.route_started:
                    self.position = (12, 63, 4)
                x, y, z = self.position
                return {
                    "block_position": {"x": x, "y": y, "z": z},
                    "is_pathing": True,
                }
            if route == "get_block":
                position = (payload["x"], payload["y"], payload["z"])
                if position == (12, 62, 4):
                    return {"id": "minecraft:grass_block"}
                if position[1] <= 62:
                    return {"id": "minecraft:water"}
                return {"id": "minecraft:air"}
            if route == "get_inventory":
                return {"inventory": []}
            if route == "find_blocks":
                return {
                    "found": [
                        {
                            "x": 12,
                            "y": 62,
                            "z": 4,
                            "id": "minecraft:grass_block",
                        }
                    ]
                }
            if route == "goto":
                self.route_started = True
                return {"started": True}
            return {}

    transport = Transport()
    monkeypatch.setattr(
        surface_recovery.time,
        "monotonic",
        iter((0.0, 0.0, 13.0, 20.0, 20.0, 21.0)).__next__,
    )
    monkeypatch.setattr(surface_recovery.time, "sleep", lambda _seconds: None)

    assert surface_recovery.reach_dry_surface(
        SimpleNamespace(transport=transport),
        origin=(4, 62, 4),
        expected_y=63,
        goto=lambda *_args, **_kwargs: False,
        command_timeout=90.0,
    ) == (12, 63, 4)
    assert ("goto", {"x": 12, "y": 63, "z": 4}) in transport.calls


def test_surface_recovery_excavates_when_all_surface_routes_fail(monkeypatch):
    from baritone_client.common import build_site_recovery

    class Transport:
        def __init__(self):
            self.state_reads = 0
            self.calls = []

        def dispatch(self, route, payload):
            self.calls.append((route, payload))
            if route == "get_state":
                self.state_reads += 1
                y = 62 if self.state_reads == 1 else 68
                return {"block_position": {"x": 424, "y": y, "z": 1}}
            return {}

    transport = Transport()
    monkeypatch.setattr(build_site_recovery.time, "sleep", lambda _seconds: None)
    clock = iter((0.0, 0.0, 1.0))
    monkeypatch.setattr(build_site_recovery.time, "monotonic", clock.__next__)

    assert build_site_recovery.excavate_surface_egress(
        SimpleNamespace(transport=transport),
        origin=(424, 62, 1),
        expected_y=70,
        timeout_per_attempt=10.0,
    ) == (424, 68, 1)
    assert any(route == "tunnel" for route, _payload in transport.calls)


def test_build_site_relocation_loads_a_different_dry_view(monkeypatch):
    from baritone_client.common import build_site_recovery

    class Transport:
        def __init__(self):
            self.state_reads = 0

        def dispatch(self, route, payload):
            if route == "get_state":
                self.state_reads += 1
                x = 0 if self.state_reads == 1 else 24
                return {"block_position": {"x": x, "y": 64, "z": 0}}
            if route == "find_blocks":
                return {"found": [{"x": 24, "y": 63, "z": 0}]}
            return {}

    destinations = []
    monkeypatch.setattr(
        build_site_recovery, "destination_safe", lambda *_args: True
    )

    assert build_site_recovery.relocate_build_site_search(
        SimpleNamespace(transport=Transport()),
        attempt=1,
        goto=lambda _client, *position, **_kwargs: destinations.append(position)
        or True,
    )
    assert destinations == [(24, 64, 0)]


def test_build_site_relocation_rejects_same_level_cave_floor(monkeypatch):
    from baritone_client.common import build_site_recovery

    class Transport:
        def __init__(self):
            self.state_reads = 0

        def dispatch(self, route, payload):
            if route == "get_state":
                self.state_reads += 1
                y = 62 if self.state_reads == 1 else 69
                x = 0 if self.state_reads == 1 else 28
                return {"block_position": {"x": x, "y": y, "z": 0}}
            if route == "find_blocks":
                return {
                    "found": [
                        {"x": 20, "y": 62, "z": 0},
                        {"x": 28, "y": 68, "z": 0},
                    ]
                }
            return {}

    destinations = []
    monkeypatch.setattr(
        build_site_recovery, "destination_safe", lambda *_args: True
    )

    assert build_site_recovery.relocate_build_site_search(
        SimpleNamespace(transport=Transport()),
        attempt=1,
        minimum_y=66,
        goto=lambda _client, *position, **_kwargs: destinations.append(position)
        or True,
    )
    assert destinations == [(28, 69, 0)]


def test_base_site_failure_yields_without_phase_retry_burn(monkeypatch):
    class Resources:
        get_summary = lambda *_args, **_kwargs: {"inventory": {}}

    class State:
        def __init__(self):
            self.custom_data = {}
            self.saved = 0

        def save_checkpoint(self, *_args):
            self.saved += 1

    monkeypatch.setattr(
        base_construction, "find_flat_ground", lambda *_args, **_kwargs: None
    )
    monkeypatch.setattr(
        base_construction, "get_player_pos", lambda *_args: (424, 62, 1)
    )
    monkeypatch.setattr(
        base_construction, "surface_y_at", lambda *_args: 70
    )
    monkeypatch.setattr(
        "baritone_client.common.build_site_recovery.relocate_build_site_search",
        lambda *_args, **_kwargs: False,
    )
    state = State()

    with pytest.raises(ProgressRecoveryRequired):
        BaseConstructionHandler._resolve_build_location(
            SimpleNamespace(),
            Resources(),
            state,
        )

    assert state.saved == 1
    assert state.custom_data["base_site_search_attempts"] == 1


def test_unprovisioned_remote_build_site_is_unsafe_to_return_to():
    from baritone_client.common.build_site_recovery import (
        unprovisioned_remote_build_site,
    )

    client = SimpleNamespace(
        transport=SimpleNamespace(
            dispatch=lambda route, _payload: {
                "block_position": {"x": 63, "y": 61, "z": 507},
                "food_level": 20,
            }
        )
    )

    assert unprovisioned_remote_build_site(
        client,
        site=(-214, 68, 135),
        inventory_summary={"minecraft:iron_ingot": 67},
    )
    assert not unprovisioned_remote_build_site(
        client,
        site=(-214, 68, 135),
        inventory_summary={"minecraft:bread": 4},
    )


def test_base_phase_relocates_when_local_view_has_no_build_site(monkeypatch):
    class Resources:
        phase_ready_result = lambda *_args, **_kwargs: None
        check_phase_requirements = lambda *_args, **_kwargs: {}
        get_summary = lambda *_args, **_kwargs: {"inventory": {}}
        refresh_inventory = lambda *_args, **_kwargs: None

    class State:
        def __init__(self):
            self.custom_data = {}
            self.saved = 0

        def update_position(self, *_args):
            return None

        def save_checkpoint(self, *_args):
            self.saved += 1

    sites = iter((None, (100, 64, 100)))
    relocated = []

    def find_site(*_args, **kwargs):
        return next(sites) if kwargs.get("footprint") == 7 else None

    monkeypatch.setattr(base_construction, "recover_health", lambda *_a, **_k: True)
    monkeypatch.setattr(
        base_construction, "wait_for_safe_daylight", lambda *_a, **_k: True
    )
    monkeypatch.setattr(base_construction, "find_flat_ground", find_site)
    monkeypatch.setattr(
        "baritone_client.common.build_site_recovery.relocate_build_site_search",
        lambda *_a, **_k: relocated.append(True) or True,
    )
    monkeypatch.setattr(base_construction, "build_good_house", lambda *_a: True)
    monkeypatch.setattr(base_construction, "setup_base", lambda *_a: (True, None))
    monkeypatch.setattr(
        base_construction, "establish_wheat_farm", lambda *_a, **_k: None
    )
    monkeypatch.setattr(
        base_construction, "get_player_pos", lambda *_a: (100, 64, 100)
    )

    state = State()
    result = BaseConstructionHandler().execute(
        SimpleNamespace(), Resources(), state
    )

    assert result.success
    assert relocated == [True]
    assert state.custom_data["base_location"] == (100, 64, 100)


def test_base_phase_retires_unprovisioned_remote_origin(monkeypatch):
    class Resources:
        get_summary = lambda *_args, **_kwargs: {
            "inventory": {"minecraft:iron_ingot": 67}
        }

    class State:
        def __init__(self):
            self.custom_data = {
                "base_build_origin": [-214, 68, 135],
                "base_construction_repair_attempts": 2,
            }
            self.saved = 0

        def update_position(self, *_args):
            return None

        def save_checkpoint(self, *_args):
            self.saved += 1

    client = SimpleNamespace(
        transport=SimpleNamespace(
            dispatch=lambda route, _payload: {
                "block_position": {"x": 63, "y": 61, "z": 507},
                "food_level": 20,
            }
        )
    )
    monkeypatch.setattr(
        base_construction,
        "find_flat_ground",
        lambda *_args, **_kwargs: (64, 63, 508),
    )
    monkeypatch.setattr(
        base_construction, "get_player_pos", lambda *_args: (63, 61, 507)
    )

    state = State()
    location = BaseConstructionHandler._resolve_build_location(
        client,
        Resources(),
        state,
    )

    assert location == (64, 63, 508)
    assert state.custom_data["base_build_origin"] == [64, 63, 508]
    assert "base_construction_repair_attempts" not in state.custom_data
    assert state.saved == 2


def test_build_survival_margin_rejects_low_food():
    client = SimpleNamespace(
        transport=SimpleNamespace(
            dispatch=lambda *_args, **_kwargs: {
                "health": 20.0,
                "food_level": 9,
                "is_dead": False,
            }
        )
    )

    assert not base._has_build_survival_margin(client)


def test_base_phase_refuses_exposed_night_work(monkeypatch):
    class Resources:
        def phase_ready_result(self, *_args, **_kwargs):
            return None

        def check_phase_requirements(self, *_args, **_kwargs):
            raise AssertionError("materials must not be gathered at night")

    monkeypatch.setattr(base_construction, "recover_health", lambda *_args, **_kwargs: True)
    monkeypatch.setattr(
        base_construction, "wait_for_safe_daylight", lambda *_args, **_kwargs: False
    )

    result = BaseConstructionHandler().execute(
        SimpleNamespace(), Resources(), SimpleNamespace()
    )

    assert not result.success
    assert "safe daylight" in result.reason


def test_setup_base_requires_verified_storage(monkeypatch, advancing_clock):
    monkeypatch.setattr(
        "baritone_client.common.inventory.time", advancing_clock()
    )
    monkeypatch.setattr("baritone_client.common.base.place_crafting_table", lambda *_args: True)
    monkeypatch.setattr("baritone_client.common.base.place_furnace", lambda *_args: True)
    monkeypatch.setattr("baritone_client.common.base.place_chest", lambda *_args: False)
    monkeypatch.setattr("baritone_client.common.base.place_bed", lambda *_args: False)

    from baritone_client.common.base import setup_base

    client = SimpleNamespace(
        transport=SimpleNamespace(
            dispatch=lambda _route, _payload: {
                "inventory": [], "armor": [], "offhand": []
            }
        )
    )
    success, location = setup_base(client, (10, 64, 20))

    assert not success
    assert location == (10, 64, 20)


def test_good_house_rechecks_daylight_before_placing_blocks(monkeypatch):
    client = SimpleNamespace()

    def inventory_count(_client, item_id):
        if item_id == "minecraft:cobblestone":
            return 64
        if item_id.endswith("_planks"):
            return 144
        return 0

    monkeypatch.setattr(base, "count_item", inventory_count)
    monkeypatch.setattr(base, "wait_for_safe_daylight", lambda _client: False)
    monkeypatch.setattr(
        base,
        "robust_place",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(
            AssertionError("house placement must not begin without daylight")
        ),
    )

    assert not base.build_good_house(client, 10, 64, 20)


def test_base_phase_reuses_saved_in_progress_house_origin(monkeypatch):
    class Resources:
        def phase_ready_result(self, *_args, **_kwargs):
            return None

        def check_phase_requirements(self, *_args, **_kwargs):
            return {}

        def get_summary(self):
            return {"inventory": {}}

        def refresh_inventory(self):
            return None

    class State:
        def __init__(self):
            self.custom_data = {"base_build_origin": [-9, 78, -122]}
            self.saved = 0

        def update_position(self, *_args):
            return None

        def save_checkpoint(self, *_args):
            self.saved += 1

    built = []

    def find_flat_ground_stub(*_args, **kwargs):
        # A saved in-progress house origin must be reused, not researched --
        # only the unrelated farm-placement search (footprint=5) may call
        # find_flat_ground here.
        if kwargs.get("footprint") != 5:
            raise AssertionError("a saved in-progress origin must be reused")
        return (100, 64, 100)

    monkeypatch.setattr(base_construction, "recover_health", lambda *_args, **_kwargs: True)
    monkeypatch.setattr(base_construction, "wait_for_safe_daylight", lambda *_args, **_kwargs: True)
    monkeypatch.setattr(base_construction, "find_flat_ground", find_flat_ground_stub)
    monkeypatch.setattr(
        base_construction,
        "build_good_house",
        lambda _client, x, y, z: built.append((x, y, z)) or True,
    )
    monkeypatch.setattr(base_construction, "setup_base", lambda *_args: (True, None))
    monkeypatch.setattr(base_construction, "establish_wheat_farm", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(base_construction, "get_player_pos", lambda *_args: (0, 64, 0))

    state = State()
    result = BaseConstructionHandler().execute(SimpleNamespace(), Resources(), state)

    assert result.success
    assert built == [(-9, 78, -122)]
    assert "base_build_origin" not in state.custom_data
    assert state.custom_data["base_location"] == (-9, 78, -122)


def test_remote_recovery_position_stages_at_saved_house_before_building(monkeypatch):
    class Transport:
        def __init__(self):
            self.calls = []

        def dispatch(self, route, _payload):
            self.calls.append((route, _payload))
            if route == "get_state":
                return {"block_position": {"x": -103, "y": 61, "z": 275}}
            if route == "chat":
                return {}
            raise AssertionError(route)

    resources = SimpleNamespace(
        phase_ready_result=lambda *_args, **_kwargs: None,
        check_phase_requirements=lambda *_args, **_kwargs: {},
        get_summary=lambda: {"inventory": {}},
    )

    class State:
        def __init__(self):
            self.custom_data = {"base_build_origin": [6, 114, -12]}
            self.saved = 0

        def save_checkpoint(self, *_args):
            self.saved += 1

    destinations = []
    monkeypatch.setattr(base_construction, "recover_health", lambda *_a, **_k: True)
    monkeypatch.setattr(base_construction, "wait_for_safe_daylight", lambda *_a, **_k: True)
    monkeypatch.setattr(
        base_construction, "_wait_for_path_completion", lambda *_a, **_k: True
    )
    monkeypatch.setattr(
        base_construction,
        "goto",
        lambda _client, x, y, z, **_kwargs: destinations.append((x, y, z))
        or False,
    )
    monkeypatch.setattr(
        base_construction,
        "build_good_house",
        lambda *_a, **_k: (_ for _ in ()).throw(
            AssertionError("remote player must stage before block placement")
        ),
    )

    state = State()
    result = BaseConstructionHandler().execute(
        SimpleNamespace(transport=Transport()), resources, state
    )

    assert not result.success
    assert destinations == [(9, 115, -14)]
    assert "base_construction_repair_attempts" not in state.custom_data
    assert state.custom_data["base_site_return_failures"] == 1
    assert state.saved == 1


def test_repeatedly_repaired_unreachable_house_is_relocated(monkeypatch):
    """An old partial shell must not trap the phase in an endless return loop."""

    class Resources:
        def phase_ready_result(self, *_args, **_kwargs):
            return None

        def check_phase_requirements(self, *_args, **_kwargs):
            return {}

        def get_summary(self):
            return {"inventory": {}}

    class State:
        def __init__(self):
            self.custom_data = {
                "base_build_origin": [235, 64, 113],
                "base_construction_repair_attempts": 5,
            }
            self.saved = 0

        def save_checkpoint(self, *_args):
            self.saved += 1

    monkeypatch.setattr(base_construction, "recover_health", lambda *_a, **_k: True)
    monkeypatch.setattr(
        base_construction, "wait_for_safe_daylight", lambda *_a, **_k: True
    )
    monkeypatch.setattr(
        BaseConstructionHandler,
        "_stage_at_build_site",
        classmethod(lambda *_a, **_k: False),
    )

    state = State()
    result = BaseConstructionHandler().execute(
        SimpleNamespace(), Resources(), state
    )

    assert not result.success
    assert "base_build_origin" not in state.custom_data
    assert "base_construction_repair_attempts" not in state.custom_data
    assert state.saved == 1


def test_second_failed_return_relocates_even_without_build_repairs(monkeypatch):
    class Resources:
        phase_ready_result = lambda *_args, **_kwargs: None
        check_phase_requirements = lambda *_args, **_kwargs: {}
        get_summary = lambda *_args, **_kwargs: {"inventory": {}}

    class State:
        custom_data = {
            "base_build_origin": [-12, 65, 56],
            "base_site_return_failures": 1,
        }

        def save_checkpoint(self, *_args):
            return None

    monkeypatch.setattr(base_construction, "recover_health", lambda *_a, **_k: True)
    monkeypatch.setattr(
        base_construction, "wait_for_safe_daylight", lambda *_a, **_k: True
    )
    monkeypatch.setattr(
        BaseConstructionHandler,
        "_stage_at_build_site",
        classmethod(lambda *_a, **_k: False),
    )

    state = State()
    result = BaseConstructionHandler().execute(
        SimpleNamespace(), Resources(), state
    )

    assert not result.success
    assert "base_build_origin" not in state.custom_data
    assert "base_site_return_failures" not in state.custom_data


def test_stage_at_build_site_accepts_loose_band_when_goto_stops_short(monkeypatch):
    """Baritone can stop short of goto's strict 4m goal yet leave the builder
    close enough to place the shell. _stage_at_build_site must trust the loose
    staging band, not goto's tolerance. Confirmed live: Bot08 looped failing a
    6.4m return it had effectively already completed."""
    # House origin (6, 114, -12); staging target (9, 115, -14). The player ends
    # up ~2m from the staging point after goto reports failure -> within band.
    positions = iter([
        {"block_position": {"x": 50, "y": 114, "z": -12}},   # entry: ~41m, not staged
        {"block_position": {"x": 7, "y": 114, "z": -13}},     # after goto: within band
    ])

    class Transport:
        def dispatch(self, route, _payload):
            if route == "get_state":
                return next(positions)
            return {}

    client = SimpleNamespace(transport=Transport())
    monkeypatch.setattr(base_construction, "goto", lambda *_a, **_k: False)

    assert BaseConstructionHandler._stage_at_build_site(client, 6, 114, -12) is True


def test_stage_at_build_site_fails_when_goto_leaves_player_out_of_band(monkeypatch):
    """If goto fails and the player is still far from the house, staging must
    still fail so the phase does not attempt block placement from afar."""
    positions = iter([
        {"block_position": {"x": 50, "y": 114, "z": -12}},   # entry: not staged
        {"block_position": {"x": 48, "y": 114, "z": -12}},    # after goto: still far
    ])

    class Transport:
        def dispatch(self, route, _payload):
            if route == "get_state":
                return next(positions)
            return {}

    client = SimpleNamespace(transport=Transport())
    monkeypatch.setattr(base_construction, "goto", lambda *_a, **_k: False)

    assert BaseConstructionHandler._stage_at_build_site(client, 6, 114, -12) is False


def test_base_phase_persists_established_wheat_farm_location(monkeypatch):
    """A successfully established farm must be recorded on custom_data so
    later phases (food/leather fallbacks) can find it without re-searching."""
    class Resources:
        def phase_ready_result(self, *_args, **_kwargs):
            return None

        def check_phase_requirements(self, *_args, **_kwargs):
            return {}

        def get_summary(self):
            return {"inventory": {}}

        def refresh_inventory(self):
            return None

    class State:
        def __init__(self):
            self.custom_data = {"base_build_origin": [-9, 78, -122]}

        def update_position(self, *_args):
            return None

        def save_checkpoint(self, *_args):
            return None

    monkeypatch.setattr(base_construction, "recover_health", lambda *_args, **_kwargs: True)
    monkeypatch.setattr(base_construction, "wait_for_safe_daylight", lambda *_args, **_kwargs: True)
    monkeypatch.setattr(base_construction, "find_flat_ground", lambda *_args, **_kwargs: (12, 70, 34))
    monkeypatch.setattr(base_construction, "build_good_house", lambda *_args, **_kwargs: True)
    monkeypatch.setattr(base_construction, "setup_base", lambda *_args, **_kwargs: (True, None))
    monkeypatch.setattr(base_construction, "establish_wheat_farm", lambda *_args, **_kwargs: (12, 70, 34))
    monkeypatch.setattr(base_construction, "get_player_pos", lambda *_args: (0, 64, 0))

    state = State()
    result = BaseConstructionHandler().execute(SimpleNamespace(), Resources(), state)

    assert result.success
    assert state.custom_data["wheat_farm"] == {"origin": [12, 70, 34]}


def test_failed_house_is_preserved_without_overlaying_dirt_fallback(monkeypatch):
    class Resources:
        def phase_ready_result(self, *_args, **_kwargs):
            return None

        def check_phase_requirements(self, *_args, **_kwargs):
            return {}

        def get_summary(self):
            return {"inventory": {}}

    class State:
        custom_data = {"base_build_origin": [-9, 78, -122]}

        def save_checkpoint(self, *_args):
            return None

    monkeypatch.setattr(base_construction, "recover_health", lambda *_args, **_kwargs: True)
    monkeypatch.setattr(base_construction, "wait_for_safe_daylight", lambda *_args, **_kwargs: True)
    monkeypatch.setattr(base_construction, "build_good_house", lambda *_args: False)
    monkeypatch.setattr(
        base_construction,
        "build_dirt_shelter",
        lambda *_args: (_ for _ in ()).throw(
            AssertionError("a dirt fallback must not overwrite the partial house")
        ),
    )

    result = BaseConstructionHandler().execute(
        SimpleNamespace(), Resources(), State()
    )

    assert not result.success


def test_recovered_house_progress_can_complete_base_without_rebuild(monkeypatch):
    resources = SimpleNamespace(
        phase_ready_result=lambda *_args, **_kwargs: None,
        check_phase_requirements=lambda *_args, **_kwargs: {},
        get_summary=lambda: {"inventory": {}},
        refresh_inventory=lambda: None,
        ensure_phase_supplies=lambda *_args, **_kwargs: SimpleNamespace(success=True),
    )

    class State:
        def __init__(self):
            self.custom_data = {
                "base_build_origin": [11, 70, 20],
                "base_construction_repair_attempts": 1,
            }
            self.saved = 0

        def update_position(self, *_args):
            return None

        def save_checkpoint(self, *_args):
            self.saved += 1

    calls = []
    handler = BaseConstructionHandler()
    monkeypatch.setattr(base_construction, "recover_health", lambda *_args, **_kwargs: True)
    monkeypatch.setattr(base_construction, "wait_for_safe_daylight", lambda *_args, **_kwargs: True)
    monkeypatch.setattr(base_construction, "build_good_house", lambda *_args, **_kwargs: False)
    monkeypatch.setattr(
        base,
        "summarize_house_progress",
        lambda *_args, **_kwargs: {
            "floor": 46,
            "shell": 64,
            "roof": 21,
            "floor_total": 49,
            "shell_total": 70,
            "roof_total": 49,
            "door_present": True,
        },
    )
    monkeypatch.setattr(
        base_construction.BaseConstructionHandler,
        "_ensure_starter_house_entryway",
        lambda *_args, **_kwargs: calls.append("entryway") or True,
    )
    monkeypatch.setattr(base_construction, "setup_base", lambda *_args, **_kwargs: (True, None))
    monkeypatch.setattr(base_construction, "get_player_pos", lambda *_args: (0, 64, 0))

    state = State()
    client = SimpleNamespace()
    result = handler.execute(client, resources, state)

    assert result.success
    assert "entryway" in calls
    assert state.custom_data.get("base_construction_repair_attempts") is None
    assert "base_build_origin" not in state.custom_data


def test_recovered_house_door_repairs_missing_support(monkeypatch):
    class DoorTransport:
        def __init__(self):
            self.support = "minecraft:air"
            self.door = "minecraft:air"

        def dispatch(self, route, payload):
            if route == "get_block":
                position = (payload["x"], payload["y"], payload["z"])
                if position == (10, 69, 20):
                    return {"id": self.support}
                if position == (10, 70, 20):
                    return {"id": self.door, "state": {"facing": "north"}}
                return {"id": "minecraft:air"}
            if route == "place_block":
                if self.support == "minecraft:air":
                    raise RuntimeError("door target has no support")
                self.door = payload["block"]
            return {}

    transport = DoorTransport()
    client = SimpleNamespace(transport=transport)
    support_repairs = []

    monkeypatch.setattr(
        "baritone_client.common.door_recovery.move_to_door_staging",
        lambda *_args, **_kwargs: True,
    )
    monkeypatch.setattr(base, "select_item", lambda *_args, **_kwargs: True)
    monkeypatch.setattr(
        base,
        "count_item",
        lambda _client, item_id: int(item_id == "minecraft:cobblestone"),
    )
    monkeypatch.setattr(
        base,
        "robust_place",
        lambda _client, x, y, z, item_id: (
            support_repairs.append((x, y, z, item_id)),
            setattr(transport, "support", item_id),
            True,
        )[-1],
    )
    monkeypatch.setattr(base.time, "sleep", lambda _seconds: None)

    assert base._place_north_wall_door(
        client,
        10,
        70,
        20,
        "minecraft:oak_door",
    )
    assert support_repairs == [(10, 69, 20, "minecraft:cobblestone")]


def test_old_house_with_strong_shell_and_roof_skips_endless_floor_repair():
    progress = {
        "floor": 33,
        "shell": 67,
        "roof": 47,
        "floor_total": 49,
        "shell_total": 70,
        "roof_total": 49,
        "door_present": False,
    }

    assert BaseConstructionHandler._should_continue_from_recovered_house(
        progress, attempt=201
    )


def test_unrecoverable_house_returns_retry_required(monkeypatch):
    resources = SimpleNamespace(
        phase_ready_result=lambda *_args, **_kwargs: None,
        check_phase_requirements=lambda *_args, **_kwargs: {},
        get_summary=lambda: {"inventory": {}},
        refresh_inventory=lambda: None,
        ensure_phase_supplies=lambda *_args, **_kwargs: SimpleNamespace(success=True),
    )

    class State:
        def __init__(self):
            self.custom_data = {"base_build_origin": [11, 70, 20]}
            self.saved = 0

        def update_position(self, *_args):
            return None

        def save_checkpoint(self, *_args):
            self.saved += 1

    monkeypatch.setattr(base_construction, "recover_health", lambda *_args, **_kwargs: True)
    monkeypatch.setattr(base_construction, "wait_for_safe_daylight", lambda *_args, **_kwargs: True)
    monkeypatch.setattr(base_construction, "build_good_house", lambda *_args, **_kwargs: False)
    monkeypatch.setattr(
        base,
        "summarize_house_progress",
        lambda *_args, **_kwargs: {
            "floor": 10,
            "shell": 1,
            "roof": 0,
            "floor_total": 49,
            "shell_total": 70,
            "roof_total": 49,
            "door_present": False,
        },
    )
    monkeypatch.setattr(
        base_construction.BaseConstructionHandler,
        "_ensure_starter_house_entryway",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(
            AssertionError("entryway should not be attempted without recoverable progress")
        ),
    )
    state = State()
    result = BaseConstructionHandler().execute(SimpleNamespace(), resources, state)

    assert not result.success
    assert result.reason == "Starter house was not completed; retry required"
    assert state.saved == 1


def test_low_hunger_house_failure_yields_without_charging_repair_attempt(monkeypatch):
    class Transport:
        def dispatch(self, route, _payload):
            if route == "chat":
                return {}
            assert route == "get_state"
            return {"health": 20, "food_level": 6}

    resources = SimpleNamespace(
        phase_ready_result=lambda *_args, **_kwargs: None,
        check_phase_requirements=lambda *_args, **_kwargs: {},
        get_summary=lambda: {"inventory": {}},
    )

    class State:
        def __init__(self):
            self.custom_data = {"base_build_origin": [11, 70, 20]}

        def save_checkpoint(self, *_args):
            return None

    monkeypatch.setattr(base_construction, "recover_health", lambda *_a, **_k: True)
    monkeypatch.setattr(base_construction, "wait_for_safe_daylight", lambda *_a, **_k: True)
    monkeypatch.setattr(base_construction, "build_good_house", lambda *_a, **_k: False)
    monkeypatch.setattr(base_construction, "eat_until_hunger", lambda *_a, **_k: False)
    monkeypatch.setattr(base_construction, "acquire_emergency_food", lambda *_a, **_k: False)

    state = State()
    with pytest.raises(SurvivalRecoveryRequired):
        BaseConstructionHandler().execute(
            SimpleNamespace(transport=Transport()), resources, state
        )

    assert "base_construction_repair_attempts" not in state.custom_data
    assert state.custom_data["base_survival_recovery_failures"] == 1


def test_low_health_after_house_failure_yields_before_repair_attempt(monkeypatch):
    transport = SimpleNamespace(
        dispatch=lambda route, _payload: {"health": 9, "food_level": 20}
    )
    monkeypatch.setattr(base_construction, "recover_health", lambda *_a, **_k: False)
    monkeypatch.setattr(
        base_construction, "acquire_emergency_food", lambda *_a, **_k: False
    )
    monkeypatch.setattr(
        base_construction,
        "eat_until_hunger",
        lambda *_a, **_k: (_ for _ in ()).throw(
            AssertionError("full hunger must not be treated as the health recovery")
        ),
    )

    with pytest.raises(SurvivalRecoveryRequired):
        BaseConstructionHandler()._recover_build_survival_or_yield(
            SimpleNamespace(transport=transport)
        )


def test_repeated_survival_abort_relocates_unsafe_build_origin(monkeypatch):
    class State:
        def __init__(self):
            self.custom_data = {
                "base_build_origin": [283, 64, 43],
                "base_survival_recovery_failures": 2,
            }
            self.saved = 0

        def save_checkpoint(self, *_args):
            self.saved += 1

    transport = SimpleNamespace(
        dispatch=lambda route, _payload: {"health": 20, "food_level": 11}
    )
    monkeypatch.setattr(base_construction, "eat_until_hunger", lambda *_a, **_k: False)
    monkeypatch.setattr(
        base_construction, "acquire_emergency_food", lambda *_a, **_k: False
    )
    relocation = {}

    def relocate(*_args, **kwargs):
        relocation.update(kwargs)
        return True

    monkeypatch.setattr(
        "baritone_client.common.build_site_recovery.relocate_build_site_search",
        relocate,
    )

    state = State()
    with pytest.raises(SurvivalRecoveryRequired):
        BaseConstructionHandler()._recover_build_survival_or_yield(
            SimpleNamespace(transport=transport),
            state=state,
            inventory_summary={},
        )

    assert "base_build_origin" not in state.custom_data
    assert "base_survival_recovery_failures" not in state.custom_data
    assert relocation["attempt_limit"] == 2
    assert state.saved == 1


def test_surface_ascent_uses_aquatic_recovery_before_coordinate_route(monkeypatch):
    """An aquatic build-site search must not spend minutes on an old route."""
    from baritone_client.common import site_selection

    calls = []

    class Transport:
        def __init__(self):
            self.position = (371, 62, 46)

        def dispatch(self, route, payload):
            if route == "get_state":
                x, y, z = self.position
                return {"block_position": {"x": x, "y": y, "z": z}}
            if route == "get_block":
                x, y, z = payload["x"], payload["y"], payload["z"]
                if (x, z) == (371, 46):           # the vine shaft
                    if 63 <= y <= 67:
                        return {"id": "minecraft:vine"}
                    if y == 62:
                        return {"id": "minecraft:water"}
                    return {"id": "minecraft:air"}
                return {"id": "minecraft:grass_block" if y == 67 else "minecraft:air"}
            if route == "get_view":
                return {"voxels": []}
            return {}

    def fake_goto(*_args, **_kwargs):
        raise AssertionError("coordinate routing must not precede aquatic recovery")

    monkeypatch.setattr(
        "baritone_client.common.automation_utils.safe_goto", fake_goto
    )
    monkeypatch.setattr(
        site_selection, "_restore_surface_navigation_policy", lambda _c: None
    )
    transport = Transport()

    def recover(*_args, **_kwargs):
        calls.append("aquatic")
        transport.position = (375, 63, 46)
        return transport.position

    monkeypatch.setattr(surface_recovery, "reach_dry_surface", recover)

    assert site_selection.find_flat_ground(
        SimpleNamespace(transport=transport), radius=8, footprint=1
    ) == (375, 63, 46)

    assert calls == ["aquatic"]


def test_place_torch_refuses_a_target_with_no_support_face(monkeypatch):
    """A floating torch target must fail fast instead of wedging the run.

    safe_place_block's scaffolding fallback builds support blocks, but a
    target floating in open air makes those supports unsupported too, so it
    recurses and floods the bridge with place_block calls. That flood trips
    the command circuit breaker OPEN, which then rejects the controller's own
    get_state/get_inventory supervision reads -- the automation stops, systemd
    restarts it into the same impossible target, and it crash-loops.
    """
    placed = []
    monkeypatch.setattr(base, "count_item", lambda _c, item: 8)
    monkeypatch.setattr(
        base, "robust_place",
        lambda *_a, **_k: placed.append(_a) or True,
    )
    # Every neighbour is air: nothing for the torch to attach to.
    client = SimpleNamespace(
        transport=SimpleNamespace(
            dispatch=lambda route, payload=None: {"id": "minecraft:air"}
        )
    )

    assert base.place_torch(client, 10, 70, 10) is False
    assert placed == [], "must not reach the placement primitive at all"


def test_place_torch_proceeds_when_a_neighbour_can_support_it(monkeypatch):
    """The floating-target guard must not block a legitimate wall torch."""
    solid = (10, 69, 10)  # floor beneath the target
    monkeypatch.setattr(base, "count_item", lambda _c, item: 8)
    monkeypatch.setattr(base, "robust_place", lambda *_a, **_k: True)
    monkeypatch.setattr(base, "is_position_safe", lambda *_a, **_k: True)
    monkeypatch.setattr(base.time, "sleep", lambda _s: None)

    def dispatch(route, payload=None):
        if route == "get_block":
            key = (payload["x"], payload["y"], payload["z"])
            return {"id": "minecraft:stone" if key == solid else "minecraft:air"}
        return {}

    client = SimpleNamespace(transport=SimpleNamespace(dispatch=dispatch))

    assert base.place_torch(client, 10, 70, 10) is True
