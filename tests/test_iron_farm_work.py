from copy import deepcopy
from types import SimpleNamespace

import pytest

from baritone_client.automator import iron_farm_work as work
from baritone_client.automator.phases import iron_farm as phase
from baritone_client.common.iron_farm import iron_farm_witnesses


@pytest.fixture
def farm(monkeypatch):
    location = [10, 64, 10]
    witnesses = iron_farm_witnesses(location)
    record = dict(enabled=True, farm_location=location, structure_witnesses=witnesses,
                  approved_output=witnesses["chest"])
    state = SimpleNamespace(custom_data={
        work.KEY: record, "structures": {"starter_house": {"origin": [0, 64, 0]}}})
    blocks = {tuple(pos): dict(id="minecraft:stone") for pos in witnesses["spawn_platform"]}
    for pos in witnesses["beds"]:
        blocks[tuple(pos)] = dict(id="minecraft:white_bed", state={"part": "foot"})
    blocks[tuple(witnesses["water_source"])] = dict(id="minecraft:water")
    blocks[tuple(witnesses["lava_source"])] = dict(id="minecraft:lava")
    hopper = blocks[tuple(witnesses["hopper"])] = dict(id="minecraft:hopper", state={
        "enabled": "true", "facing": "down"})
    chest = blocks[tuple(witnesses["chest"])] = dict(id="minecraft:chest", state={"type": "single"})
    entities = [dict(id=i, type="minecraft:villager" if i < 3 else "minecraft:zombie",
                     position=dict(zip("xyz", location)), is_baby=False, can_see_player=False, is_aggressive=False)
                for i in range(4)]
    slots = [dict(slot=i, id="minecraft:air", count=0) for i in range(63)]
    slots[0].update(id=work.IRON, count=9)
    slots[1].update(id=work.POPPY, count=5)
    player = dict(position=dict(zip("xyz", location)), health=20, food_level=19, is_dead=False,
                  is_on_ground=True, is_pathing=False, game_mode="survival",
                  dimension="minecraft:overworld")
    calls, rows, events = [], [], []

    def dispatch(command, args):
        calls.append(command)
        if command == "get_state":
            return player
        if command == "get_block":
            return {"loaded": True, **blocks[tuple(args[k] for k in "xyz")]}
        if command == "get_entities":
            return dict(entities=entities)
        if command == "get_screen":
            return dict(sync_id=2, slots=deepcopy(slots))
        if command == "inventory_click":
            i = args["slot"]
            assert args["sync_id"] == 2 and args["type"] == "QUICK_MOVE"
            target = next(s for s in slots[27:] if not s["count"])
            target.update(id=slots[i]["id"], count=slots[i]["count"])
            slots[i].update(id="minecraft:air", count=0)
            return {}
        assert command == "close_screen"
        return {}

    def opened(client, pos, *, attempts, allow_recovery_access):
        assert pos == tuple(record["approved_output"]) and not allow_recovery_access
        return dispatch("get_screen", {})

    monkeypatch.setattr(work, "open_verified_container", opened)
    monkeypatch.setattr(work, "catalog_for", lambda *_: SimpleNamespace(list_containers=lambda: rows))
    monkeypatch.setattr(work, "emit_diagnostic", lambda event, **kw: events.append((event, kw)))
    return SimpleNamespace(client=SimpleNamespace(transport=SimpleNamespace(dispatch=dispatch)),
                           state=state, record=record, slots=slots, player=player, hopper=hopper,
                           chest=chest, entities=entities, calls=calls, rows=rows, events=events)


def test_select_and_collect(farm):
    signals = SimpleNamespace(safe_for_local_work=True)
    assert not work.select(farm.state, signals, False)
    assert not work.select(farm.state, SimpleNamespace(safe_for_local_work=False), True)
    assert work.select(farm.state, signals, True).location == tuple(farm.record["approved_output"])
    ok, _, before, after = work.run(farm.client, farm.state)
    assert ok and (before, after) == (0, 14)
    assert farm.events[-1][0] == "iron_farm_visit"
    assert farm.record["last_visit"]["replenished_iron"] is None
    assert farm.record["last_visit"]["poppies_cleared"] == 5
    assert farm.record["remaining_iron"] == 0
    assert not work.select(farm.state, signals, True)
    farm.slots[0].update(id=work.IRON, count=3)
    assert work.run(farm.client, farm.state)[0]
    assert farm.record["last_visit"]["replenished_iron"] == 3
    assert not work.run(farm.client, farm.state)[0]
    assert farm.record["last_visit"]["replenished_iron"] == 0


@pytest.mark.parametrize("change", [
    lambda f: f.record.update(enabled=False),
    lambda f: f.record.update(approved_output=[0, 0, 0]),
    lambda f: f.record["structure_witnesses"].update(beds=[]),
    lambda f: f.player.pop("is_dead"),
    lambda f: f.player.update(health=float("nan")),
    lambda f: f.player.update(game_mode="creative"),
    lambda f: f.player.update(dimension="minecraft:the_nether"),
    lambda f: f.entities[0].update(is_baby=True),
    lambda f: f.entities[0].update(id=1),
    lambda f: f.entities[3].update(can_see_player=True),
    lambda f: f.hopper["state"].update(enabled="false"),
    lambda f: f.hopper["state"].update(facing="east"),
    lambda f: f.chest.update(loaded=False),
    lambda f: f.chest["state"].update(type="left"),
    lambda f: f.slots[1].update(id="minecraft:diamond"),
    lambda f: f.slots.pop(),
    lambda f: f.rows.append(dict(x=11, y=64, z=13, dimension="minecraft:overworld",
                                 metadata_json={"player_owned": True})),
])
def test_refusals(farm, change):
    change(farm)
    assert not work.run(farm.client, farm.state)[0]
    assert "inventory_click" not in farm.calls


def test_transfer_ack_does_not_replace_observation(farm, monkeypatch):
    monkeypatch.setattr(work, "verified_quick_move", lambda *a, **k: 9)
    assert not work.run(farm.client, farm.state)[0]
    assert "unverified" in farm.record["last_visit"]["blocker"]
    assert farm.calls[-1] == "close_screen"


def test_phase_fallback_requires_verified_site_and_specific_approval(farm):
    proof = dict(farm_location=farm.record.pop("farm_location"),
                 structure_witnesses=farm.record.pop("structure_witnesses"))
    farm.state.get_phase_payload = lambda _: proof
    assert not work.run(farm.client, farm.state)[0]
    proof.update(structure_verified=True)
    assert work.run(farm.client, farm.state)[0]
    farm.record["approved_output"] = [2, 64, 8]
    assert not work.run(farm.client, farm.state)[0]


def test_recovery_propagates(farm, monkeypatch):
    def interrupt(*args, **kw):
        raise work.SurvivalRecoveryRequired()

    monkeypatch.setattr(work, "verified_quick_move", interrupt)
    with pytest.raises(work.SurvivalRecoveryRequired):
        work.run(farm.client, farm.state)
    assert farm.calls[-1] == "close_screen"


def test_unbuilt_site_never_transports(monkeypatch):
    state = SimpleNamespace(get_phase_payload=lambda _: dict(farm_location=[5, 62, 5]),
                            record_phase_payload=lambda *_: None)
    monkeypatch.setattr(phase, "construct_iron_farm", lambda *_: (False, {}, "missing blocks"))
    monkeypatch.setattr(phase, "get_nearby_entities", lambda *a, **kw: [
        dict(type="minecraft:villager", id=1, position=[20, 62, 5])])
    monkeypatch.setattr(phase, "transport_entity_to_farm", lambda *a, **kw: pytest.fail("transport attempted"))
    result = phase.IronFarmHandler().execute(None, None, state)
    assert "missing blocks" in result.reason
