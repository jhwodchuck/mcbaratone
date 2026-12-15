"""Offline verification of guarded chest access from a crowded room."""

from types import SimpleNamespace

import pytest

from baritone_client.common import container_reads as reads, harness_ops, navigation

CHEST = (0, 64, 0)
STEP = (1, 65, 0)


class Room:
    def __init__(self):
        self.transport = SimpleNamespace(dispatch=self.dispatch)
        self.position = (3, 64, 0)
        self.blocks = {CHEST: "chest", (1, 64, 0): "furnace"}
        self.health = 20
        self.pathing = False
        self.moves = []
        self.interactions = []
        self.settings = {"allowBreak": "true", "allowParkour": "true", "maxFallHeightNoWater": "3"}

    def dispatch(self, route, payload, **kwargs):
        if route == "get_state":
            return {"block_position": dict(zip("xyz", self.position)), "is_pathing": self.pathing,
                    "health": self.health, "food": 20}
        if route == "get_block":
            block = self.blocks.get(tuple(payload[k] for k in "xyz"), "air")
            return {"id": f"minecraft:{block}"}
        if route == "settings":
            key = payload.get("get", payload.get("set"))
            if "set" in payload:
                self.settings[key] = payload["value"]
            return {"key": key, "value": self.settings[key]}
        if route == "goto":
            assert self.settings["allowBreak"] == "false"
            self.position = tuple(payload[k] for k in "xyz")
            self.moves.append(self.position)
            return {}
        if route == "get_screen":
            return {"slots": [{"slot": i, "id": "minecraft:air", "count": 0} for i in range(63)]}
        if route in ("interact_block", "look_at", "break_block"):
            self.interactions.append(route)
            return {}
        assert route in ("cancel", "close_screen")
        return {}


@pytest.mark.parametrize("support", ["furnace", "crafting_table", "oak_planks"])
def test_supervised_elevated_arrival_without_digging(monkeypatch, support):
    from baritone_client.common import combat

    room = Room()
    room.blocks[(1, 64, 0)] = support
    monkeypatch.setattr(combat, "survival_tick", lambda *_: False)
    monkeypatch.setattr(navigation, "run_navigation_defense", lambda *_: False)
    assert reads.approach_container(room, CHEST)
    assert room.moves == [STEP]
    assert room.settings["allowBreak"] == "true"
    assert room._protected_surface_work is None
    assert not room.interactions


@pytest.mark.parametrize("bad", ["water", "lava", "powder_snow", "chest", "void_air", "oak_slab", "magma_block"])
def test_unsafe_support_never_becomes_a_stand(bad):
    room = Room()
    room.blocks[(1, 64, 0)] = bad
    room.blocks[(0, 63, 1)] = bad
    assert not list(reads._stand_candidates(room, CHEST))


@pytest.mark.parametrize("cell", [(1, 65, 0), (1, 66, 0), (0, 65, 0)])
def test_raised_stand_requires_visible_lid_and_two_clear_cells(cell):
    room = Room()
    room.blocks[cell] = "void_air"
    assert not list(reads._stand_candidates(room, CHEST))


def test_clear_flat_stand_precedes_the_workstation(monkeypatch):
    room = Room()
    room.blocks[(-1, 63, 0)] = "stone"
    room.blocks[(0, 63, 1)] = "stone"
    room.blocks[(0, 65, 1)] = "stone"

    def walk(client, x, y, z, **kwargs):
        client.position = x, y, z
        return True

    monkeypatch.setattr(navigation, "goto", walk)
    assert reads.approach_container(room, CHEST)
    assert room.position == (-1, 64, 0)


@pytest.mark.parametrize("failure", ["survival", "moving", "displaced", "defense", "missing"])
def test_uncertain_or_unsafe_stop_never_opens(monkeypatch, failure):
    room = Room()
    if failure == "missing":
        room.position = ()

    def walk(client, *target, **kwargs):
        client.position = target if failure != "displaced" else (3, 64, 0)
        client.pathing = failure == "moving"
        if failure == "survival":
            client.health = 3
            assert not kwargs["route_guard"](client.dispatch("get_state", {}))
        return failure != "defense"

    monkeypatch.setattr(navigation, "goto", walk)
    monkeypatch.setattr(harness_ops, "available", lambda: True)
    monkeypatch.setattr(harness_ops, "open_container", lambda *_a, **_k: pytest.fail("unsafe open"))
    assert reads.open_verified_container(room, CHEST, attempts=1, allow_recovery_access=False) is None
    assert not room.interactions


@pytest.mark.parametrize("reject", ["refusal", "exception"])
def test_harness_refusal_cannot_fall_through_to_native(monkeypatch, reject):
    room = Room()
    room.position = STEP

    def refuse(*args, **kwargs):
        if reject == "exception":
            raise RuntimeError("unavailable")
        return False

    monkeypatch.setattr(harness_ops, "available", lambda: True)
    monkeypatch.setattr(harness_ops, "open_container", refuse)
    assert reads.open_verified_container(room, CHEST, attempts=1, allow_recovery_access=False) is None
    assert not room.interactions


def test_adjacent_recovery_access_never_starts_travel():
    room = Room()
    room.health = 3
    assert not reads.approach_container(room, CHEST)
    assert reads.approach_container(room, CHEST, allow_recovery_access=True)
    room.position = (8, 64, 0)
    assert not reads.approach_container(room, CHEST, allow_recovery_access=True)
    assert not room.moves


@pytest.mark.parametrize("missing", ["health", "food", "is_pathing"])
def test_partial_telemetry_cannot_authorize_even_nearby_recovery(missing):
    room = Room()
    room.blocks.clear()
    state = room.dispatch("get_state", {})
    state.pop(missing)
    room.transport.dispatch = lambda route, payload: state if route == "get_state" else {"id": "minecraft:void_air"}
    assert not reads.approach_container(room, CHEST, allow_recovery_access=True)


@pytest.mark.parametrize("health", [3, 20])
def test_no_implicit_walk_to_another_floor(health):
    room = Room()
    room.health = health
    room.position = (0, 61, 0)
    room.blocks.clear()
    assert not reads.approach_container(room, CHEST, allow_recovery_access=True)
    assert not room.moves


def test_stale_timeout_cannot_start_a_second_walk(monkeypatch):
    room = Room()
    room.blocks[(-1, 63, 0)] = "stone"
    room._last_navigation_outcome = "timeout"
    monkeypatch.setattr(navigation, "goto", lambda client, *p, **kw: room.moves.append(p) or False)
    assert not reads.approach_container(room, CHEST)
    assert room.moves == [(-1, 64, 0)]


@pytest.mark.parametrize("position", [(0, 61, 0), (6, 64, 0), STEP])
def test_guarded_harness_never_repositions_after_movement_or_miss(monkeypatch, position):
    from tests.functional.shared import inventory_ops

    room = Room()
    ctx = SimpleNamespace(client=room, get_position=lambda: position, log_event=lambda *_: None)
    monkeypatch.setattr(inventory_ops, "block_id_at", lambda *_: "minecraft:chest")
    monkeypatch.setattr(inventory_ops, "close_screen", lambda *a, **kw: None)
    monkeypatch.setattr(inventory_ops, "move_near", lambda *a, **kw: pytest.fail("unplanned move"))
    monkeypatch.setattr(inventory_ops, "_find_clear_approach", lambda *a, **kw: pytest.fail("retry"))
    def miss(*args, **kwargs):
        assert kwargs["retries"] == 1
        return False

    monkeypatch.setattr(inventory_ops, "robust_interact_block", miss)
    assert not inventory_ops.do_open_container(ctx, CHEST, allow_reposition=False)
    assert not room.moves


def test_changed_position_cannot_trigger_a_second_approach(monkeypatch):
    room = Room()
    room.position = (9, 64, 0)
    monkeypatch.setattr(harness_ops, "move_near", lambda *a, **kw: pytest.fail("unplanned move"))
    assert not harness_ops.open_container(room, CHEST, allow_reposition=False)


def test_open_only_allows_a_stationary_attempt(monkeypatch):
    room = Room()
    room.position = STEP
    calls = []
    monkeypatch.setattr(harness_ops, "available", lambda: True)
    monkeypatch.setattr(harness_ops, "open_container", lambda *a, **kw: calls.append(kw) or False)
    assert reads.open_verified_container(room, CHEST, attempts=4, allow_recovery_access=True) is None
    assert len(calls) == 1
    assert calls[0]["allow_reposition"] is False
    assert calls[0]["attempts"] == 1


@pytest.mark.parametrize("sync", [None, 0, -1, True, "3", 3])
def test_open_requires_verified_positive_screen_identity(monkeypatch, sync):
    room = Room()
    room.position = STEP
    closed = []
    real = room.transport.dispatch

    def dispatch(route, payload):
        response = real(route, payload)
        if route == "get_screen" and sync is not None:
            response["sync_id"] = sync
        if route == "close_screen":
            closed.append(True)
        return response

    room.transport.dispatch = dispatch
    monkeypatch.setattr(harness_ops, "available", lambda: True)
    monkeypatch.setattr(harness_ops, "open_container", lambda *_a, **_k: True)
    screen = reads.open_verified_container(room, CHEST, attempts=1, allow_recovery_access=False)
    assert (screen is not None) == (sync == 3)
    assert len(closed) == (0 if sync == 3 else 1)


@pytest.mark.parametrize("target", ["air", "void_air", "crafting_table"])
def test_unknown_or_replaced_target_never_opens(monkeypatch, target):
    room = Room()
    room.position = STEP
    room.blocks[CHEST] = target
    monkeypatch.setattr(harness_ops, "open_container", lambda *_a, **_k: pytest.fail("wrong target"))
    assert reads.open_verified_container(room, CHEST, attempts=1, allow_recovery_access=False) is None
    assert not room.interactions


def test_native_opener_never_replays_an_uncertain_interaction(monkeypatch):
    room = Room()
    room.position = STEP
    real = room.transport.dispatch

    def dispatch(route, payload):
        response = real(route, payload)
        if route == "interact_block":
            raise RuntimeError("lost reply")
        return response

    room.transport.dispatch = dispatch
    monkeypatch.setattr(harness_ops, "available", lambda: False)
    monkeypatch.setattr(reads.time, "sleep", lambda _: None)
    assert reads.open_verified_container(room, CHEST, attempts=4, allow_recovery_access=False) is None
    assert room.interactions == ["look_at", "interact_block"]


@pytest.mark.parametrize("health, moving", [(3, False), (20, True), (20, None)])
def test_recovery_cannot_start_an_unloaded_chest_trip(monkeypatch, health, moving):
    from baritone_client.common import inventory

    room = Room()
    room.health = health
    room.pathing = moving
    room.blocks[CHEST] = "void_air"
    monkeypatch.setattr(inventory, "count_item", lambda *_: 0)
    monkeypatch.setattr(navigation, "goto", lambda *_a, **_k: pytest.fail("unloaded trip"))
    assert inventory.withdraw_required_from_chest(
        room, CHEST, {"minecraft:bread": 2}, allow_recovery_access=True) == -1
    assert not room.interactions


@pytest.mark.parametrize("x, expected", [(3, 10), (160, 59), (600, 60)])
def test_stand_walk_budget_scales_but_is_bounded(monkeypatch, x, expected):
    room = Room()
    room.position = (x, 64, 0)
    budgets = []

    def walk(client, *position, **kwargs):
        budgets.append(kwargs["timeout"])
        client.position = position
        return True

    monkeypatch.setattr(navigation, "goto", walk)
    assert reads.approach_container(room, CHEST)
    assert budgets == [expected]


def test_furnace_repositions_only_on_next_visit_and_rechecks_saved_stand(monkeypatch):
    from baritone_client.common import furnace_tending

    room = Room()
    room.blocks[CHEST] = "furnace"
    first, second = (0, 64, 1), (-1, 64, 0)
    room.position = first
    room.blocks[0, 63, 1] = room.blocks[-1, 63, 0] = "stone"
    attempts = []

    def walk(client, *pos, **kwargs):
        client.moves.append(pos)
        client.position = pos
        return True

    def open_once(client, pos, **kwargs):
        assert kwargs == {"attempts": 1, "allow_reposition": False}
        attempts.append(client.position)
        return len(attempts) > 1

    monkeypatch.setattr(navigation, "goto", walk)
    monkeypatch.setattr(harness_ops, "open_container", open_once)
    monkeypatch.setattr(furnace_tending, "_read", lambda c: (3, {i: {} for i in range(3)}))
    assert not furnace_tending.tend_furnace(room, CHEST).opened
    assert attempts == [first] and not room.moves
    assert furnace_tending.tend_furnace(room, CHEST).opened
    assert attempts == [first, second]
    room.position = first
    assert furnace_tending.tend_furnace(room, CHEST).opened
    assert attempts[-1] == second
    room.blocks[second] = "lava"
    room.position = first
    assert furnace_tending.tend_furnace(room, CHEST).opened
    assert attempts[-1] == first
    room.blocks[CHEST] = "chest"
    assert not furnace_tending.tend_furnace(room, CHEST).opened
    assert len(attempts) == 4
