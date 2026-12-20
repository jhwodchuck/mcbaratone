"""Bounded salvage for a built home bed with no carried wheat seeds."""

from types import SimpleNamespace

import pytest

from baritone_client.common import farming, farm_seed_bootstrap as seed, home_surface

HOME = (0, 68, 0)
MIDDLE = (0, 62, -20)
SOURCE = (2, 65, 18)


@pytest.fixture
def garden(monkeypatch):
    world = SimpleNamespace(
        age="7", slots=2, held=0, drop=2, walked=[], attacked=[], hostile=False,
        ground="minecraft:farmland", day=2000, crop=seed.WHEAT, here=HOME,
    )
    state = SimpleNamespace(custom_data={
        "base_location": HOME,
        "farm_plot": {"origin": [-5, 62, -25], "finished": True},
        "food_worker": {"farm_plots": [{"origin": [0, 64, 19]}]},
    })

    def dispatch(cmd, args):
        if cmd == "get_state":
            return dict(world_time=world.day, health=20, food_level=20, is_pathing=False)
        if cmd == "find_blocks":
            return {"found": [dict(zip("xyz", SOURCE), block=world.crop)]}
        pos = tuple(args[k] for k in "xyz")
        if cmd == "get_block":
            if pos == SOURCE:
                return {"id": world.crop, "state": {"age": world.age}}
            assert pos == (2, 64, 18)
            return {"id": world.ground}
        assert cmd == "attack_block"
        world.attacked.append(pos)
        world.held = world.drop

    def walk(client, *pos, **kwargs):
        assert client._protected_surface_work is not None
        world.here = pos
        world.walked.append(pos)
        return True

    monkeypatch.setattr(seed, "stock_home_seeds", lambda *_: True)
    monkeypatch.setattr(seed, "count_item", lambda *_: world.held)
    monkeypatch.setattr(seed, "free_inventory_slots", lambda _: world.slots)
    monkeypatch.setattr(seed, "_settled_safe_position", lambda _: world.here)
    monkeypatch.setattr(seed, "_hostile_close", lambda *_: world.hostile)
    monkeypatch.setattr(seed, "farm_goto", walk)
    monkeypatch.setattr(seed.time, "sleep", lambda *_: None)
    monkeypatch.setattr(home_surface, "_read_break_setting", lambda *a, **k: "false")
    monkeypatch.setattr(home_surface, "_read_route_setting", lambda *_: "false")
    monkeypatch.setattr(home_surface, "_write_route_setting", lambda *_: None)
    monkeypatch.setattr(home_surface, "excavate_out_from_below_home", lambda *_: False)
    monkeypatch.setattr(farming, "_gather_seeds", lambda *_: pytest.fail("roaming mine"))
    client = SimpleNamespace(transport=SimpleNamespace(dispatch=dispatch), _protected_home_anchor=HOME)
    return client, state, world


def test_saved_dry_plot_can_seed_the_visible_center_of_the_new_bed(garden, monkeypatch):
    client, state, world = garden
    tiles = []
    monkeypatch.setattr(farming, "_block_id", lambda c, x, y, z: "minecraft:dirt" if y == 62 else "minecraft:air")
    monkeypatch.setattr(farming, "ensure_farm_water", lambda *a, **k: True)
    monkeypatch.setattr(farming, "plant_farm_tiles", lambda c, t: tiles.extend(t) or world.held)
    assert farming.establish_wheat_farm(client, *MIDDLE, size=9, state=state) == MIDDLE
    assert world.walked == [SOURCE, (0, 63, -20)]
    assert world.attacked == [SOURCE] and len(set(tiles)) == 80
    assert all(abs(x) <= 2 and abs(z + 20) <= 2 for x, y, z in tiles[:24])


@pytest.mark.parametrize("change", [
    {"age": "6"}, {"ground": "minecraft:dirt"}, {"slots": 1}, {"hostile": True}, {"day": 16000},
    {"here": (60, 64, 60)}, {"crop": "minecraft:carrots"},
])
def test_reject_unsafe_or_unripe_source(garden, change):
    client, state, world = garden
    vars(world).update(change)
    assert not seed.starter_seeds(client, state, MIDDLE)
    assert not world.attacked and not world.walked


def test_unowned_wheat_is_not_a_seed_source(garden):
    client, state, world = garden
    state.custom_data.pop("food_worker")
    assert not seed.starter_seeds(client, state, MIDDLE)
    assert not world.attacked and not world.walked


def test_recheck_crop_after_arriving(garden, monkeypatch):
    client, state, world = garden
    world.here = SOURCE
    monkeypatch.setattr(seed, "farm_goto", lambda *a, **k: setattr(world, "age", "0") or True)
    assert not seed.starter_seeds(client, state, MIDDLE)
    assert not world.attacked


def test_no_credit_without_verified_pickup(garden):
    client, state, world = garden
    world.drop = 0
    assert not farming._seed_bed(client, state, MIDDLE, [])
    assert world.attacked == [SOURCE]
    assert client._below_home_egress_after == 0.0


def test_recovery_restores_guard_and_rechecks_inventory_after_storage(garden, monkeypatch):
    client, state, world = garden
    monkeypatch.setattr(seed, "stock_home_seeds", lambda *_: setattr(world, "held", 3) or True)
    assert seed.starter_seeds(client, state, MIDDLE)
    assert not world.walked and not world.attacked


def test_bounded_grass_pickup_without_roaming_mine(garden):
    client, state, world = garden
    world.crop, world.ground = seed.GRASS, "minecraft:grass_block"
    assert seed.starter_seeds(client, state, MIDDLE)
    assert world.attacked == [SOURCE] and len(world.walked) == 2


def test_single_carried_seed_is_enough(garden):
    client, state, world = garden
    world.held = 1
    assert farming._seed_bed(client, state, MIDDLE, [])
    assert not world.attacked and not world.walked


def test_uncertain_storage_transfer_stops_recovery(garden, monkeypatch):
    client, state, world = garden
    monkeypatch.setattr(seed, "stock_home_seeds", lambda *_: False)
    assert not seed.starter_seeds(client, state, MIDDLE)
    assert not world.attacked and not world.walked
