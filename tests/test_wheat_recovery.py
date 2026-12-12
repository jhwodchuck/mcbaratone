"""Exercise the expedition harvest and establishment paths against synthetic blocks."""

from types import SimpleNamespace

import pytest

from baritone_client.common import farming, food_supply as food, wheat_recovery as recovery
from baritone_client.common.tasks import PlayerDeathDetected


WATER = {"id": "minecraft:water", "state": {"level": "0"}}
HOME = (0, 64, 0)
SITE = (16, 64, 0)


def _plant(world, origin, block, age=7, *, irrigated=True):
    x, y, z = origin
    if irrigated:
        world[origin] = WATER
    world[x + 1, y, z] = {"id": "minecraft:farmland"}
    world[x + 1, y + 1, z] = {"id": block, "state": {"age": str(age)}}


def _cycle(monkeypatch, known):
    worker = {"farm_plots": [{"origin": list(plot)} for plot in known],
              "failed_plot_sites": [[0, 64, 32]], "expansion_cursor": 100}
    state = SimpleNamespace(custom_data={"base_location": HOME, "food_worker": worker})
    world = {(x, 64, z): {"id": "minecraft:grass_block"}
             for x in range(14, 19) for z in range(-2, 3)}
    counts = {food.SEEDS: 12, "minecraft:water_bucket": 1}
    calls = []

    def dispatch(route, payload):
        if route == "get_block":
            position = tuple(payload[k] for k in "xyz")
            calls.append(position)
            return world.get(position, {"id": "minecraft:air"})
        if route == "find_blocks":
            assert payload["center"] == dict(zip("xyz", HOME))
            return {"found": [dict(x=x, y=y, z=z, block=data["id"])
                              for (x, y, z), data in world.items()
                              if data.get("id") in payload["blocks"]]}
        if route == "get_state":
            return {"block_position": dict(zip("xyz", HOME)), "health": 20,
                    "dimension": "minecraft:overworld", "is_dead": False}
        pytest.fail(f"unexpected route {route}")

    client = SimpleNamespace(transport=SimpleNamespace(dispatch=dispatch))
    monkeypatch.setattr(food, "get_inventory", lambda _: dict(counts))
    monkeypatch.setattr(food, "eat_until_hunger", lambda *a, **kw: True)
    monkeypatch.setattr(food, "_waiting_for_crops", lambda *a: False)
    monkeypatch.setattr(food, "prepare_house_door_for_departure", lambda *a: True)
    monkeypatch.setattr(food, "_prepare_bread", lambda *a: (0, 0))
    monkeypatch.setattr(food, "shed_surplus_seeds", lambda *a: None)
    monkeypatch.setattr(recovery, "approach_candidate", lambda *a: True)
    monkeypatch.setattr(food, "establish_wheat_farm", lambda *a, **kw: pytest.fail("unexpected build"))
    monkeypatch.setattr(food, "harvest_wheat_farm", lambda *a, **kw: pytest.fail("unexpected harvest"))

    def run():
        return food.run_food_cycle(client, state, reserve_mode=True, personal_food_reserve=32)

    return run, world, counts, worker, calls, client


def test_stale_plots_preserved_and_quarantined_while_local_wheat_recovers(monkeypatch):
    stale, dry, carrots = (-9, 64, 3), (-15, 64, 2), (-7, 64, -6)
    run, world, counts, worker, calls, _ = _cycle(monkeypatch, [stale, dry, carrots])
    _plant(world, dry, food.WHEAT, irrigated=False)
    _plant(world, carrots, "minecraft:carrots", age=3)

    def establish(_client, *plot, **kwargs):
        assert plot == SITE
        _plant(world, plot, food.WHEAT, age=0)
        return None  # An uncertain command can still have a witnessed effect.

    monkeypatch.setattr(food, "establish_wheat_farm", establish)
    assert run().plots == 1
    assert [tuple(p["origin"]) for p in worker["farm_plots"]] == [stale, dry, carrots, SITE]
    calls.clear()
    assert not run().success
    assert not {stale, dry, carrots}.intersection(calls)
    assert SITE in calls

    def harvest(_client, *plot, ripe_crop, **kwargs):
        assert plot == SITE and ripe_crop == food.WHEAT
        counts[food.WHEAT] = 2

    _plant(world, SITE, food.WHEAT)
    monkeypatch.setattr(food, "harvest_wheat_farm", harvest)
    assert run().wheat_harvested == 2


@pytest.mark.parametrize("irrigated,block", [(True, "minecraft:carrots"), (False, food.WHEAT)])
def test_accepted_setup_requires_supported_irrigated_wheat(monkeypatch, irrigated, block):
    run, world, _, worker, *_ = _cycle(monkeypatch, [])

    def establish(_client, *plot, **kwargs):
        _plant(world, plot, block, irrigated=irrigated)
        return plot

    monkeypatch.setattr(food, "establish_wheat_farm", establish)
    assert not run().success
    assert not worker["farm_plots"]


def test_existing_empty_irrigated_soil_replanted_once_without_bucket(monkeypatch):
    run, world, counts, worker, *_ = _cycle(monkeypatch, [SITE])
    world[SITE] = WATER
    counts.clear()
    counts[food.SEEDS] = 12
    monkeypatch.setattr(food, "establish_wheat_farm", lambda *_a, **_k: _plant(world, SITE, food.WHEAT, 1))
    assert run().plots == 1
    assert len(worker["farm_plots"]) == 1


def test_ripe_wheat_preferred_to_carrots(monkeypatch):
    vegetable = (-10, 64, 0)
    run, world, counts, *_ = _cycle(monkeypatch, [vegetable, SITE])
    _plant(world, SITE, food.WHEAT)
    _plant(world, vegetable, "minecraft:carrots")

    def harvest(_client, *plot, ripe_crop, **kwargs):
        assert plot == SITE and ripe_crop == food.WHEAT
        counts[food.WHEAT] = 1

    monkeypatch.setattr(food, "harvest_wheat_farm", harvest)
    assert run().wheat_harvested == 1


def test_retry_expiry_does_not_restart_plot_inspection_rotation(monkeypatch):
    plots = [(-10, 64, z) for z in range(-15, 16, 6)]
    run, world, _, worker, *_ = _cycle(monkeypatch, plots)
    clock = [1000]
    monkeypatch.setattr(recovery, "time", SimpleNamespace(time=lambda: clock[0]))
    assert not run().success
    assert len(worker["wheat_scan"]) == 3
    clock[0] += 1000
    monkeypatch.setattr(food, "establish_wheat_farm", lambda *_a, **_k: _plant(world, SITE, food.WHEAT, 1))
    assert run().plots == 1
    assert worker["wheat_scan"]["16,64,0"] == "wheat"


def test_only_one_ripe_carrot_trip_and_no_build_after_restock(monkeypatch):
    plots = [(-10, 64, 0), (0, 64, -9)]
    run, world, counts, *_ = _cycle(monkeypatch, plots)
    for plot in plots:
        _plant(world, plot, "minecraft:carrots")
    visits = []

    def harvest(_client, *plot, ripe_crop, **kwargs):
        assert ripe_crop == "minecraft:carrots"
        visits.append(plot)
        counts["minecraft:carrot"] = 54

    monkeypatch.setattr(food, "harvest_wheat_farm", harvest)
    assert run().other_edible_crops_harvested == 54
    assert visits == plots[:1]
    assert not run().success
    assert visits == plots[:1]


def test_changed_crop_before_dispatch_disallows_native_harvest(monkeypatch):
    _, world, _, _, _, client = _cycle(monkeypatch, [SITE])
    _plant(world, SITE, "minecraft:carrots", age=2)
    monkeypatch.setattr(farming, "goto", lambda *a, **kw: True)
    assert not farming.harvest_wheat_farm(client, *SITE, ripe_crop="minecraft:carrots")


def test_carrot_picking_stops_on_carrot_gain_without_waiting_for_wheat(monkeypatch):
    from baritone_client.common import farm_crop_identity as identity

    _, world, _, _, _, client = _cycle(monkeypatch, [SITE])
    _plant(world, SITE, "minecraft:carrots")
    read = client.transport.dispatch
    commands = []

    def dispatch(route, payload):
        if route in {"farm", "cancel"}:
            commands.append(route)
            return {"cancelled": True}
        return read(route, payload)

    samples = iter([0, 1])

    def count(_client, item):
        assert item == "minecraft:carrot"
        return next(samples)

    client.transport.dispatch = dispatch
    monkeypatch.setattr(farming, "goto", lambda *a, **kw: True)
    monkeypatch.setattr(farming, "count_item", count)
    monkeypatch.setattr(farming, "replant_empty_wheat_tiles", lambda *a: 0)
    monkeypatch.setattr(identity, "_stopped_after_cancel", lambda *a: True)
    monkeypatch.setattr(identity.time, "sleep", lambda *_a: None)
    assert farming.harvest_wheat_farm(client, *SITE, ripe_crop="minecraft:carrots")
    assert commands == ["farm", "cancel"]


@pytest.mark.parametrize("reason", ["unknown", "no water", "blocked", "death"])
def test_incomplete_or_unsafe_site_refuses_planting(monkeypatch, reason):
    run, world, counts, *_ = _cycle(monkeypatch, [])
    if reason == "death":
        def raise_death(*_args):
            raise PlayerDeathDetected()
        monkeypatch.setattr(recovery, "approach_candidate", raise_death)
        with pytest.raises(PlayerDeathDetected):
            run()
        return
    if reason == "no water":
        counts.pop("minecraft:water_bucket")
    if reason == "unknown":
        world[16, 65, 0] = {"error": "unavailable"}
    if reason == "blocked":
        monkeypatch.setattr(recovery, "approach_candidate", lambda *a: False)
    assert not run().success
