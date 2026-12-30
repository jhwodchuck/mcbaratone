"""A damaged house gets repaired while progression holds the schedule."""
from dataclasses import replace
from types import SimpleNamespace
import time

import pytest

from baritone_client.automator import adaptive_scheduler as adaptive, gameplay_plan as plan
from baritone_client.automator import gear_recycling
from baritone_client.automator import house_upkeep, local_upkeep, unlock_recovery, yard_light
from baritone_client.automator.local_opportunity import OpportunityKind as Kind
from baritone_client.automator.state_manager import Phase
from baritone_client.common import base, house_materials

ORIGIN = (10, 64, 20)
DOOR = (13, 65, 20)
NOW = 1_000_000


@pytest.fixture
def home(monkeypatch):
    monkeypatch.setattr(yard_light, "due", lambda *_: False)
    state = SimpleNamespace(custom_data={
        "base_location": [10, 64, 20],
        "structures": {"starter_house": {"origin": list(ORIGIN)}},
    })
    signals = adaptive.GameSignals(observed=True, entities_observed=True, food=20, health=20,
                                   dimension="minecraft:overworld", position=(12, 64, 20),
                                   world_time=24000 * 9 + 3000, free_pack_slots=12,
                                   inventory={"minecraft:bread": 42, "minecraft:oak_planks": 64})
    return state, signals


def choose(state, signals, now=NOW, ready=True):
    return local_upkeep.production_due(state, signals, now, lambda *_: ready, None)


def is_repair(job):
    return (job is not None and job.kind is Kind.HOUSE_UPKEEP
            and house_upkeep.job_options(job.target_item) == {})


def test_progression_turn_offers_the_house_repair(home):
    state, signals = home
    assert is_repair(choose(state, signals))
    assert choose(state, signals, ready=False) is None


@pytest.mark.parametrize("change", [
    dict(world_time=24000 * 9 + 7000), dict(world_time=-1), dict(health=11), dict(nearby_hostiles=1),
    dict(position=(150, 64, 20)), dict(inventory={"minecraft:bread": 42}),
])
def test_no_repair_when_late_unsafe_away_or_without_planks(home, change):
    state, signals = home
    assert choose(state, replace(signals, **change)) is None


def test_a_recently_verified_house_is_left_alone_until_the_next_check(home):
    state, signals = home
    house_upkeep._mark_house_repaired(state)
    assert choose(state, signals) is None
    house = state.custom_data["structures"]["starter_house"]
    house["structure_checked_at"] -= house_upkeep.HOUSE_STRUCTURE_RECHECK_INTERVAL + 1
    assert is_repair(choose(state, signals))


def test_yard_audit_and_repair_alternate(home, monkeypatch):
    state, signals = home
    monkeypatch.setattr(yard_light, "due", lambda *_: True)
    assert is_repair(choose(state, signals))
    history = state.custom_data.setdefault("adaptive_scheduler", {}).setdefault("opportunities", {})
    history["house_upkeep"] = {"target": list(ORIGIN)}
    assert choose(state, signals).target_item == "yard_light"
    history["house_upkeep"] = {"target": "yard_light"}
    assert is_repair(choose(state, signals))


def test_repair_fills_an_idle_unlock_delay(home, monkeypatch):
    state, signals = home
    monkeypatch.setattr(unlock_recovery.pack_upkeep, "select_pack_opportunity", lambda *_: None)
    monkeypatch.setattr(gear_recycling, "select_gear_recycling", lambda *_: None)
    monkeypatch.setattr(unlock_recovery, "_pending", lambda *_: False)
    turn = plan.TurnPlan(Phase.WORLD_UNLOCK, "unlock_recovery", "retry in 200s",
                         frozenset({Kind.PACK_UPKEEP, Kind.HOUSE_UPKEEP}))

    def pick(turn):
        return unlock_recovery.choose(None, state, signals, NOW, lambda *_: True, None, turn)

    assert is_repair(pick(turn))
    assert pick(replace(turn, hold="")) is None


@pytest.mark.parametrize("after,waits", [(120, True), (150, False)])
def test_only_a_fruitless_pass_waits_half_an_hour(home, monkeypatch, after, waits):
    state, signals = home
    built = []

    def progress(*_):
        shell = (after if built else 120) - 98
        return {"floor": 49, "shell": shell, "roof": 49, "floor_total": 49, "shell_total": 70,
                "roof_total": 49, "door_present": False}

    monkeypatch.setattr(base, "summarize_house_progress", progress)
    monkeypatch.setattr(base, "build_good_house", lambda *_a, **_k: built.append(1) and False)
    monkeypatch.setattr("baritone_client.common.navigation.goto", lambda *_a, **_k: True)
    client = SimpleNamespace(transport=SimpleNamespace(dispatch=lambda *_a, **_k: {}))
    success, *_ = house_upkeep.run_house_upkeep(client, state)
    assert success is not waits
    now = time.time()
    assert (choose(state, signals, now) is None) is waits
    assert is_repair(choose(state, signals, now + house_upkeep.HOUSE_STRUCTURE_RECHECK_INTERVAL + 1))


class Site:
    """A house with holes, a real inventory count and no way to gather or craft."""

    def __init__(self, monkeypatch, holes, inventory, door=False):
        self.inventory = dict(inventory)
        self.blocks = {(x, y, z): "minecraft:cobblestone" if role == "floor" else "minecraft:oak_planks"
                       for x, y, z, role in base._good_house_plan(*ORIGIN)}
        for role, count in holes.items():
            cells = [(x, y, z) for x, y, z, r in base._good_house_plan(*ORIGIN) if r == role]
            for cell in cells[:count]:
                self.blocks.pop(cell)
        if door:
            self.blocks[DOOR] = "minecraft:oak_door"
        self.calls = []
        self.clock = 1000
        self.client = SimpleNamespace(transport=SimpleNamespace(dispatch=self.dispatch))
        monkeypatch.setattr(base, "count_item", lambda _c, item: self.inventory.get(item, 0))
        monkeypatch.setattr(base, "robust_place", self.place)
        monkeypatch.setattr(base, "_place_north_wall_door",
                            lambda _c, x, y, z, item: self.place(_c, x, y, z, item))
        monkeypatch.setattr(base, "wait_for_safe_daylight", lambda *_a, **_k: self.calls.append("wait") or True)
        monkeypatch.setattr(base.time, "sleep", self.sleep)
        monkeypatch.setattr("baritone_client.common.harness_ops.move_near", lambda *_a, **_k: True)
        monkeypatch.setattr(base, "craft", self.log("craft"))
        monkeypatch.setattr("baritone_client.common.resources.gather_wood", self.log("wood"))
        monkeypatch.setattr("baritone_client.common.resources.gather_stone", self.log("stone"))

    def log(self, name):
        return lambda *_a, **_k: self.calls.append(name) and False

    def sleep(self, seconds):
        self.clock += int(seconds * 20)

    def dispatch(self, command, payload):
        if command == "get_block":
            return {"id": self.blocks.get((payload["x"], payload["y"], payload["z"]), "minecraft:air")}
        return {"world_time": self.clock} if command == "get_state" else {}

    def place(self, _client, x, y, z, item):
        if self.inventory.get(item, 0) <= 0:
            return False
        self.inventory[item] -= 1
        self.blocks[(x, y, z)] = item
        return True

    def build(self, upkeep=True):
        return base.build_good_house(self.client, *ORIGIN, upkeep=upkeep)

    def holes(self):
        return sum(1 for x, y, z, role in base._good_house_plan(*ORIGIN)
                   if not base._matches_house_role(self.blocks.get((x, y, z), ""), role))


def test_carried_door_and_planks_finish_a_blown_open_house(monkeypatch):
    # The live case: 68 planks were demanded although a door was carried, and
    # the full pack could not craft the last four.
    site = Site(monkeypatch, {"floor": 4, "shell": 39, "roof": 11},
                {"minecraft:oak_planks": 64, "minecraft:oak_door": 17, "minecraft:cobblestone": 67,
                 "minecraft:birch_log": 10})
    assert site.build()
    assert site.calls == [] and site.holes() == 0
    assert site.blocks[DOOR] == "minecraft:oak_door"


def test_repair_spends_what_is_carried_before_gathering(monkeypatch):
    site = Site(monkeypatch, {"shell": 30}, {"minecraft:oak_planks": 12, "minecraft:oak_door": 1})
    assert not site.build()
    assert site.calls == [] and site.holes() == 30 - 12


def test_a_short_floor_batch_uses_carried_stone_and_leaves_walls_for_later(monkeypatch):
    site = Site(monkeypatch, {"floor": 5, "shell": 30},
                {"minecraft:oak_planks": 12, "minecraft:oak_door": 1, "minecraft:cobblestone": 3})
    assert not site.build()
    assert site.calls == [] and site.holes() == 35 - 3


@pytest.mark.parametrize("inventory,holes,expected", [
    ({"minecraft:oak_door": 1, "minecraft:cobblestone": 64}, {"shell": 5}, "wood"),
    ({"minecraft:oak_planks": 5, "minecraft:cobblestone": 64}, {}, "wood"),
    ({"minecraft:oak_planks": 64, "minecraft:oak_door": 1}, {"floor": 2}, "stone"),
])
def test_repair_still_gathers_when_nothing_fits_the_hole(monkeypatch, inventory, holes, expected):
    site = Site(monkeypatch, holes, inventory)
    assert not site.build()
    assert site.calls == [expected]


def test_a_new_house_waits_for_its_full_material_list(monkeypatch):
    site = Site(monkeypatch, {"floor": 49, "shell": 70, "roof": 49},
                {"minecraft:oak_planks": 64, "minecraft:cobblestone": 64})
    assert not site.build(upkeep=False)
    assert site.calls == ["wood"] and site.holes() == 168


def test_a_missing_door_alone_needs_no_planks_when_one_is_carried(monkeypatch):
    site = Site(monkeypatch, {}, {"minecraft:oak_door": 1})
    assert site.build()
    assert site.calls == []


@pytest.mark.parametrize("planks,expected", [(5, ["wood"]), (6, ["craft", "craft"])])
def test_a_door_is_crafted_from_carried_planks_before_gathering(monkeypatch, planks, expected):
    site = Site(monkeypatch, {}, {"minecraft:oak_planks": planks})
    assert not site.build()
    assert site.calls == expected


def test_a_whole_shell_sends_no_upkeep_pass_out_for_materials(monkeypatch):
    # A pass can be here only to clear the interior.
    site = Site(monkeypatch, {}, {"minecraft:oak_planks": 4}, door=True)
    assert site.build()
    assert site.calls == []


def test_a_build_phase_keeps_its_gathering_and_its_stone_reserve(monkeypatch):
    holes, stock = {"floor": 2, "shell": 1}, {"minecraft:oak_planks": 64, "minecraft:oak_door": 1,
                                              "minecraft:cobblestone": 5}
    site = Site(monkeypatch, holes, stock)
    site.build(upkeep=False)
    assert site.calls == ["stone", "wait"]
    site = Site(monkeypatch, {"shell": 30}, {"minecraft:oak_planks": 12, "minecraft:oak_door": 1})
    assert not site.build(upkeep=False)
    assert site.calls == ["wood"]


@pytest.mark.parametrize("clock", [9000, 13000, 23000])
def test_an_upkeep_pass_never_waits_for_morning(monkeypatch, clock):
    site = Site(monkeypatch, {"shell": 39, "roof": 11}, {"minecraft:oak_planks": 64, "minecraft:oak_door": 1})
    site.clock = clock
    assert not site.build()
    assert site.calls == [] and site.holes() == 50
    assert site.clock - clock < 100


def test_an_upkeep_pass_stops_between_stages_when_the_day_runs_out(monkeypatch):
    site = Site(monkeypatch, {"shell": 20, "roof": 13}, {"minecraft:oak_planks": 64, "minecraft:oak_door": 1})
    site.clock = 8000
    place = site.place

    def slow(*args):
        site.clock += 60
        return place(*args)

    monkeypatch.setattr(base, "robust_place", slow)
    assert not site.build()
    assert site.calls == [] and site.holes() == 13


@pytest.mark.parametrize("start,seconds,why", [(1000, 85, "budget"), (8500, 20, "dusk")])
def test_slow_placements_end_the_pass_and_the_next_one_continues(monkeypatch, start, seconds, why):
    # Live A1 2026-12-29: 85 s a block kept the first repair out past sunset.
    site = Site(monkeypatch, {"shell": 39}, {"minecraft:oak_planks": 64, "minecraft:oak_door": 1})
    site.clock, elapsed = start, [0.0]
    monkeypatch.setattr(house_materials, "time", SimpleNamespace(monotonic=lambda: elapsed[0]))
    place = site.place

    def slow(*args):
        elapsed[0] += seconds
        site.clock += seconds * 20
        return place(*args)

    monkeypatch.setattr(base, "robust_place", slow)
    assert not site.build()
    assert 0 < site.holes() < 39 and DOOR not in site.blocks
    assert elapsed[0] <= house_materials.UPKEEP_PASS_SECONDS + seconds
    assert site.clock < house_materials.UPKEEP_DAY_END + seconds * 20 + 1
    left, site.clock, seconds = site.holes(), 1000, 0
    assert site.build() and left > 0 and site.holes() == 0


def test_a_build_phase_has_no_pass_limit(monkeypatch):
    client = SimpleNamespace(transport=SimpleNamespace(dispatch=lambda *_a: {"world_time": 20000}))
    assert house_materials.upkeep_limit(client, True)()
    assert not house_materials.upkeep_limit(client, False)()


@pytest.mark.parametrize("bad", ["floor", "shell"])
def test_cells_that_never_place_cannot_starve_the_rest(monkeypatch, bad):
    site = Site(monkeypatch, {"floor": 6, "shell": 39, "roof": 11},
                {"minecraft:oak_planks": 64, "minecraft:oak_door": 1, "minecraft:cobblestone": 64})
    stuck = set([(x, y, z) for x, y, z, role in base._good_house_plan(*ORIGIN)
                 if role == bad and (x, y, z) not in site.blocks][:6])
    elapsed, place = [0.0], site.place
    monkeypatch.setattr(house_materials, "time", SimpleNamespace(monotonic=lambda: elapsed[0]))

    def slow(client, x, y, z, item):
        elapsed[0] += 60 if (x, y, z) in stuck else 6
        return (x, y, z) not in stuck and place(client, x, y, z, item)

    monkeypatch.setattr(base, "robust_place", slow)
    for _ in range(8):
        site.build()
    assert site.holes() == len(stuck) and site.blocks.get(DOOR) == "minecraft:oak_door"
    stuck.clear()
    site.build(), site.build()
    assert site.holes() == 0


def test_nothing_is_read_once_time_is_up(monkeypatch):
    site = Site(monkeypatch, {"shell": 39, "roof": 11}, {"minecraft:bamboo_planks": 64, "minecraft:oak_door": 1})
    over, reads = [], []
    count = base.count_item
    monkeypatch.setattr(base, "count_item", lambda *a: (over and reads.append(1)) or count(*a))
    monkeypatch.setattr(house_materials, "upkeep_limit", lambda *_: lambda: bool(over))
    place = site.place
    monkeypatch.setattr(base, "robust_place", lambda *a: over.append(1) or place(*a))
    assert not site.build()
    assert site.holes() == 49 and reads == []
