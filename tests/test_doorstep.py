"""A missing block outside the front door must not lock the bot out."""

from types import SimpleNamespace

import pytest

from baritone_client.automator import house_upkeep, pack_upkeep
from baritone_client.common import base, doorstep, farming, harness_ops, house_door_travel, inventory
from baritone_client.common import navigation, survival_farm

REAL_PLACE = harness_ops.place_block_exact
HOUSE = (9, 65, 9)
HOME = (10, 66, 10)
STEP = (12, 65, 8)
FRONT = (12, 66, 7)


class World:
    def __init__(self, position=STEP):
        self.position = position
        self.blocks = {STEP: "minecraft:air"}
        self.carried = {"minecraft:cobblestone": 61}
        self.placed, self.walks = [], []
        self.reachable = lambda _cell: True
        self.lands = True
        self.transport = SimpleNamespace(dispatch=self.dispatch)

    def block(self, cell):
        return self.blocks.get(cell, "minecraft:cobblestone" if cell[1] <= HOUSE[1] else "minecraft:air")

    def dispatch(self, route, payload=None):
        assert route == "get_state", route
        return {"block_position": dict(zip("xyz", self.position)), "health": 20, "is_dead": False,
                "is_pathing": False, "is_on_ground": True, "dimension": "minecraft:overworld",
                "game_mode": "survival"}


@pytest.fixture
def world(monkeypatch):
    here = World()

    def goto(_client, x, y, z, **_kwargs):
        here.walks.append((x, y, z))
        if here.reachable((x, y, z)):
            here.position = (x, y, z)
            return True
        return False

    def place(_client, x, y, z, item, allow_break=True, offhand=True):
        assert allow_break is False
        assert here.position != (x, y, z), "the bot stands in the hole"
        here.placed.append(((x, y, z), item))
        if here.lands:
            here.blocks[(x, y, z)] = item
        return here.lands

    monkeypatch.setattr(farming, "_block_data", lambda _c, *cell: {"id": here.block(cell)})
    monkeypatch.setattr(navigation, "goto", goto)
    monkeypatch.setattr(harness_ops, "place_block_exact", place)
    monkeypatch.setattr(inventory, "count_item", lambda _c, item: here.carried.get(item, 0))
    monkeypatch.setattr(survival_farm, "_hostile_close", lambda *_: False)
    return here


def test_the_bot_climbs_out_of_the_hole_and_fills_it(world):
    assert doorstep.mend_doorstep(world, HOUSE) is True
    assert world.walks == [FRONT]
    assert world.placed == [(STEP, "minecraft:cobblestone")]
    assert doorstep.mend_doorstep(world, HOUSE) is False  # nothing left to do
    assert len(world.placed) == 1


@pytest.mark.parametrize("found", ["minecraft:polished_andesite", "minecraft:water", "minecraft:void_air", ""])
def test_only_observed_air_is_filled(world, found):
    world.blocks[STEP] = found
    assert doorstep.mend_doorstep(world, HOUSE) is False
    assert not world.walks and not world.placed


@pytest.mark.parametrize("position", [(12, 66, 10), (12, 66, 9), (60, 66, 8)])
def test_nothing_happens_from_indoors_or_far_away(world, position):
    world.position = position
    assert doorstep.mend_doorstep(world, HOUSE) is False
    assert not world.walks and not world.placed


def test_a_hostile_nearby_or_no_stone_leaves_the_hole(world, monkeypatch):
    world.carried = {"minecraft:oak_planks": 64}
    assert doorstep.mend_doorstep(world, HOUSE) is False
    assert not world.walks
    world.carried = {"minecraft:dirt": 1}
    monkeypatch.setattr(survival_farm, "_hostile_close", lambda *_: True)
    assert doorstep.mend_doorstep(world, HOUSE) is False
    assert not world.placed


def test_a_second_stand_is_tried_and_a_failed_pass_waits(world, monkeypatch):
    clock = [1000.0]
    monkeypatch.setattr(doorstep.time, "monotonic", lambda: clock[0])
    world.reachable = lambda cell: cell != FRONT
    world.lands = False
    assert doorstep.mend_doorstep(world, HOUSE) is False
    assert world.walks == [FRONT, (11, 66, 8)]
    assert len(world.placed) == 2  # one try with each hand
    world.lands = True
    assert doorstep.mend_doorstep(world, HOUSE) is False
    assert len(world.placed) == 2
    clock[0] += doorstep.RETRY_SECONDS
    assert doorstep.mend_doorstep(world, HOUSE) is True


@pytest.mark.parametrize("extra, stand", [((), (12, 66, 6)), (((12, 65, 6), (10, 65, 8), (14, 65, 8)), (12, 65, 6))])
def test_a_wider_crater_is_filled_from_two_blocks_off(world, extra, stand):
    for cell in ((12, 65, 7), (11, 65, 8), (13, 65, 8), *extra):
        world.blocks[cell] = "minecraft:air"
    assert doorstep.mend_doorstep(world, HOUSE) is True
    # Two off: beside the hole the body would overlap the new block.
    assert world.walks == [stand]


@pytest.mark.parametrize("item", doorstep.MATERIALS)
def test_every_material_makes_a_step_the_door_code_accepts(world, item):
    world.carried = {item: 1}
    assert doorstep.mend_doorstep(world, HOUSE) is True
    assert house_door_travel._safe_door_stand(world, (12, 66, 8))


def test_paving_beside_the_hole_is_a_place_to_stand(world):
    world.blocks[(12, 65, 7)] = "minecraft:polished_andesite"
    assert doorstep.mend_doorstep(world, HOUSE) is True
    assert world.walks == [FRONT]


@pytest.mark.parametrize("trouble, reason", [
    ({}, "unverified_menu"), ({"food_level": 9}, "unsafe"), ({"health": 14}, "unsafe"), ({"bat": 1}, "unsafe"),
])
def test_a_refused_offhand_falls_back_to_the_main_hand(world, monkeypatch, trouble, reason):
    """The real offhand helper, switched on. It gets past its safety gate only when all is well."""
    monkeypatch.setattr(harness_ops, "place_block_exact", REAL_PLACE)
    monkeypatch.setenv("MCBARATONE_CONTEXT_OFFHAND", "1")
    main_hand, routes = [], []

    def place_block_at(_ctx, x, y, z, item, allow_break, allow_move):
        assert allow_break is False
        main_hand.append((x, y, z))
        world.blocks[(x, y, z)] = item
        return True

    monkeypatch.setattr(harness_ops, "_load", lambda: {"place_block_at": place_block_at})
    monkeypatch.setattr(harness_ops, "make_ctx", lambda client: client)
    settled = world.dispatch

    def dispatch(route, payload=None):
        routes.append(route)
        if route == "get_block":
            return {"id": world.block((payload["x"], payload["y"], payload["z"])), "loaded": True}
        x, y, z = world.position
        player = {**settled("get_state"), "food_level": trouble.get("food_level", 20),
                  "health": trouble.get("health", 20), "screen": "none", "is_using_item": False,
                  "path_calculating": False, "has_gui": False, "on_fire": False, "eyes_in_water": False,
                  "position": {"x": x + 0.5, "y": float(y), "z": z + 0.5},
                  "velocity": {"x": 0.0, "y": -0.0784, "z": 0.0}}
        if route == "get_state":
            return player
        if route == "get_combat_snapshot":
            bats = [{"type": "minecraft:bat", "is_aggressive": False}] * trouble.get("bat", 0)
            return {"player": player, "entities": bats, "count": len(bats), "skipped_count": 0, "radius": 12}
        raise RuntimeError(route)

    world.transport.dispatch = dispatch
    assert doorstep.mend_doorstep(world, HOUSE) is True
    assert main_hand == [STEP]
    assert "get_combat_snapshot" in routes  # the offhand helper really was asked
    assert ("get_screen" in routes) is (reason != "unsafe")
    assert "inventory_click" not in routes and "interact_block" not in routes


def _state():
    return SimpleNamespace(custom_data={
        "base_location": list(HOME), "structures": {"starter_house": {"origin": list(HOUSE)}}})


def test_the_door_code_mends_the_step_before_it_judges_its_stand(world, monkeypatch):
    monkeypatch.setattr(house_door_travel, "_door_state", lambda *_: False)
    stands = []
    real = house_door_travel._safe_door_stand
    monkeypatch.setattr(house_door_travel, "_safe_door_stand",
                        lambda client, cell: stands.append((cell, real(client, cell))) or stands[-1][1])
    monkeypatch.setattr("baritone_client.common.food_workstation._door_interaction_safe", lambda *_: False)
    assert not house_door_travel.prepare_house_door_for_entry(world, _state(), HOME)
    assert stands[-1] == ((12, 66, 8), True)
    assert world.placed == [(STEP, "minecraft:cobblestone")]


def test_leaving_the_house_never_mends(world, monkeypatch):
    monkeypatch.setattr(house_door_travel, "mend_doorstep", lambda *_: pytest.fail("mended from inside"))
    monkeypatch.setattr(house_door_travel, "_door_state", lambda *_: False)
    monkeypatch.setattr("baritone_client.common.food_workstation._door_interaction_safe", lambda *_: False)
    world.position = (12, 66, 10)
    house_door_travel.prepare_house_door_for_departure(world, _state(), HOME)


def test_the_way_home_mends_the_step_before_the_exterior_check(world, monkeypatch):
    monkeypatch.setattr(house_door_travel, "_open_from_side", lambda *_: False)
    assert not house_door_travel.return_to_saved_house(world, _state(), HOME)
    assert world.placed == [(STEP, "minecraft:cobblestone")]
    assert world.position == (12, 66, 8)  # it reached the door


def test_the_pack_tidy_mends_the_step_first(monkeypatch):
    calls = []
    monkeypatch.setattr(doorstep, "mend_doorstep", lambda _c, origin: calls.append(origin))
    monkeypatch.setattr("baritone_client.common.food_workstation._fresh_safe_position",
                        lambda *_a, **_k: tuple(map(float, HOME)))

    def dispatch(route, _payload):
        assert route == "get_inventory" and calls == [HOUSE]
        return {"inventory": None}

    client = SimpleNamespace(transport=SimpleNamespace(dispatch=dispatch))
    assert pack_upkeep.make_pack_space(client, _state(), now=100)[0] is False
    assert calls == [HOUSE]


def test_the_house_repair_pass_mends_the_step(monkeypatch):
    calls = []
    monkeypatch.setattr(doorstep, "mend_doorstep", lambda _c, origin: calls.append(origin))
    monkeypatch.setattr(navigation, "goto", lambda *_a, **_k: True)
    monkeypatch.setattr(base, "summarize_house_progress", lambda *_: {
        "floor": 49, "shell": 70, "roof": 49, "floor_total": 49, "shell_total": 70, "roof_total": 49,
        "door_present": True})
    house_upkeep.run_house_upkeep(SimpleNamespace(), _state())
    assert calls == [HOUSE]
