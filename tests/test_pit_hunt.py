"""Endermen in a cave pit are struck from a sealed tunnel cell below it."""

import time
from types import SimpleNamespace

import pytest

from baritone_client.automator import pit_hunt
from baritone_client.common import combat_loadout, combat_telemetry, pearl_pit as pp, tunnel_miner as tm
from tests.test_tunnel_miner import AIR, ENTRANCE, FakeWorld, _open_spine

PIT = (8, 45, 3)
SPINE = [(0, 70, 0), (1, 69, 0), (2, 68, 0), (3, 67, 0), (4, 66, 0)]


def enderman(eid=1, cell=PIT, **extra):
    x, y, z = cell
    return dict(type=pp._END, id=eid, uuid=f"e{eid}", health=40, is_living=True, distance=2.0,
                position=dict(x=x + .5, y=float(y), z=z + .5), can_see_player=True, **extra)


class PitWorld(FakeWorld):
    def __init__(self):
        super().__init__()
        for y in range(45, 49):
            self.blocks.pop((8, y, 3))
        self.pearls = 0
        self.hits = []
        self.entities = [enderman(n) for n in (1, 2, 3)]
        self.state_extra = dict(is_on_ground=True, path_calculating=False)

    def dispatch(self, route, payload):
        if route == "get_combat_snapshot":
            x, y, z = self.pos
            player = dict(position=dict(x=x + .5, y=float(y), z=z + .5), dimension="minecraft:overworld",
                          health=self.health, food_level=18, screen="none", has_gui=False, eyes_in_water=False,
                          on_fire=False, is_dead=False, is_on_ground=True, is_pathing=False,
                          path_calculating=False, is_using_item=False, attack_cooldown=1,
                          main_hand="minecraft:iron_sword")
            return dict(snapshot_version=1, tick=100, count=len(self.entities), skipped_count=0,
                        radius=payload["radius"], player=player, entities=[dict(e) for e in self.entities])
        if route == "look_at":
            return dict(yaw=0, pitch=0)
        if route == "attack_entity":
            self.hits.append(payload["entity_id"])
            self.pearls += 1
            for e in self.entities:
                if e["id"] == payload["entity_id"]:
                    e["health"] = 0
            return dict(attacked=True, entity_id=payload["entity_id"], entity_type=pp._END)
        if route == "get_inventory":
            rows = [dict(slot=n, id="minecraft:air", count=0) for n in range(36)]
            for n in (0, 1):
                rows[n] = dict(slot=n, id="minecraft:iron_pickaxe", count=1, max_damage=250, damage=0)
            if self.pearls:
                rows[2] = dict(slot=2, id=pp._PEARL, count=self.pearls)
            return dict(inventory=rows, snapshot_valid=True, selected_slot=0)
        return super().dispatch(route, payload)


@pytest.fixture
def world(monkeypatch):
    w = PitWorld()
    clock = [time.monotonic()]
    monkeypatch.setattr("baritone_client.common.navigation.goto", w.goto)
    monkeypatch.setattr("baritone_client.common.harness_ops.place_block_exact", w.place)
    monkeypatch.setattr("baritone_client.common.resources.equip_best_pickaxe", lambda _c, **_k: True)
    monkeypatch.setattr(tm.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(tm.time, "sleep", lambda s: clock.__setitem__(0, clock[0] + s))
    monkeypatch.setattr("baritone_client.common.inventory.select_item", lambda *_a, **_k: True)
    monkeypatch.setattr(combat_loadout, "equip_best_weapon", lambda *_: True)
    monkeypatch.setattr(combat_telemetry, "record_melee_attack", lambda *_: None)
    monkeypatch.setattr(pp, "_in_reach", lambda *_: True)
    return w


def miner_for(world, **kwargs):
    return pp.PitMiner(world, PIT, surface_y=70, deadline=tm.time.monotonic() + 10_000, entrance=ENTRANCE,
                       count_fn=lambda item: world.torches if item == "minecraft:torch" else 0, **kwargs)


def test_groups_need_depth_and_company():
    crowd = [enderman(n) for n in range(3)]
    assert pp.groups(crowd, 70) == [(PIT, 3)]
    assert pp.groups(crowd[:2], 70) == [] == pp.groups(crowd, 60)
    dead = [dict(e, health=0) for e in crowd]
    assert pp.groups(dead, 70) == []


def test_tunnel_stays_sealed_from_the_pit_until_it_is_opened(world):
    miner = miner_for(world)
    strike = miner.approach()
    x, y, z = strike.stand
    assert world.pos == strike.stand and y == PIT[1] - 2
    assert abs(x - PIT[0]) <= 1 and abs(z - PIT[2]) <= 1
    assert not {c for c, _ in world.dug} & set(strike.openings)
    miner.open(strike)
    assert all(world.blocks.get(c, AIR) == AIR for c in strike.openings)
    # One block high above the head: no adult mob fits through.
    assert world.blocks[(x, y + 3, z)] == "minecraft:stone"


@pytest.mark.parametrize("fluid", ["minecraft:water", "minecraft:lava"])
def test_no_strike_cell_beside_fluid(world, fluid):
    world.pos = (8, 43, 7)
    for x in (6, 10):
        world.blocks[(x, 44, 3)] = fluid
    for z in (1, 5):
        world.blocks[(8, 44, z)] = fluid
    for dx, dz in ((1, 1), (1, -1), (-1, 1), (-1, -1)):
        world.blocks[(8 + 2 * dx, 44, 3 + dz)] = fluid
    assert pp.strikes(miner_for(world).view(), PIT) == []


def test_only_the_trapped_group_is_ignored(world):
    miner = miner_for(world)
    world.entities = [enderman()]
    assert not miner.hostiles()
    world.entities = [enderman(cell=(12, 45, 3))]
    assert miner.hostiles()
    world.entities = [dict(enderman(), type="minecraft:zombie")]
    assert miner.hostiles()


def strike_ready(world):
    miner = miner_for(world)
    strike = miner.approach()
    miner.open(strike)
    return strike, pit_hunt.Hunt(world, 20, 0)


def test_fight_until_cleared_or_enough_pearls(world):
    strike, hunt = strike_ready(world)
    assert pp.fight(world, PIT, strike, 2, hunt) == "target_met" and world.pearls == 2
    assert pp.fight(world, PIT, strike, 20, hunt) == "cleared" and world.hits == [1, 2, 3]
    assert hunt.counts["encounter"] == 3 and hunt.counts["confirmed_kill"] >= 1


@pytest.mark.parametrize("case,reason", [("health", "health"), ("moved", "moved"), ("zombie", "hostile")])
def test_fight_stops_without_a_swing_when_unsafe(world, case, reason):
    strike, hunt = strike_ready(world)
    if case == "health":
        world.health = 12.0
    elif case == "moved":
        world.pos = strike.approach
    else:
        zombie = dict(enderman(9, cell=strike.approach), type="minecraft:zombie", distance=1.0)
        world.entities.append(zombie)
    assert pp.fight(world, PIT, strike, 20, hunt) == reason and not world.hits


@pytest.fixture
def trip(world, monkeypatch):
    _open_spine(world, SPINE)
    monkeypatch.setattr(pit_hunt, "_prepare", lambda *_: "")
    real = tm.TunnelMiner.__init__
    monkeypatch.setattr(tm.TunnelMiner, "__init__", lambda self, *a, **k: real(
        self, *a, **{"count_fn": lambda item: world.torches if "torch" in item else 0, **k}))
    state = SimpleNamespace(custom_data={"iron_stockpile": {"spine": [list(c) for c in SPINE]}})
    return SimpleNamespace(world=world, state=state, iron=state.custom_data["iron_stockpile"])


def test_trip_brings_pearls_home_and_leaves_the_iron_route_alone(trip):
    before = [list(c) for c in SPINE]
    assert pit_hunt.attempt(trip.world, trip.state, 3, now=1000)
    data = trip.state.custom_data[pit_hunt.KEY]
    assert trip.world.pearls == 3 and trip.world.pos == ENTRANCE
    assert "return_pending" not in data and trip.iron == {"spine": before}
    floors = {(x, y - 1, z) for x, y, z in SPINE}
    assert not floors & {c for c, _ in trip.world.dug}
    # Paced afterwards, and the same cell is used again without new digging.
    assert not pit_hunt.attempt(trip.world, trip.state, 6, now=1001)
    trip.world.entities = [enderman(n) for n in (4, 5, 6)]
    dug = len(trip.world.dug)
    assert pit_hunt.attempt(trip.world, trip.state, 6, now=1000 + 7 * 3600)
    assert trip.world.pearls == 6 and trip.world.pos == ENTRANCE and len(trip.world.dug) <= dug + 2


def test_interrupted_trip_climbs_out_before_anything_else(trip, monkeypatch):
    def crash(*_a, **_k):
        raise KeyboardInterrupt

    monkeypatch.setattr(pp, "fight", crash)
    with pytest.raises(KeyboardInterrupt):
        pit_hunt.attempt(trip.world, trip.state, 3, now=1000)
    assert trip.world.pos != ENTRANCE
    assert not pit_hunt.attempt(trip.world, trip.state, 3, now=10 ** 6)
    assert "verified" in pit_hunt.resume(trip.world, trip.state)
    assert trip.world.pos == ENTRANCE and pit_hunt.resume(trip.world, trip.state) is None


@pytest.mark.parametrize("case", ["no_pit", "no_mine", "iron_return", "unprepared"])
def test_no_departure(trip, monkeypatch, case):
    if case == "no_pit":
        trip.world.entities = []
    if case == "no_mine":
        trip.iron["spine"] = []
    if case == "iron_return":
        trip.iron["return_pending"] = True
    if case == "unprepared":
        monkeypatch.setattr(pit_hunt, "_prepare", lambda *_: "no torches")
    assert not pit_hunt.attempt(trip.world, trip.state, 3, now=1000)
    assert not trip.world.dug and trip.world.pos == ENTRANCE


def test_survey_keeps_pits_and_never_raises(trip):
    pit_hunt.survey(trip.world, trip.state, entities=[enderman(n) for n in range(3)], height=70, now=5)
    pit_hunt.survey(trip.world, trip.state, entities=[], height=70, now=6)
    row, = trip.state.custom_data[pit_hunt.KEY]["pits"].values()
    assert row == dict(cell=list(PIT), count=3, seen=5)
    assert pit_hunt.survey(trip.world, trip.state, entities=[{}], height=70) == []
