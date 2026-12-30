"""Daylight yard checks with a lower pen and a dark space under the deck."""

from types import SimpleNamespace

import pytest

from baritone_client.automator import house_upkeep, local_upkeep, yard_light as light
from baritone_client.common.navigation import _verified_navigation_state
from baritone_client.common.tasks import SurvivalRecoveryRequired
from tests.test_path_lighting import live

BOUNDS = (-19, -18, 19, 18, 64)
HERE = (1, 64, 0)
RIM = (2, 64, 0)
PEN = (7, 60, 0)
LOWER = (0, 60, 0)


class Site:
    def __init__(self):
        self.transport = self
        self.state = SimpleNamespace(custom_data={
            "base_location": (-6, 64, 0),
            "structures": {"starter_house": {"bed": (-6, 64, 0), "origin": (-10, 63, -3)}},
            "animal_pen": {"origin": (4, 59, -3)},
            "base_wall": {"ring": list(BOUNDS[:4])},
        })
        self._protected_home_anchor = (-6, 64, 0)
        self.here = HERE
        self.clock = 5000
        self.torches = 6
        self.placed = []
        self.walks = []
        self.dark = {RIM, PEN, LOWER}
        self.blocks = {}
        self.calls = []
        self.events = []
        self.deck = []
        self.loaded = self.appear = True
        self.entities = []

    def dispatch(self, route, params):
        self.calls.append(route)
        player = live(self.here, world_time=self.clock, is_thundering=False, screen="none",
                      path_calculating=False, has_gui=False, is_using_item=False)
        if route == "get_state":
            return player
        if route == "get_combat_snapshot":
            return dict(player=player, entities=self.entities, count=len(self.entities), tick=10,
                        skipped_count=0, snapshot_version=1, radius=12)
        p = tuple(params[k] for k in "xyz")
        if route == "get_block":
            default = "minecraft:polished_andesite" if p[1] in (59, 63) else "minecraft:air"
            return dict(loaded=self.loaded, id=self.blocks.get(p, default), block_light=0 if p in self.dark else 7)
        assert route == "place_block"
        assert params["expected_item"] == params["block"] == light.TORCH
        assert params["support_face"] == "up"
        self.placed.append(p)
        if self.appear:
            self.blocks[p] = light.TORCH
            self.dark.discard(p)
        return {"placed": True}

    def maintain(self):
        return house_upkeep.run_house_upkeep(self, self.state, yard_light=True)


@pytest.fixture
def site(monkeypatch):
    def walk(client, cell, route_guard):
        client.walks.append(cell)
        assert route_guard(_verified_navigation_state(client.dispatch("get_state", {})))
        client.here = PEN
        assert not route_guard(_verified_navigation_state(client.dispatch("get_state", {})))
        client.here = cell
        return True

    s = Site()
    monkeypatch.setattr(light.base_wall, "wall_bounds", lambda state: BOUNDS)
    monkeypatch.setattr(light.wall_debris, "walk", walk)
    monkeypatch.setattr(light.inventory, "count_item", lambda client, item: client.torches)
    monkeypatch.setattr(light.inventory, "select_item", lambda *a, **kw: True)
    monkeypatch.setattr(light, "_inspect_deck", lambda client, state, grade: client.deck.append(grade))
    monkeypatch.setattr(light, "emit_diagnostic", lambda event, **kw: s.events.append((event, kw)))
    return s


def test_audit_lower_layer_without_descending_and_recheck_missing_torch(site):
    assert site.maintain()[0]
    assert site.placed == [RIM] and not site.walks
    kind, row = site.events[-1]
    assert kind == "yard_light"
    assert row["dark"] == 3 and row["pen_dark"] == 2 and row["lower_dark"] == 1
    assert row["first_dark"] == PEN and row["target"] == RIM and row["placed"] == 1
    assert site.deck == [64]
    assert not site.maintain()[0]
    assert site.events[-1][1]["dark"] == 2
    assert site.placed == [RIM] and not site.walks
    del site.blocks[RIM]
    site.dark.add(RIM)
    assert site.maintain()[0]
    assert site.placed == [RIM, RIM]


def test_rolling_checks_cover_every_column_without_rechecking_only_the_grid(site):
    record, seen = {}, set()
    for _ in range(100):
        cells = light._samples(site.state, BOUNDS, 64, record)
        assert len(cells) <= light.BATCH + 14 and LOWER in cells and PEN in cells
        seen.update(p for p in cells if p[1] == 64)
    assert len(seen) == 37 * 35


def test_walk_only_to_confirmed_stand_and_guard_movement(site):
    site.here = (-4, 64, 0)
    assert site.maintain()[0] and site.walks == [HERE] and site.placed == [RIM]


@pytest.mark.parametrize("case", ["night", "ring", "below", "unloaded", "unsupported", "mob", "reserve",
                                  "no_light", "bad_light", "occupied", "ack_only", "approach", "relit"])
def test_unsafe_and_uncertain_cases_fail_closed(site, monkeypatch, case):
    if case == "night":
        site.clock = 13000
    elif case == "ring":
        site.state.custom_data["base_wall"]["ring"][1] += 1
    elif case == "below":
        site.here = PEN
    elif case == "unloaded":
        site.loaded = False
    elif case == "unsupported":
        site.blocks[2, 63, 0] = "minecraft:air"
    elif case == "mob":
        site.entities = [dict(type="minecraft:creeper", id=5, distance=3, position=dict(x=2, y=64, z=0),
                              velocity=dict(x=0, y=0, z=0))]
    elif case == "reserve":
        site.torches = light.MIN_TORCHES
    elif case in ("no_light", "bad_light"):
        dispatch = site.dispatch

        def read(route, params):
            data = dispatch(route, params)
            if route == "get_block":
                if case == "no_light":
                    data.pop("block_light")
                else:
                    data["block_light"] = False
            return data

        monkeypatch.setattr(site, "dispatch", read)
    elif case == "occupied":
        site.blocks[RIM] = "minecraft:wheat"
    elif case == "ack_only":
        site.appear = False
    elif case == "approach":
        site.here = (-4, 64, 0)
        monkeypatch.setattr(light.wall_debris, "walk", lambda *a, **kw: True)
    elif case == "relit":
        def select(*a, **kw):
            site.dark.clear()
            return True

        monkeypatch.setattr(light.inventory, "select_item", select)
    assert not site.maintain()[0]
    assert not site.walks and (case == "ack_only" or not site.placed)
    assert site.events[-1][1]["placed"] == 0
    if case == "reserve":
        assert site.state.custom_data["path_torch_refill"]
    if case in ("below", "ring", "night"):
        assert site.deck == []


def test_survival_abort_propagates(site, monkeypatch):
    def abort(*args):
        raise SurvivalRecoveryRequired("danger")

    monkeypatch.setattr(light, "_measure", abort)
    with pytest.raises(SurvivalRecoveryRequired):
        site.maintain()


def test_shared_home_maintenance_slot_in_progression(site):
    signals = SimpleNamespace(world_time=5000, position=HERE, inventory_observed=True,
                              safe_for_local_work=True, entities_observed=True, nearby_hostiles=0)
    kind = local_upkeep.Kind.HOUSE_UPKEEP

    def choose(available=True):
        return local_upkeep.production_due(site.state, signals, 100, lambda k, t: available and k == kind, None)

    assert choose().target_item == "yard_light" and choose().kind == kind
    assert not choose(False)
    signals.world_time = 18000
    assert not choose()
    signals.world_time = 5000
    signals.nearby_hostiles = 1
    assert not choose()
    signals.nearby_hostiles = 0
    signals.position = PEN
    assert not choose()


def test_a_mob_the_defence_leaves_in_the_cave_below_does_not_stop_the_audit(site):
    from baritone_client.common import standoff

    x, y, z = site.here
    zombie = {"id": 7, "uuid": "z", "type": "minecraft:zombie", "distance": 7.8, "health": 20.0,
              "is_aggressive": True, "position": {"x": x + 6.0, "y": y - 5.0, "z": z + 0.0},
              "velocity": {"x": 0.0, "y": 0.0, "z": 0.0}}
    site.entities = [zombie]
    assert not site.maintain()[0]  # not yet judged by the defence
    site._off_level_watch = ("z", {"x": x, "y": y, "z": z})
    assert standoff.off_level(zombie, {"block_position": {"x": x, "y": y, "z": z}})
    assert site.maintain()[0] and site.placed == [RIM]
