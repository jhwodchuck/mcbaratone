"""A flooded, scaffolding-filled starter house can be repaired back into use.

Live A1 (2026-12-05): a water source inside the house flooded the doorway, a
floor cell and two wall cells, and `break_block` cannot remove water, so floor,
wall and door repairs all ended "remained minecraft:water". The interior was
almost solid cobblestone and dirt. Every chest had a solid block on its lid,
the furnace sat in a sealed pocket, and no crafting table had a free stand, so
the bot could not bank, cook, smelt or bake.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from baritone_client.automator import house_upkeep
from baritone_client.common import base, house_clearing

ORIGIN = (10, 64, 20)
DOOR = (ORIGIN[0] + 3, ORIGIN[1] + 1, ORIGIN[2])
WATER = "minecraft:water"


class _Clock:
    """Fake monotonic time so a regression fails fast instead of waiting 12 s."""

    def __init__(self):
        self.now = 0.0

    def monotonic(self):
        return self.now

    def sleep(self, seconds):
        self.now += max(float(seconds), 0.01)


@pytest.fixture
def clock(monkeypatch):
    fake = _Clock()
    monkeypatch.setattr(base.time, "monotonic", fake.monotonic)
    monkeypatch.setattr(base.time, "sleep", fake.sleep)
    monkeypatch.setattr(
        "baritone_client.common.resources._ensure_mining_pickaxe", lambda _c: True
    )
    return fake


class _World:
    """Blocks as id or (id, state); `break_block` cannot remove water."""

    def __init__(self, blocks):
        self.blocks = dict(blocks)
        self.calls = []
        self.chats = []

    def block(self, key):
        value = self.blocks.get(key, "minecraft:air")
        return value if isinstance(value, tuple) else (value, None)

    def dispatch(self, command, payload=None):
        payload = payload or {}
        key = tuple(payload.get(axis) for axis in ("x", "y", "z"))
        self.calls.append((command, key))
        if command == "chat":
            self.chats.append(payload.get("message"))
        if command == "get_block":
            block_id, state = self.block(key)
            return {"id": block_id, **({"state": state} if state else {})}
        if command == "get_state":
            return {"world_time": 1000}
        if command == "break_block":
            if self.block(key)[0] != WATER:
                self.blocks.pop(key, None)
            return {"success": True}
        if command == "place_block":
            self.blocks[key] = payload["block"]
        return {}

    def broken(self):
        return [key for command, key in self.calls if command == "break_block"]


def _client(world):
    return SimpleNamespace(transport=world)


def _complete_shell():
    blocks = {
        (x, y, z): "minecraft:cobblestone" if role == "floor" else "minecraft:oak_planks"
        for x, y, z, role in base._good_house_plan(*ORIGIN)
    }
    blocks[DOOR] = "minecraft:oak_door"
    return blocks


def _placing(monkeypatch, world, placed):
    def place(_client, x, y, z, item_id):
        placed.append(((x, y, z), item_id))
        world.blocks[(x, y, z)] = item_id
        return True

    monkeypatch.setattr(base, "robust_place", place)


def test_a_flooded_structure_target_is_left_for_placement_not_broken(clock):
    world = _World({(11, 65, 20): WATER})

    assert base._clear_wrong_house_target(
        _client(world), 11, 65, 20, "minecraft:oak_planks"
    )
    assert world.broken() == []


def test_flooded_floor_and_wall_cells_are_repaired_by_placing_into_the_water(
    monkeypatch, clock,
):
    blocks = _complete_shell()
    floor = (DOOR[0], ORIGIN[1], ORIGIN[2])
    wall = (DOOR[0] + 1, DOOR[1], ORIGIN[2])
    blocks[floor] = (WATER, {"level": "8"})
    blocks[wall] = (WATER, {"level": "8"})
    world = _World(blocks)
    placed = []
    _placing(monkeypatch, world, placed)
    monkeypatch.setattr(base, "count_item", lambda _c, item: 9 if item in (
        "minecraft:cobblestone", "minecraft:oak_planks") else 0)
    monkeypatch.setattr(base, "wait_for_safe_daylight", lambda *_a, **_k: True)
    monkeypatch.setattr(
        "baritone_client.common.harness_ops.move_near", lambda *_a, **_k: True
    )

    assert base.build_good_house(_client(world), *ORIGIN)
    assert {cell for cell, _item in placed} == {floor, wall}
    assert floor not in world.broken() and wall not in world.broken()


def test_the_door_is_placed_into_a_flooded_doorway(monkeypatch, clock):
    world = _World({
        (DOOR[0], DOOR[1] - 1, DOOR[2]): "minecraft:cobblestone",
        DOOR: (WATER, {"level": "1"}),
    })
    monkeypatch.setattr(
        "baritone_client.common.harness_ops.move_near", lambda *_a, **_k: True
    )
    monkeypatch.setattr(base, "select_item", lambda *_a, **_k: True)
    original = world.dispatch

    def dispatch(command, payload=None):
        result = original(command, payload)
        if command == "place_block":
            world.blocks[DOOR] = (payload["block"], {"facing": "south"})
        return result

    world.dispatch = dispatch

    assert base._place_north_wall_door(_client(world), *DOOR, "minecraft:oak_door")
    assert world.block(DOOR)[0] == "minecraft:oak_door"
    assert DOOR not in world.broken()


def test_interior_clutter_is_cleared_from_the_doorway_inward_and_furnishings_kept(clock):
    clutter = [(15, 67, 25), (12, 65, 22), (13, 66, 21), (13, 65, 21)]
    furnishings = {
        (11, 65, 25): "minecraft:chest",
        (14, 65, 22): "minecraft:furnace",
        (12, 66, 21): "minecraft:crafting_table",
        (15, 66, 21): "minecraft:wall_torch",
    }
    world = _World({**{cell: "minecraft:cobblestone" for cell in clutter}, **furnishings})

    assert house_clearing.clear_house_interior(_client(world), *ORIGIN)
    assert world.broken() == [(13, 65, 21), (13, 66, 21), (12, 65, 22), (15, 67, 25)]
    assert all(world.blocks[cell] == block for cell, block in furnishings.items())


def test_one_pass_clears_a_bounded_batch_nearest_the_doorway(clock):
    interior = house_clearing.interior_cells(*ORIGIN)
    world = _World({cell: "minecraft:dirt" for cell in interior[:20]})

    assert not house_clearing.clear_house_interior(_client(world), *ORIGIN, budget=16)
    assert world.broken() == interior[:16]
    assert sorted(world.blocks) == sorted(interior[16:20])


def test_a_water_source_is_displaced_then_dug_out_and_flowing_water_left_to_drain(
    monkeypatch, clock,
):
    source, flowing = (14, 66, 21), (14, 65, 21)
    world = _World({source: (WATER, {"level": "0"}), flowing: (WATER, {"level": "8"})})
    placed = []
    _placing(monkeypatch, world, placed)
    monkeypatch.setattr(
        base, "count_item", lambda _c, item: 5 if item == "minecraft:cobblestone" else 0
    )

    assert not house_clearing.clear_house_interior(_client(world), *ORIGIN)
    assert placed == [(source, "minecraft:cobblestone")]
    assert world.broken() == [source]
    assert source not in world.blocks
    assert world.block(flowing)[0] == WATER


def test_without_a_throwaway_block_the_source_waits_for_a_later_pass(
    monkeypatch, clock,
):
    source = (14, 66, 21)
    world = _World({source: (WATER, {"level": "0"})})
    monkeypatch.setattr(base, "count_item", lambda *_a: 0)
    monkeypatch.setattr(base, "robust_place", lambda *_a: pytest.fail("nothing to place"))

    assert not house_clearing.clear_house_interior(_client(world), *ORIGIN)
    assert world.broken() == []


def test_a_clearing_pass_hands_breaking_back_on_when_it_is_done(clock):
    world = _World({(13, 65, 21): "minecraft:cobblestone"})

    assert house_clearing.clear_house_interior(_client(world), *ORIGIN)
    assert world.broken() == [(13, 65, 21)]
    # Each break opens and closes its own window inside a guard that holds
    # breaking off; the pass must not leave every later task unable to mine.
    assert world.chats[0] == "#set allowBreak false"
    assert world.chats[-1] == "#set allowBreak true"


def test_build_good_house_still_leaves_the_interior_alone(monkeypatch, clock):
    """BASE_CONSTRUCTION and ENCHANTING keep their old shell-only build."""
    interior = house_clearing.interior_cells(*ORIGIN)
    blocks = _complete_shell()
    blocks.update({cell: "minecraft:cobblestone" for cell in interior[:3]})
    world = _World(blocks)
    monkeypatch.setattr(base, "count_item", lambda *_a: 9)
    monkeypatch.setattr(base, "wait_for_safe_daylight", lambda *_a, **_k: True)

    assert base.build_good_house(_client(world), *ORIGIN)
    assert world.broken() == []


def test_the_survey_counts_interior_clutter_and_water_but_not_furnishings():
    world = _World({
        **_complete_shell(),
        (11, 65, 21): "minecraft:cobblestone",
        (12, 66, 22): (WATER, {"level": "3"}),
        (13, 65, 23): "minecraft:chest",
        (14, 67, 24): "minecraft:crafting_table",
    })

    progress = base.summarize_house_progress(_client(world), *ORIGIN)

    assert progress["interior_clutter"] == 2
    assert (progress["floor"], progress["shell"], progress["roof"]) == (49, 70, 49)


def _upkeep(monkeypatch, surveys, build, cleared=None, **shell_overrides):
    state = SimpleNamespace(custom_data={"structures": {"starter_house": {"origin": list(ORIGIN)}}})
    shell = {"floor": 49, "shell": 70, "roof": 49, "floor_total": 49,
             "shell_total": 70, "roof_total": 49, "door_present": True, **shell_overrides}
    progress = iter([{**shell, "interior_clutter": count} for count in surveys])
    monkeypatch.setattr(base, "summarize_house_progress", lambda *_a: next(progress))
    monkeypatch.setattr(base, "build_good_house", lambda *args, **_k: build(*args))
    monkeypatch.setattr(
        house_clearing, "clear_house_interior",
        lambda *_a: (cleared if cleared is not None else []).append(_a[1:]) or False,
    )
    monkeypatch.setattr("baritone_client.common.navigation.goto", lambda *_a, **_k: True)
    client = SimpleNamespace(transport=SimpleNamespace(dispatch=lambda *_a, **_k: {}))
    return house_upkeep.run_house_upkeep(client, state), state


def test_upkeep_repairs_a_complete_shell_full_of_scaffolding(monkeypatch):
    calls, cleared = [], []
    (success, detail, before, after), state = _upkeep(
        monkeypatch, [40, 40, 24], lambda *_a: calls.append(1) or True, cleared
    )

    assert calls == [1]
    assert cleared == [ORIGIN]
    assert success and before == after == 169
    assert "interior clutter=24" in detail
    assert not house_upkeep._house_repaired(state)


def test_upkeep_clears_the_interior_before_repairing_the_shell(monkeypatch):
    # Baritone can dig through a wall to reach an interior cell; the shell
    # repair has to come after the clearing so it closes that hole.
    order = []
    _upkeep(monkeypatch, [40, 40, 24], lambda *_a: order.append("shell") or True, order)

    assert order == [ORIGIN, "shell"]


def test_upkeep_marks_the_house_repaired_only_once_the_interior_is_clear(monkeypatch):
    (success, detail, _before, _after), state = _upkeep(
        monkeypatch, [3, 3, 0], lambda *_a: True
    )

    assert success
    assert "interior clutter=0" in detail
    assert house_upkeep._house_repaired(state)


def test_upkeep_skips_the_interior_pass_when_the_near_survey_is_clear(monkeypatch):
    builds, cleared = [], []
    (success, _detail, _before, _after), state = _upkeep(
        monkeypatch, [0, 0, 0], lambda *_a: builds.append(1) or False, cleared, roof=40
    )

    assert builds == [1]
    assert cleared == []
    assert not success
    assert not house_upkeep._house_repaired(state)
