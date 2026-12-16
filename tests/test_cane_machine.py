"""Offline, deterministic cane cell and collector verification."""
from types import SimpleNamespace as NS

import pytest

from baritone_client.automator import cane_machine as cane
from baritone_client.automator import machine_materials

ORIGIN = (14, 65, 0)


def block(item, **state):
    return dict(id="minecraft:" + item, state=state, loaded=True)


@pytest.fixture
def farm(monkeypatch):
    machine = {"enabled": True, "origin": list(ORIGIN)}
    state = NS(custom_data={cane.KEY: machine, "base_location": [0, 65, 0]})
    world = {(15, 65, 0): block("water", level="0")}
    client = NS(world=world, state=state, machine=machine, clicks=[], rows=[], inventory=[],
                closed=0, here=ORIGIN, supply=[], reject=None)
    slots = [dict(slot=i, id="minecraft:air", count=0) for i in range(63)]
    slots[27].update(id=cane.CANE, count=64)
    client.slots = slots

    def read(_, pos):
        return world.get(pos, block("dirt" if pos[1] == 65 else "air"))

    def place(pos, item, properties):
        assert read(client, pos)["id"] == "minecraft:air"
        client.clicks.append((pos, item, client.here))
        if item != client.reject:
            world[pos] = block(item, **properties)
        return True

    def call(_, command, **p):
        if command == "get_version":
            return {"capabilities": {"utility_blocks_v1": True}}
        if command == "get_screen":
            return dict(sync_id=0, cursor_empty=True)
        assert command == "place_block"
        assert p["support_face"] == "up"
        item = p["block"].split(":")[1]
        place((p["x"], p["y"], p["z"]), item, cane.PROPERTIES.get(item, {}))
        return dict(placed=True, postcondition_verified=True)

    def facing(_, pos, held, direction, *, properties, require_air):
        assert require_air is True
        assert direction == "north"
        assert held in ("minecraft:observer", "minecraft:piston", "minecraft:hopper")
        return place(pos, held.split(":")[1], properties)

    monkeypatch.setattr(cane, "_read", read)
    monkeypatch.setattr(cane, "_call", call)
    monkeypatch.setattr(cane, "_place_wire", lambda _, pos: place(pos, "redstone_wire", {"power": "0"}))
    monkeypatch.setattr(cane, "catalog_for", lambda *_: NS(list_containers=lambda: client.rows))
    monkeypatch.setattr(cane, "_position", lambda _: client.here)
    monkeypatch.setattr(cane, "_safe_stand", lambda *_: True)
    monkeypatch.setattr(cane, "_walk_to_stand", lambda _, s, d: setattr(client, "here", s) or True)
    monkeypatch.setattr(cane, "select_item", lambda *a, **k: True)
    monkeypatch.setattr(cane.directional, "_held_count", lambda *_: 1)
    monkeypatch.setattr(cane.directional, "_ready", lambda _: True)
    monkeypatch.setattr(cane.directional, "directional_available", lambda _: True)
    monkeypatch.setattr(cane.directional, "place_directional", facing)
    monkeypatch.setattr(machine_materials, "supply", lambda c, s, n: c.supply.append(n) or True)
    monkeypatch.setattr(cane, "count_item", lambda c, item: c.carried_cane)
    client.carried_cane = 1
    monkeypatch.setattr(cane, "open_verified_container", lambda *a, **k: dict(sync_id=3, slots=slots))
    monkeypatch.setattr(cane, "close_container", lambda c: setattr(c, "closed", c.closed + 1))
    return client


def test_designated_safe_site_only(farm):
    signals = NS(safe_for_local_work=True)
    assert cane.select(farm.state, signals, True).location == ORIGIN
    assert cane.select(farm.state, signals, False) is None
    assert cane.select(farm.state, NS(), True) is None
    farm.machine["next_check"] = 500
    assert cane.select(farm.state, signals, True, now=200) is None
    farm.machine.pop("next_check")
    for bad in ([2, 65, 2], [100, 65, 0], [14, 65, False], [14, 65]):
        farm.machine["origin"] = bad
        assert cane.select(farm.state, signals, True) is None
    farm.machine.update(enabled=False, origin=list(ORIGIN))
    assert not cane.run(farm, farm.state)[0]
    assert not farm.clicks


def test_build_and_observe_later_increase_only(farm):
    ok, detail, _, placed = cane.run(farm, farm.state)
    assert ok and placed == 10, detail
    assert farm.supply[0]["minecraft:cobblestone"] == 4
    assert farm.machine["output_cane"] == 0 and "last_yield_at" not in farm.machine
    assert farm.world[(14, 67, 1)]["state"]["facing"] == "north"
    assert farm.world[(14, 68, 1)]["state"]["facing"] == "north"
    assert farm.world[(14, 68, 2)]["id"] == "minecraft:redstone_wire"
    assert farm.world[(14, 66, -1)]["state"]["facing"] == "north"
    assert farm.world[(14, 66, -2)]["id"] == "minecraft:chest"
    assert farm.clicks[-1][1] == "sugar_cane"
    farm.world[(14, 67, 0)] = block("sugar_cane")
    assert not cane.run(farm, farm.state)[0]
    farm.slots[0].update(id=cane.CANE, count=3)
    ok, _, before, after = cane.run(farm, farm.state)
    assert ok and after - before == 3
    assert farm.machine["last_gain"] == 3
    assert not cane.run(farm, farm.state)[0]
    assert len(farm.clicks) == 10 and farm.closed == 4
    farm.slots.pop()
    assert not cane.run(farm, farm.state)[0]
    assert farm.closed == 5 and farm.machine["output_cane"] == 3


@pytest.mark.parametrize("pos,obstacle", [
    ((15, 65, 0), block("water", level="1")),
    ((14, 66, -2), block("chest", type="single")),
    ((14, 66, -3), block("chest")),
    ((14, 67, 0), block("stone")),
    ((14, 65, 0), block("stone")),
    ((13, 66, 2), block("torch")),
])
def test_refuses_obstructions_and_never_adopts_existing_blocks(farm, pos, obstacle):
    farm.world[pos] = obstacle
    assert not cane.run(farm, farm.state)[0]
    assert not farm.clicks and not farm.supply


def test_no_placement_or_crafting_without_capability_or_with_player_claim(farm, monkeypatch):
    farm.rows.append(dict(x=14, y=66, z=-3, dimension="minecraft:overworld", metadata_json={"player_owned": True}))
    assert not cane.run(farm, farm.state)[0]
    farm.rows.clear()
    monkeypatch.setattr(cane.directional, "directional_available", lambda _: False)
    assert not cane.run(farm, farm.state)[0]
    monkeypatch.setattr(cane.directional, "directional_available", lambda _: True)
    monkeypatch.setattr(cane, "_call", lambda *_: {})
    assert "guarded block placement" in cane.run(farm, farm.state)[1]
    assert not farm.clicks and not farm.supply


def test_partial_build_resumes_only_from_reverified_prefix(farm):
    farm.reject = "observer"
    assert not cane.run(farm, farm.state)[0]
    assert farm.machine["placed"] == 3
    farm.reject = None
    farm.world[(14, 67, 1)]["state"]["facing"] = "south"
    assert not cane.run(farm, farm.state)[0]
    assert len(farm.clicks) == 4
    farm.world[(14, 67, 1)]["state"]["facing"] = "north"
    assert cane.run(farm, farm.state)[3] == 7
    assert farm.supply[-1]["minecraft:cobblestone"] == 2


def test_missing_materials_or_unsafe_arrival_stop(farm, monkeypatch):
    monkeypatch.setattr(cane, "_walk_to_stand", lambda *_: False)
    assert not cane.run(farm, farm.state)[0]
    monkeypatch.setattr(machine_materials, "supply", lambda *_: False)
    assert "missing" in cane.run(farm, farm.state)[1]
    assert not farm.clicks


def test_starter_cane_fetched_only_when_nothing_can_supply_it(farm, monkeypatch):
    from baritone_client.automator import starter_cane

    calls = []
    monkeypatch.setattr(machine_materials, "managed_count", lambda s, item: 0)
    monkeypatch.setattr(starter_cane, "fetch", lambda c, anchor, keep_out: calls.append((anchor, keep_out))
                        or (c.carried_cane == 0 and setattr(c, "carried_cane", 1)) or (True, "ok"))
    cane._starter_cane(farm, farm.state, ORIGIN, {cane.CANE: 1})
    assert calls == []  # already carried
    farm.carried_cane = 0
    monkeypatch.setattr(machine_materials, "managed_count", lambda s, item: 3)
    cane._starter_cane(farm, farm.state, ORIGIN, {cane.CANE: 1})
    assert calls == []  # a managed home chest holds some
    monkeypatch.setattr(machine_materials, "managed_count", lambda s, item: 0)
    cane._starter_cane(farm, farm.state, ORIGIN, {"minecraft:hopper": 1})
    assert calls == []  # the cane is already planted
    cane._starter_cane(farm, farm.state, ORIGIN, {cane.CANE: 1})
    assert calls == [((0, 65, 0), [(13, -2, 15, 3)])]


def test_missing_wild_cane_names_the_real_shortage(farm, monkeypatch):
    from baritone_client.automator import starter_cane

    farm.carried_cane = 0
    monkeypatch.setattr(machine_materials, "managed_count", lambda s, item: 0)
    monkeypatch.setattr(starter_cane, "fetch", lambda *a, **k: (False, "no wild cane near home"))
    ok, detail, *_ = cane.run(farm, farm.state)
    assert not ok and "no starter cane: no wild cane near home" in detail
    assert farm.supply == [] and farm.clicks == []
