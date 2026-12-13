from types import SimpleNamespace

import pytest

from baritone_client.common import husbandry


def test_breeding_food_maps_animals_to_correct_item():
    assert husbandry.breeding_food_for("minecraft:cow") == "minecraft:wheat"
    assert husbandry.breeding_food_for("minecraft:sheep") == "minecraft:wheat"
    assert husbandry.breeding_food_for("minecraft:pig") == "minecraft:carrot"
    assert husbandry.breeding_food_for("minecraft:chicken") == "minecraft:wheat_seeds"
    assert husbandry.breeding_food_for("minecraft:zombie") is None


def _cow(entity_id, x=-320, y=72, z=-202, baby=False):
    return {
        "id": entity_id,
        "type": "minecraft:cow",
        "is_baby": baby,
        "position": {"x": x, "y": y, "z": z},
        "distance": 2.0,
    }


def test_feed_animal_selects_food_and_interacts_by_entity_id(monkeypatch):
    calls = []
    wheat = {"count": 3}

    class Transport:
        def dispatch(self, route, payload=None):
            calls.append((route, payload))
            if route == "entity_interact":
                wheat["count"] -= 1
                return {"accepted": True}
            return {}

    client = SimpleNamespace(transport=Transport())
    monkeypatch.setattr(husbandry, "select_item", lambda *_a, **_k: True)
    # count_item returns current wheat, and drops after entity interaction.
    def count_item(_client, item):
        return wheat["count"] if item == "minecraft:wheat" else 0
    monkeypatch.setattr(husbandry, "count_item", count_item)
    monkeypatch.setattr(husbandry.time, "sleep", lambda _s: None)

    assert husbandry.feed_animal(client, _cow(1), "minecraft:wheat") is True
    assert calls == [
        (
            "entity_interact",
            {"action": "feed", "entity_id": 1, "max_distance": 6.0},
        )
    ]


def test_feed_animal_falls_back_only_for_old_bridge(monkeypatch):
    calls = []
    wheat = {"count": 3}

    class Transport:
        def dispatch(self, route, payload=None):
            calls.append((route, payload))
            if route == "entity_interact":
                raise RuntimeError("Unknown interaction action: feed")
            if route == "use_item":
                wheat["count"] -= 1
            return {}

    client = SimpleNamespace(transport=Transport())
    monkeypatch.setattr(husbandry, "select_item", lambda *_a, **_k: True)
    monkeypatch.setattr(
        husbandry,
        "count_item",
        lambda _client, item: wheat["count"] if item == "minecraft:wheat" else 0,
    )
    monkeypatch.setattr(husbandry.time, "sleep", lambda _s: None)

    assert husbandry.feed_animal(client, _cow(2), "minecraft:wheat") is True
    assert [route for route, _ in calls] == ["entity_interact", "look_at", "use_item"]


def test_feed_animal_fails_without_food(monkeypatch):
    client = SimpleNamespace(transport=SimpleNamespace(dispatch=lambda *_a, **_k: {}))
    monkeypatch.setattr(husbandry, "count_item", lambda *_a: 0)
    assert husbandry.feed_animal(client, _cow(1), "minecraft:wheat") is False


class Pasture:
    """Animals on a field; feeding works only within reach, as on a real server."""

    def __init__(self, animals, player=(0.0, 72.0, 0.0), food=8, calf=True, refuse=(), stuck=False, calf_after=0.0):
        self.stuck = stuck
        self.calf_after = calf_after
        self.clock = {"t": 0.0}
        self.calf_at = None
        self.animals = {a["id"]: dict(a) for a in animals}
        self.player = player
        self.food = food
        self.calf = calf
        self.refuse = set(refuse)
        self.fed = []
        self.walks = []
        self.feed_reach = []

    def entities(self, *_a, **_k):
        if self.calf_at is not None and self.clock["t"] >= self.calf_at:
            self.animals[99] = _cow(99, baby=True)
        out = []
        for animal in self.animals.values():
            pos = animal["position"]
            here = dict(animal)
            here["distance"] = husbandry._distance(self.player, (pos["x"], pos["y"], pos["z"]))
            out.append(here)
        return out

    def goto(self, _client, x, y, z, **_k):
        self.walks.append((x, y, z))
        if not self.stuck:
            self.player = (x + 1.0, y, z)
        return not self.stuck

    def feed(self, _client, animal, food, max_distance=6.0):
        self.feed_reach.append(max_distance)
        pos = animal["position"]
        if husbandry._distance(self.player, (pos["x"], pos["y"], pos["z"])) > 3.0 or animal["id"] in self.refuse:
            return False
        self.fed.append(animal["id"])
        self.food -= 1
        if self.calf and len(self.fed) == 2:
            self.calf_at = self.clock["t"] + self.calf_after  # the parents walk together first
        return True


def _pasture(monkeypatch, *animals, **kwargs):
    field = Pasture(animals, **kwargs)
    monkeypatch.setattr(husbandry, "get_nearby_entities", field.entities)
    monkeypatch.setattr(husbandry, "goto", field.goto)
    monkeypatch.setattr(husbandry, "feed_animal", field.feed)
    monkeypatch.setattr(husbandry, "count_item", lambda _c, _i: field.food)
    monkeypatch.setattr(husbandry.time, "sleep", lambda _s: None)
    clock = field.clock

    def monotonic():
        clock["t"] += 0.5
        return clock["t"]

    monkeypatch.setattr(husbandry.time, "monotonic", monotonic)
    return field


CLIENT = SimpleNamespace(transport=SimpleNamespace(dispatch=lambda *_a, **_k: {}))


def test_breeding_walks_to_each_parent_and_feeds_within_reach(monkeypatch):
    """Live A1 2026-09-27..11-26: fed from up to 16 m away; no calf in 12+ tries."""
    field = _pasture(monkeypatch, _cow(1, x=10, y=72, z=0), _cow(2, x=16, y=72, z=1))
    assert husbandry.breed_nearby(CLIENT, "cow", radius=16) == (True, "a cow calf was born")
    assert field.walks == [(10, 72, 0), (16, 72, 1)]
    assert field.fed == [1, 2] and set(field.feed_reach) == {husbandry.FEED_REACH}


def test_breeding_waits_for_parents_to_walk_together(monkeypatch):
    """A 4 s wait gave up before wild parents met; love mode lasts 30 s."""
    _pasture(monkeypatch, _cow(1, x=1, y=72, z=0), _cow(2, x=1, y=72, z=1), calf_after=12.0)
    assert husbandry.breed_nearby(CLIENT, "cow") == (True, "a cow calf was born")


def test_a_parent_already_in_reach_is_fed_without_walking(monkeypatch):
    field = _pasture(monkeypatch, _cow(1, x=1, y=72, z=0), _cow(2, x=1, y=72, z=3), player=(0.0, 72.0, 0.0))
    assert husbandry.breed_nearby(CLIENT, "cow")[0]
    assert field.walks == [(1, 72, 3)], "only the second, 3.2 m away, needed a step"


def test_breeding_picks_the_two_closest_adults_and_skips_babies(monkeypatch):
    field = _pasture(monkeypatch, _cow(1, x=-30, y=72, z=0), _cow(2, x=6, y=72, z=0),
                     _cow(3, x=8, y=72, z=0), _cow(4, x=7, y=72, z=0, baby=True))
    assert husbandry.breed_nearby(CLIENT, "cow", radius=32)[0]
    assert field.fed == [2, 3]


@pytest.mark.parametrize("animals, kwargs, reason", [
    ([_cow(1)], {}, "only 1 adult cow within 8 m"),
    ([_cow(1), _cow(2, x=-300)], {}, "the closest two adult cow are 20 m apart"),
    ([_cow(1), _cow(2)], {"food": 1}, "carrying 1 wheat, need 2"),
    ([_cow(1), _cow(2, x=-321)], {"refuse": {1}}, "could not feed cow 1 of 2: the food was not taken"),
    ([_cow(1, x=-310), _cow(2, x=-309)], {"stuck": True}, "could not feed cow 1 of 2: could not get within reach"),
    ([_cow(1), _cow(2, x=-321)], {"calf": False}, "both cow were fed but no calf appeared within 30 s"),
])
def test_a_failed_breeding_says_why(monkeypatch, animals, kwargs, reason):
    _pasture(monkeypatch, *animals, player=(-320.0, 72.0, -202.0), **kwargs)
    bred, why = husbandry.breed_nearby(CLIENT, "cow", radius=8 if len(animals) == 1 else 32)
    assert not bred and why.startswith(reason)


def test_a_parent_that_wanders_off_is_reported(monkeypatch):
    field = _pasture(monkeypatch, _cow(1, x=4, y=72, z=0), _cow(2, x=6, y=72, z=0))
    original = field.goto

    def goto(client, x, y, z, **k):
        field.animals.pop(1, None)  # it walked out of range while we approached
        return original(client, x, y, z, **k)

    monkeypatch.setattr(husbandry, "goto", goto)
    assert husbandry.breed_nearby(CLIENT, "cow", radius=16) == (
        False, "could not feed cow 1 of 2: it wandered out of range")


def test_breed_pair_keeps_its_boolean_contract(monkeypatch):
    _pasture(monkeypatch, _cow(1, x=1, y=72, z=0), _cow(2, x=2, y=72, z=0))
    assert husbandry.breed_pair(CLIENT, "cow") is True
    _pasture(monkeypatch, _cow(1))
    assert husbandry.breed_pair(CLIENT, "cow") is False


def test_breed_herd_travels_to_location_then_breeds(monkeypatch):
    client = SimpleNamespace(transport=SimpleNamespace(dispatch=lambda *_a, **_k: {}))
    went = []
    monkeypatch.setattr(
        husbandry, "goto",
        lambda _c, x, y, z, **_k: went.append((x, y, z)) or True,
    )
    # herd grows 2 -> 4 across two successful breeds, then stops.
    counts = iter([2, 3, 4, 4])
    monkeypatch.setattr(husbandry, "count_herd", lambda *_a, **_k: next(counts, 4))
    bred = {"n": 0}
    def breed_pair(_c, _t, **_k):
        bred["n"] += 1
        return bred["n"] <= 2
    monkeypatch.setattr(husbandry, "breed_pair", breed_pair)

    assert husbandry.breed_herd(client, (-320, 72, -202), "cow", target_size=6) is True
    assert went == [(-320, 72, -202)]


def test_breed_herd_fails_if_cannot_reach(monkeypatch):
    client = SimpleNamespace(transport=SimpleNamespace(dispatch=lambda *_a, **_k: {}))
    monkeypatch.setattr(husbandry, "goto", lambda *_a, **_k: False)
    monkeypatch.setattr(
        husbandry, "breed_pair",
        lambda *_a, **_k: (_ for _ in ()).throw(
            AssertionError("must not breed if the herd was never reached")
        ),
    )
    assert husbandry.breed_herd(client, (-320, 72, -202), "cow") is False


def test_discover_herd_returns_verified_observed_centroid(monkeypatch):
    class Transport:
        def dispatch(self, route, _payload):
            if route == "get_state":
                return {"block_position": {"x": 0, "y": 64, "z": 0}}
            return {}

    client = SimpleNamespace(transport=Transport())
    monkeypatch.setattr(
        husbandry,
        "_animals_of_type",
        lambda *_a, **_k: [
            {"position": {"x": 10, "y": 65, "z": 20}},
            {"position": {"x": 12, "y": 65, "z": 22}},
        ],
    )
    went = []
    monkeypatch.setattr(
        husbandry,
        "goto",
        lambda _c, x, y, z, **_k: went.append((x, y, z)) or True,
    )
    monkeypatch.setattr(husbandry, "count_herd", lambda *_a, **_k: 2)

    assert husbandry.discover_herd(client, "cow") == (11, 65, 21)
    assert went == [(11, 65, 21)]


def test_discover_herd_stops_pathing_without_displacement(monkeypatch):
    calls = []

    class Transport:
        def dispatch(self, route, payload):
            calls.append((route, payload))
            if route == "get_state":
                return {
                    "block_position": {"x": 0, "y": 64, "z": 0},
                    "is_pathing": True,
                }
            return {}

    clock = iter([0.0, 0.0, 0.0, 0.0, 4.0, 4.0])
    monkeypatch.setattr(husbandry.time, "monotonic", lambda: next(clock, 4.0))
    monkeypatch.setattr(husbandry.time, "sleep", lambda _seconds: None)
    monkeypatch.setattr(husbandry, "_animals_of_type", lambda *_a, **_k: [])

    client = SimpleNamespace(transport=Transport())
    assert husbandry.discover_herd(
        client,
        "cow",
        timeout=30.0,
        stall_timeout=3.0,
    ) is None
    assert ("explore", {"x": 0, "z": 0}) in calls
    assert ("cancel", {}) in calls
    assert ("chat", {"message": "#stop"}) in calls


def test_visit_known_herd_returns_true_immediately_if_already_satisfied(monkeypatch):
    """If required_loot is already banked, must not travel anywhere."""
    client = SimpleNamespace(transport=SimpleNamespace(dispatch=lambda *_a, **_k: {}))
    monkeypatch.setattr(husbandry, "count_item", lambda _c, item: 46 if item == "minecraft:leather" else 0)
    monkeypatch.setattr(
        husbandry, "goto",
        lambda *_a, **_k: (_ for _ in ()).throw(
            AssertionError("must not travel when loot is already satisfied")
        ),
    )
    assert husbandry.visit_known_herd_for_loot(
        client, {"minecraft:leather": 5}, "cow"
    ) is True


def test_visit_known_herd_verifies_preserved_breeding_pair(monkeypatch):
    client = SimpleNamespace(transport=SimpleNamespace(dispatch=lambda *_a, **_k: {}))
    monkeypatch.setattr(husbandry, "count_item", lambda *_a, **_k: 16)
    went = []
    monkeypatch.setattr(
        husbandry,
        "goto",
        lambda _c, x, y, z, **_k: went.append((x, y, z)) or True,
    )
    monkeypatch.setattr(husbandry, "breed_pair", lambda *_a, **_k: True)
    monkeypatch.setattr(husbandry, "count_herd", lambda *_a, **_k: 2)

    assert husbandry.visit_known_herd_for_loot(
        client,
        {"minecraft:beef": 16},
        "cow",
        preserve_breeding_pair=True,
    ) is True
    assert went == [(-320, 72, -202), (-320, 72, -202)]


def test_visit_known_herd_rejects_nonrenewable_survivors(monkeypatch):
    client = SimpleNamespace(transport=SimpleNamespace(dispatch=lambda *_a, **_k: {}))
    monkeypatch.setattr(husbandry, "count_item", lambda *_a, **_k: 16)
    monkeypatch.setattr(husbandry, "goto", lambda *_a, **_k: True)
    monkeypatch.setattr(husbandry, "breed_pair", lambda *_a, **_k: False)
    monkeypatch.setattr(husbandry, "count_herd", lambda *_a, **_k: 1)

    assert husbandry.visit_known_herd_for_loot(
        client,
        {"minecraft:beef": 16},
        "cow",
        preserve_breeding_pair=True,
    ) is False


def test_visit_known_herd_fails_for_unknown_animal_type():
    client = SimpleNamespace(transport=SimpleNamespace(dispatch=lambda *_a, **_k: {}))
    assert husbandry.visit_known_herd_for_loot(
        client, {"minecraft:leather": 5}, "penguin"
    ) is False


def test_visit_known_herd_travels_breeds_then_hunts(monkeypatch):
    """The known-herd fallback must travel to the operator-provided waypoint,
    attempt to breed the herd (best-effort), then hunt for the absolute
    deficit (target minus what's already carried)."""
    client = SimpleNamespace(transport=SimpleNamespace(dispatch=lambda *_a, **_k: {}))
    leather = {"n": 2}
    monkeypatch.setattr(husbandry, "count_item", lambda _c, item: leather["n"] if item == "minecraft:leather" else 0)

    went = []
    monkeypatch.setattr(husbandry, "goto", lambda _c, x, y, z, **_k: went.append((x, y, z)) or True)

    bred = []
    monkeypatch.setattr(husbandry, "breed_pair", lambda *_a, **_k: bred.append(True) or True)

    hunted = []
    def fake_hunt_mobs(_client, mob_types, required_loot, **_kwargs):
        hunted.append((tuple(mob_types), dict(required_loot)))
        leather["n"] += required_loot["minecraft:leather"]
        return SimpleNamespace(success=True)
    monkeypatch.setattr(husbandry, "hunt_mobs", fake_hunt_mobs)

    # Have 2, need 5 total -> hunt_mobs should be asked for the 3-item deficit.
    assert husbandry.visit_known_herd_for_loot(
        client, {"minecraft:leather": 5}, "cow"
    ) is True
    assert went == [(-320, 72, -202)]
    assert bred == [True]
    assert hunted == [(("cow",), {"minecraft:leather": 3})]


def test_visit_known_herd_fails_if_cannot_reach(monkeypatch):
    client = SimpleNamespace(transport=SimpleNamespace(dispatch=lambda *_a, **_k: {}))
    monkeypatch.setattr(husbandry, "count_item", lambda *_a: 0)
    monkeypatch.setattr(husbandry, "goto", lambda *_a, **_k: False)
    monkeypatch.setattr(
        husbandry, "breed_pair",
        lambda *_a, **_k: (_ for _ in ()).throw(
            AssertionError("must not breed if the herd was never reached")
        ),
    )
    assert husbandry.visit_known_herd_for_loot(
        client, {"minecraft:leather": 5}, "cow"
    ) is False


def test_visit_known_herd_returns_true_when_breeding_alone_satisfies_loot(monkeypatch):
    """If the required loot resolves during travel/breeding (e.g. another
    system already banked it), hunting must be skipped entirely."""
    client = SimpleNamespace(transport=SimpleNamespace(dispatch=lambda *_a, **_k: {}))
    monkeypatch.setattr(husbandry, "goto", lambda *_a, **_k: True)

    def breed_and_satisfy(*_a, **_k):
        counts["n"] = 10
        return True
    counts = {"n": 0}
    monkeypatch.setattr(husbandry, "count_item", lambda _c, _item: counts["n"])
    monkeypatch.setattr(husbandry, "breed_pair", breed_and_satisfy)
    monkeypatch.setattr(
        husbandry, "hunt_mobs",
        lambda *_a, **_k: (_ for _ in ()).throw(
            AssertionError("must not hunt once loot is already satisfied")
        ),
    )

    assert husbandry.visit_known_herd_for_loot(
        client, {"minecraft:leather": 5}, "cow"
    ) is True
