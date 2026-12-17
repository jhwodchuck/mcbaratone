"""Stocking the home pen: lead animals in with food, breed them inside, never hunt them."""

import math
from types import SimpleNamespace

import pytest

from baritone_client.automator import animal_pen, pen_herd
from baritone_client.common import (
    combat, emergency_food, home_respawn, house_door_travel, husbandry, inventory, navigation, pen_guard,
)

ORIGIN = (100, 64, 100)  # placeholder pen origin
SIZE = animal_pen.SIZE
GATE = animal_pen.gate_cell(ORIGIN)
OUTSIDE = (GATE[0], GATE[1], GATE[2] - 2)
CARROT, WHEAT, TOOL = "minecraft:carrot", "minecraft:wheat", "minecraft:stone_pickaxe"
FOOD_OF = {"pig": CARROT, "cow": WHEAT, "sheep": WHEAT, "chicken": "minecraft:wheat_seeds"}


def _yard(x, z):
    return pen_guard.inside(ORIGIN, SIZE, {"x": x, "y": ORIGIN[1] + 1, "z": z}, ring=True)


class Paddock:
    """A pen with a gate, a player and animals that follow the food they breed on."""

    def __init__(self, monkeypatch, *, pack=None, home=None, at=OUTSIDE):
        self.me = [at[0] + 0.5, float(at[1]), at[2] + 0.5]
        self.health = 20.0
        self.pack = {CARROT: 64, TOOL: 1, **(pack or {})}
        self.home = dict(home or {})
        self.held = TOOL
        self.gate_open = False
        self.look = None
        self.animals = {}
        self.fed = []
        self.chat = []
        self.clicks = 0
        self.click_hands = []
        self.gate_at_feeding = []
        self.client = SimpleNamespace(transport=SimpleNamespace(dispatch=self.dispatch))
        mp = monkeypatch
        mp.setattr(pen_guard, "_PENS", {})
        mp.setattr(navigation, "goto", lambda _c, x, y, z, **_k: self.walk(x + 0.5, z + 0.5))
        mp.setattr(navigation, "goto_xz", lambda _c, x, z, **_k: self.walk(x + 0.5, z + 0.5))
        mp.setattr(inventory, "count_item", lambda _c, item: self.pack.get(item, 0))
        mp.setattr(inventory, "select_item", self.select)
        mp.setattr(house_door_travel, "_safe_tool_slot", self.hold_tool)
        mp.setattr(home_respawn, "withdraw_from_home_containers", self.withdraw)
        mp.setattr(husbandry, "_approach_and_feed", self.feed)
        mp.setattr(pen_herd.time, "sleep", lambda _s: self.tick())

    # -- the world ---------------------------------------------------------------
    def add(self, kind, x, z, *, follows=True, baby=False, speed=99.0):
        ident = len(self.animals) + 1
        self.animals[ident] = {"id": ident, "type": f"minecraft:{kind}", "pos": [x, ORIGIN[1] + 1.0, z],
                               "follows": follows, "is_baby": baby, "speed": speed}
        return ident

    def penned(self, kind=None):
        return [a for a in self.animals.values() if (kind is None or a["type"].endswith(kind))
                and pen_guard.inside(ORIGIN, SIZE, {"x": a["pos"][0], "y": a["pos"][1], "z": a["pos"][2]})]

    def walk(self, x, z):
        if _yard(*self.me[::2]) != _yard(x, z) and not self.gate_open:
            return False  # the fence is in the way
        self.me = [x, ORIGIN[1] + 1.0, z]
        self.tick()
        return True

    def tick(self):
        for animal in self.animals.values():
            if not animal["follows"] or self.held != FOOD_OF[animal["type"].split(":")[1]]:
                continue
            ax, _ay, az = animal["pos"]
            gap = math.hypot(self.me[0] - ax, self.me[2] - az)
            if gap <= 1.2 or gap > 10:
                continue
            stride = min(gap - 1.2, animal["speed"])  # a slow animal closes the gap a little per tick
            nx = ax + (self.me[0] - ax) / gap * stride
            nz = az + (self.me[2] - az) / gap * stride
            if _yard(ax, az) != _yard(nx, nz) and not self.gate_open:
                continue
            animal["pos"][0], animal["pos"][2] = nx, nz

    def select(self, _c, item, **_k):
        if self.pack.get(item, 0) <= 0:
            return False
        self.held = item
        return True

    def hold_tool(self, _c):
        self.held = TOOL
        return (0, 1)

    def withdraw(self, _c, _s, item, wanted, **_k):
        taken = min(self.home.get(item, 0), max(0, wanted - self.pack.get(item, 0)))
        self.home[item] = self.home.get(item, 0) - taken
        self.pack[item] = self.pack.get(item, 0) + taken

    def feed(self, _c, animal, food, radius):
        self.pack[food] -= 1
        self.fed.append(animal["id"])
        self.gate_at_feeding.append(self.gate_open)
        return True, ""

    def dispatch(self, route, payload=None):
        payload = payload or {}
        if route == "get_combat_snapshot":
            return dict(player=dict(dimension="minecraft:overworld", health=self.health, food_level=20,
                                    world_time=2000), radius=16, skipped_count=0, entities=[])
        if route == "get_state":
            return {"health": self.health, "position": dict(zip("xyz", self.me))}
        if route == "get_entities":
            if len(self.fed) >= 2 and not any(a["is_baby"] for a in self.animals.values()):
                kind = self.animals[self.fed[0]]["type"].split(":")[1]
                self.add(kind, ORIGIN[0] + 3.5, ORIGIN[2] + 3.5, baby=True)
            found = []
            for animal in self.animals.values():
                gap = math.dist(self.me, animal["pos"])
                if gap <= payload.get("radius", 30):
                    found.append({"id": animal["id"], "type": animal["type"], "is_baby": animal["is_baby"],
                                  "distance": gap, "position": dict(zip("xyz", animal["pos"]))})
            return {"entities": found}
        if route == "get_block":
            if (payload["x"], payload["y"], payload["z"]) == GATE:
                return {"id": "minecraft:oak_fence_gate",
                        "state": {"facing": "south", "open": "true" if self.gate_open else "false"}}
            return {"id": "minecraft:air"}
        if route == "look_at":
            self.look = (payload["x"], payload["y"], payload["z"])
        if route == "interact_block" and self.look and tuple(math.floor(v) for v in self.look) == GATE:
            assert payload["expected_state"]["open"] == str(self.gate_open).lower()
            assert payload["expected_block"] == "minecraft:oak_fence_gate"
            self.gate_open = not self.gate_open
            self.clicks += 1
            self.click_hands.append(self.held)
        if route == "chat":
            self.chat.append(payload["message"])
        return {}


def _state(**record):
    return SimpleNamespace(custom_data={"base_location": [96, 65, 96], animal_pen.KEY: dict(record)})


def _tend(paddock, now=10_000.0, **record):
    record = dict(record)
    result = pen_herd.tend_pen(paddock.client, _state(), ORIGIN, SIZE, GATE, record, now)
    return result, record


# --- leading animals in -----------------------------------------------------------

def test_the_pen_is_counted_from_beside_it(monkeypatch):
    paddock = Paddock(monkeypatch, at=(103, 65, -60))  # far from home: the pen's pair is out of sight
    paddock.add("pig", 102.5, 102.5), paddock.add("pig", 104.5, 102.5)
    paddock.add("pig", 103.5, 60.5)
    (progress, detail, before, _after), _record = _tend(paddock)
    assert before == 2 and "a pig was born in the pen" in detail


def test_a_wild_pig_is_led_in_with_a_carrot_and_the_gate_is_shut_behind_it(monkeypatch):
    paddock = Paddock(monkeypatch)
    pig = paddock.add("pig", 103.5, 80.5)  # 20 m north of the gate
    (progress, detail, before, after), _record = _tend(paddock)
    assert progress and (before, after) == (0, 1) and "led a pig into the pen" in detail
    assert [a["id"] for a in paddock.penned("pig")] == [pig]
    assert not paddock.gate_open and not _yard(*paddock.me[::2])
    assert paddock.held == TOOL  # the carrot is put away, so the pig stays behind
    assert paddock.click_hands[0] == CARROT  # opened with the carrot still held, so the pig kept following
    assert paddock.chat == ["#set allowBreak false", "#set allowBreak true"]


def test_a_slow_animal_is_waited_for(monkeypatch):
    paddock = Paddock(monkeypatch)
    paddock.add("pig", 103.5, 80.5, speed=1.5)
    (progress, detail, _b, _a), _record = _tend(paddock)
    assert progress and "led a pig into the pen" in detail


def test_an_animal_that_stops_following_is_given_up_and_the_gate_stays_shut(monkeypatch):
    paddock = Paddock(monkeypatch)
    paddock.add("pig", 103.5, 80.5, follows=False)
    (progress, detail, before, after), _record = _tend(paddock)
    assert not progress and before == after == 0
    assert "the pig stopped following" in detail and "step(s)" in detail
    assert not paddock.gate_open and paddock.clicks == 0


def _wanders(monkeypatch, paddock, animal, *, every_time=False):
    """The animal strolls 14 m east while the player walks out to it."""
    walks = []

    def goto(_c, x, _y, z, **_k):
        ax, _ay, az = paddock.animals[animal]["pos"]
        out_to_it = math.hypot(x + 0.5 - ax, z + 0.5 - az) <= 3
        moved = paddock.walk(x + 0.5, z + 0.5)
        if out_to_it and (every_time or not walks):
            paddock.animals[animal]["pos"][0] += 14.0
        if out_to_it:
            walks.append((x, z))
        return moved

    monkeypatch.setattr(navigation, "goto", goto)
    return walks


def test_an_animal_that_wandered_off_during_the_walk_out_is_caught_up_with(monkeypatch):
    paddock = Paddock(monkeypatch)
    pig = paddock.add("pig", 103.5, 80.5)
    _wanders(monkeypatch, paddock, pig)
    (progress, detail, before, after), _record = _tend(paddock)
    assert progress and (before, after) == (0, 1) and "led a pig into the pen" in detail


def test_an_animal_that_keeps_wandering_off_is_given_up_after_a_few_tries(monkeypatch):
    paddock = Paddock(monkeypatch)
    pig = paddock.add("pig", 103.5, 80.5)
    walks = _wanders(monkeypatch, paddock, pig, every_time=True)
    (progress, detail, before, after), _record = _tend(paddock)
    assert not progress and before == after == 0
    assert "could not catch up with the pig (14 m off)" in detail
    assert len(walks) == pen_herd.APPROACH_TRIES
    assert not paddock.gate_open and paddock.clicks == 0


def test_food_swapped_out_of_hand_mid_lead_is_held_up_again(monkeypatch):
    paddock = Paddock(monkeypatch)
    paddock.add("pig", 103.5, 80.5, speed=1.5)

    def step(_c, x, z, **_k):
        moved = paddock.walk(x + 0.5, z + 0.5)
        paddock.held = TOOL  # Baritone picked a tool for the walk
        return moved

    monkeypatch.setattr(navigation, "goto_xz", step)
    (progress, detail, _b, _a), _record = _tend(paddock)
    assert progress and "led a pig into the pen" in detail


def test_the_lead_is_given_up_when_health_falls(monkeypatch):
    paddock = Paddock(monkeypatch)
    paddock.add("pig", 103.5, 80.5)
    paddock.health = 9.0
    (progress, detail, _b, _a), _record = _tend(paddock)
    assert not progress and "health fell to 9" in detail and not paddock.gate_open


def test_a_lone_penned_animal_gets_a_mate_of_its_own_kind_first(monkeypatch):
    paddock = Paddock(monkeypatch, pack={WHEAT: 16})
    paddock.add("cow", 103.5, 103.5)
    paddock.add("pig", 103.5, 84.5)  # the nearer, more preferred kind
    cow = paddock.add("cow", 103.5, 82.5)
    (progress, detail, before, after), _record = _tend(paddock)
    assert progress and (before, after) == (1, 2) and "led a cow" in detail
    assert cow in [a["id"] for a in paddock.penned("cow")] and not paddock.penned("pig")


def test_lead_food_is_fetched_from_home_when_none_is_carried(monkeypatch):
    paddock = Paddock(monkeypatch, pack={CARROT: 0}, home={CARROT: 40})
    paddock.add("pig", 103.5, 80.5)
    (progress, _detail, _b, _a), _record = _tend(paddock)
    assert progress and paddock.pack[CARROT] == pen_herd.FOOD_CARRY


def test_with_no_food_anywhere_nothing_is_led(monkeypatch):
    paddock = Paddock(monkeypatch, pack={CARROT: 0})
    paddock.add("pig", 103.5, 80.5)
    (progress, detail, _b, _a), _record = _tend(paddock)
    assert not progress and "nothing to lead them with: pig (no carrot)" in detail


SEEDS = "minecraft:wheat_seeds"


def _grass(monkeypatch, paddock, drops):
    """Breaking grass yields ``drops`` seeds; records each gathering call."""
    from baritone_client.common import farming

    calls = []

    def gather(_c, needed, timeout):
        calls.append((needed, timeout))
        paddock.pack[SEEDS] = paddock.pack.get(SEEDS, 0) + drops
        return paddock.pack[SEEDS] >= needed

    monkeypatch.setattr(farming, "_gather_seeds", gather)
    return calls


def test_seeds_missing_from_storage_are_gathered_from_grass_to_lead_a_chicken(monkeypatch):
    paddock = Paddock(monkeypatch, pack={CARROT: 0})
    calls = _grass(monkeypatch, paddock, drops=2)
    chicken = paddock.add("chicken", 103.5, 80.5)
    (progress, detail, _b, _a), _record = _tend(paddock)
    assert progress and "led a chicken" in detail and chicken in [a["id"] for a in paddock.penned("chicken")]
    assert calls == [(1, pen_herd.SEED_GATHER_SECONDS)]


def test_stored_seeds_are_used_before_any_grass_is_broken(monkeypatch):
    paddock = Paddock(monkeypatch, pack={CARROT: 0}, home={SEEDS: 30})
    calls = _grass(monkeypatch, paddock, drops=2)
    paddock.add("chicken", 103.5, 80.5)
    (progress, _detail, _b, _a), _record = _tend(paddock)
    assert progress and calls == [] and paddock.home[SEEDS] == 30 - pen_herd.FOOD_CARRY


def test_grass_that_drops_nothing_still_reports_the_missing_seeds(monkeypatch):
    paddock = Paddock(monkeypatch, pack={CARROT: 0})
    calls = _grass(monkeypatch, paddock, drops=0)
    paddock.add("chicken", 103.5, 80.5)
    (progress, detail, _b, _a), _record = _tend(paddock)
    assert not progress and "nothing to lead them with: chicken (no wheat_seeds)" in detail and calls


def test_grass_is_never_broken_for_carrots_or_wheat(monkeypatch):
    paddock = Paddock(monkeypatch, pack={CARROT: 0})
    calls = _grass(monkeypatch, paddock, drops=2)
    paddock.add("pig", 103.5, 80.5), paddock.add("cow", 104.5, 80.5)
    (progress, detail, _b, _a), _record = _tend(paddock)
    assert not progress and "pig (no carrot)" in detail and "cow (no wheat)" in detail and calls == []


def test_animals_far_from_the_pen_or_on_a_cliff_are_left_wild(monkeypatch):
    paddock = Paddock(monkeypatch)
    paddock.add("pig", 103.5, 103.5 - pen_herd.LURE_RADIUS - 2)
    cliff = paddock.add("pig", 103.5, 85.5)
    paddock.animals[cliff]["pos"][1] += pen_herd.LURE_RISE + 1
    (progress, detail, _b, _a), _record = _tend(paddock)
    assert not progress and f"no wild pig, cow, sheep or chicken within {pen_herd.LURE_RADIUS:.0f} m" in detail


# --- breeding inside --------------------------------------------------------------

def test_two_penned_adults_are_bred_inside_the_shut_pen(monkeypatch):
    paddock = Paddock(monkeypatch)
    first, second = paddock.add("pig", 102.5, 102.5), paddock.add("pig", 104.5, 102.5)
    (progress, detail, before, after), record = _tend(paddock)
    assert progress and (before, after) == (2, 3) and "a pig was born in the pen" in detail
    assert sorted(paddock.fed) == [first, second] and record["herd"]["bred_at"] == {"pig": 10_000.0}
    assert paddock.gate_at_feeding == [False, False]  # shut while the pigs crowd the food
    assert len(paddock.penned("pig")) == 3 and not paddock.gate_open and not _yard(*paddock.me[::2])


def test_bred_parents_rest_before_breeding_again(monkeypatch):
    paddock = Paddock(monkeypatch)
    paddock.add("pig", 102.5, 102.5), paddock.add("pig", 104.5, 102.5)
    recent = {"herd": {"bred_at": {"pig": 10_000.0 - 60}}}
    (progress, detail, _b, _a), _record = _tend(paddock, **recent)
    assert not progress and "resting: pig" in detail and paddock.fed == []
    (progress, _detail, _b, _a), _record = _tend(paddock, now=10_000.0 + pen_herd.BREED_COOLDOWN, **recent)
    assert progress


def test_a_stocked_pen_leads_no_more_animals_and_a_full_one_breeds_no_more(monkeypatch):
    paddock = Paddock(monkeypatch)
    for dx in range(pen_herd.FAMILY_CAP):  # a breeding stock and its young: nothing to cull yet
        paddock.add("pig", 101.5 + dx % 5, 102.5 + dx // 5, baby=dx >= pen_herd.KEEP_ADULTS)
    paddock.add("pig", 103.5, 85.5)
    (progress, detail, _b, _a), _record = _tend(paddock)
    assert not progress and "the pen is full" in detail and paddock.fed == []


# --- culling for meat -------------------------------------------------------------

def _fill(paddock, kind, count, babies=0):
    return [paddock.add(kind, 101.5 + n % 5, 101.5 + (len(paddock.animals) // 5) % 5, baby=n < babies)
            for n in range(count)]


@pytest.fixture
def fights(monkeypatch):
    calls = []

    def fight(client, target_id, **kwargs):
        calls.append((target_id, kwargs, fights.paddock.gate_open))
        return fights.kill and bool(fights.paddock.animals.pop(target_id, None))

    fights.kill = True
    monkeypatch.setattr(combat, "safe_combat", fight)
    return fights, calls


def test_a_full_kind_gives_up_one_adult_inside_the_shut_pen(monkeypatch, fights):
    holder, calls = fights
    paddock = holder.paddock = Paddock(monkeypatch)
    pigs = _fill(paddock, "pig", pen_herd.FAMILY_CAP)
    (progress, detail, before, after), _record = _tend(paddock)
    assert progress and "culled a pig for meat" in detail and (before, after) == (6, 5)
    assert [target for target, _k, _gate in calls] == [pigs[-1]] and calls[0][1]["purpose"] == "pen_cull"
    assert calls[0][2] is False  # nothing wanders out during the fight
    assert paddock.fed == [] and not paddock.gate_open and not _yard(*paddock.me[::2])


def test_culling_stops_at_the_breeding_stock(monkeypatch, fights):
    holder, calls = fights
    paddock = holder.paddock = Paddock(monkeypatch)
    _fill(paddock, "pig", pen_herd.FAMILY_CAP, babies=pen_herd.FAMILY_CAP - pen_herd.KEEP_ADULTS - 1)
    (progress, detail, _b, _a), _record = _tend(paddock)
    assert progress and len([a for a in paddock.penned("pig") if not a["is_baby"]]) == pen_herd.KEEP_ADULTS
    (progress, detail, _b, _a), _record = _tend(paddock)
    assert len(calls) == 1 and "culled" not in detail


def test_a_full_pen_culls_its_biggest_herd(monkeypatch, fights):
    holder, calls = fights
    paddock = holder.paddock = Paddock(monkeypatch, pack={WHEAT: 8})
    _fill(paddock, "sheep", 2)
    cows = _fill(paddock, "cow", pen_herd.FAMILY_CAP - 1)
    _fill(paddock, "pig", pen_herd.PEN_CAP - 2 - len(cows), babies=2)
    (progress, detail, _b, _a), _record = _tend(paddock)
    assert progress and "culled a cow" in detail and calls[0][0] in cows


def test_a_cull_that_kills_nothing_says_so_and_leaves_the_gate_shut(monkeypatch, fights):
    holder, _calls = fights
    holder.kill = False
    paddock = holder.paddock = Paddock(monkeypatch)
    _fill(paddock, "pig", pen_herd.FAMILY_CAP)
    (progress, detail, _b, _a), _record = _tend(paddock)
    assert not progress and "still alive" in detail and not paddock.gate_open


# --- hunts leave the pen alone ----------------------------------------------------

@pytest.fixture
def guarded(monkeypatch):
    paddock = Paddock(monkeypatch, at=(103, 65, 96))
    animal_pen.guard_pen(paddock.client, _state(origin=list(ORIGIN)))
    return paddock


def test_no_hunt_targets_a_penned_animal(guarded):
    penned = guarded.add("pig", 103.5, 101.5)
    in_gate = guarded.add("pig", 103.5, 100.5)
    assert combat.find_entity_by_type(guarded.client, ["pig"], radius=30) is None
    wild = guarded.add("pig", 103.5, 90.5)
    assert combat.find_entity_by_type(guarded.client, ["pig"], radius=30)["id"] == wild
    assert {penned, in_gate}.isdisjoint({wild})


def test_hostiles_inside_the_pen_are_still_fair_game(guarded):
    zombie = guarded.add("pig", 103.5, 102.5)
    guarded.animals[zombie]["type"] = "minecraft:zombie"
    assert combat.find_entity_by_type(guarded.client, ["zombie"], radius=30)["id"] == zombie


def test_the_starvation_search_skips_penned_animals(guarded):
    for dz in range(3):
        guarded.add("pig", 102.5, 101.5 + dz)
    nearby = guarded.dispatch("get_entities", {"radius": 64})["entities"]
    pick = emergency_food.select_target(guarded.client, nearby, current_food=1, elapsed=0.0, timeout=60.0,
                                        renewable_source_callback=None)
    assert pick is None


def test_a_client_with_no_pen_guards_nothing(guarded, monkeypatch):
    pig = guarded.add("pig", 103.5, 101.5)
    animal_pen.guard_pen(guarded.client, _state())
    assert combat.find_entity_by_type(guarded.client, ["pig"], radius=30)["id"] == pig


@pytest.mark.parametrize("kind, x, y, z, kept", [
    ("pig", 101.5, 65.0, 101.5, True),
    ("pig", 103.5, 65.0, 100.5, True),   # standing in the open gate
    ("pig", 103.5, 65.0, 99.5, False),   # just outside it
    ("pig", 103.5, 70.0, 103.5, False),  # far above the yard
    ("piglin", 103.5, 65.0, 103.5, False),
    ("sheep", 106.9, 65.0, 106.9, True),
])
def test_what_counts_as_penned(monkeypatch, kind, x, y, z, kept):
    monkeypatch.setattr(pen_guard, "_PENS", {})
    client = object()
    pen_guard.remember(client, ORIGIN, SIZE)
    entity = {"type": f"minecraft:{kind}", "position": {"x": x, "y": y, "z": z}}
    assert pen_guard.penned(client, entity) is kept


def test_recover_lost_lead_and_close_gate_left_open_by_interruption(monkeypatch):
    yard = Paddock(monkeypatch)
    yard.gate_open = True
    pig = yard.add("pig", 103.5, 70.5)
    steps, records = [], []

    def detour(client, x, z, **kwargs):
        guard = kwargs["route_guard"]
        assert guard(yard.dispatch("get_state"))
        steps.append((x, z))
        if len(steps) == 1:
            yard.me[2] += 16
            assert not guard(yard.dispatch("get_state"))
            return False
        return yard.walk(x + 0.5, z + 0.5)

    monkeypatch.setattr(navigation, "goto_xz", detour)
    monkeypatch.setattr(pen_herd, "emit_diagnostic", lambda e, **kw: records.append((e, kw)))
    (ok, _, before, after), _ = _tend(yard)
    assert ok and (before, after) == (0, 1)
    assert not yard.gate_open and yard.clicks == 3
    assert [a["id"] for a in yard.penned()] == [pig]
    assert records[0][0] == "pen_lead" and records[0][1]["recovery"]
    assert records[-1][0] == "pen_yield" and records[-1][1]["secured"] == 1


def test_gate_failure_cannot_be_counted_as_a_capture(monkeypatch):
    yard = Paddock(monkeypatch)
    yard.add("pig", 103.5, 80.5)
    original = pen_herd.set_gate

    def jammed(c, cell, want_open, **kwargs):
        if not want_open and yard.gate_open:
            return False
        return original(c, cell, want_open, **kwargs)

    monkeypatch.setattr(pen_herd, "set_gate", jammed)
    (ok, detail, _, _), _ = _tend(yard)
    assert not ok and "gate closure unverified" in detail


def test_food_reserve_protected_and_new_calf_recorded(monkeypatch):
    yard = Paddock(monkeypatch, pack={CARROT: 55})
    _fill(yard, "pig", 2)
    (ok, _, _, _), _ = _tend(yard)
    assert not ok and not yard.fed
    yard.pack[CARROT] += 1
    events = []
    monkeypatch.setattr(pen_herd, "emit_diagnostic", lambda e, **kw: events.append(kw))
    (ok, _, _, _), _ = _tend(yard)
    assert ok and events[-1]["offspring"] == 1 and yard.pack[CARROT] == 54


def test_foothill_animals_can_be_seen_but_not_deep_cave_animals(monkeypatch):
    yard = Paddock(monkeypatch)
    hill = yard.add("pig", 50, 80)
    cave = yard.add("pig", 50, 75)
    yard.animals[hill]["pos"][1] += 20
    yard.animals[cave]["pos"][1] -= 20
    _, wild = pen_herd.census(yard.client, ORIGIN, SIZE)
    assert [a["id"] for a in wild["pig"]] == [hill]


@pytest.mark.parametrize("x", [102.5, 104.5])
def test_far_side_lead_skirts_fence_before_gate(monkeypatch, x):
    yard = Paddock(monkeypatch)
    yard.add("pig", x, 124.5)
    targets = []

    def walk(client, x, z, **kwargs):
        targets.append((x, z))
        assert not _yard(x, z)
        return yard.walk(x + .5, z + .5)

    monkeypatch.setattr(navigation, "goto_xz", walk)
    assert _tend(yard)[0][0]
    assert targets and not yard.gate_open


def test_negative_animal_coordinates_are_floored(monkeypatch):
    yard = Paddock(monkeypatch)
    pig = yard.add("pig", -8.2, -2.6)
    targets = []
    monkeypatch.setattr(navigation, "goto", lambda c, x, y, z, **kw: targets.append((x, z)))
    animal = yard.dispatch("get_entities", {"radius": 250})["entities"][0]
    pen_herd.lure(yard.client, ORIGIN, SIZE, GATE, CARROT, animal)
    assert targets == [(-9, -3)]


def test_try_next_adult_when_last_lead_failed(monkeypatch):
    yard = Paddock(monkeypatch)
    nearest = yard.add("pig", 103.5, 80.5, follows=False)
    mate = yard.add("pig", 103.5, 70.5)
    (ok, _, _, _), record = _tend(yard)
    assert not ok and record["herd"]["failed_lead_id"] == nearest
    assert _tend(yard, **record)[0][0]
    assert yard.penned()[0]["id"] == mate


@pytest.mark.parametrize("scouting", [True, False])
def test_only_mate_gets_extended_search_with_or_without_gate_in_view(monkeypatch, scouting):
    yard = Paddock(monkeypatch)
    mate = yard.add("pig", 103.5, -56.5)
    yard.animals[mate]["pos"][1] += 48
    yard.add("cow", 103.5, -52.5)
    yard.add("pig", 103.5, -56.6)
    yard.add("pig", 103.5, -52.5, baby=True)
    for dy in (-17, 49):
        other = yard.add("pig", 103.5, -52.5)
        yard.animals[other]["pos"][1] += dy
    assert not pen_herd.census(yard.client, ORIGIN, SIZE)[1]
    if not scouting:
        yard.add("pig", 102.5, 102.5)
    _, wild = pen_herd.census(yard.client, ORIGIN, SIZE, mate_family="pig" if scouting else None)
    assert list(wild) == ["pig"] and [a["id"] for a in wild["pig"]] == [mate]
    yard.add("pig", 103.5, 102.5)
    yard.add("pig", 104.5, 102.5)
    assert not pen_herd.census(yard.client, ORIGIN, SIZE, mate_family="pig")[1]


@pytest.mark.parametrize("outcome", ["timeout", "defense_abort"])
def test_partial_approach_refreshes_distant_mate_only_after_safe_stop(monkeypatch, outcome):
    yard = Paddock(monkeypatch)
    yard.add("pig", 103.5, -52.5)
    target = yard.dispatch("get_entities", {"radius": 180})["entities"][0]
    calls = []
    goto = navigation.goto

    def partial(client, x, y, z, **kwargs):
        calls.append((x, y, z))
        if len(calls) == 1:
            assert not kwargs["route_guard"]({"health": 8})
            yard.me[2] -= 60
            client._last_navigation_outcome = outcome
            return False
        return goto(client, x, y, z, **kwargs)

    monkeypatch.setattr(navigation, "goto", partial)
    ok, _ = pen_herd.lure(yard.client, ORIGIN, SIZE, GATE, CARROT, target)
    assert ok == (outcome == "timeout")
    if not ok:
        assert len(calls) == 1


def test_distant_mate_gets_extra_leading_steps_from_pen_even_after_scouting(monkeypatch):
    yard = Paddock(monkeypatch)
    yard.me[2] = -52.5
    yard.add("pig", 103.5, -52.5)
    target = yard.dispatch("get_entities", {"radius": 180})["entities"][0]
    calls = []
    walk = navigation.goto_xz

    def slow(client, x, z, **kwargs):
        calls.append(z)
        # The first 60 legs advance only one block across rough ground.
        return walk(client, x, int(yard.me[2] // 1) + 1 if len(calls) <= 60 else z, **kwargs)

    monkeypatch.setattr(navigation, "goto_xz", slow)
    assert pen_herd.lure(yard.client, ORIGIN, SIZE, GATE, CARROT, target)[0]
    assert len(calls) > pen_herd.MAX_LEAD_STEPS

def test_distant_mate_requires_safe_daylight(monkeypatch):
    from baritone_client.automator import pen_scout

    yard = Paddock(monkeypatch)
    yard.add("pig", 103.5, -52.5)
    target = yard.dispatch("get_entities", {"radius": 180})["entities"][0]
    monkeypatch.setattr(pen_scout, "_clear", lambda client: False)
    before = list(yard.me)
    assert not pen_herd.lure(yard.client, ORIGIN, SIZE, GATE, CARROT, target)[0]
    assert before == yard.me
