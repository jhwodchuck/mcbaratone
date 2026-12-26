"""Offline bridge model checks support, hand, position and postconditions."""
from types import SimpleNamespace

import pytest

from baritone_client.common import pearl_shelter as shelter
from baritone_client.common.tasks import PlayerDeathDetected

CENTER = (0, 64, 0)
STONE = "minecraft:cobblestone"


def coords(p):
    return dict(zip("xyz", p))


class World:
    def __init__(self):
        self.transport = self
        self.state = SimpleNamespace(custom_data={})
        self.pos = CENTER
        self.blocks = {(x, 63, z): "minecraft:grass_block" for x in range(-3, 3) for z in range(-2, 3)}
        self.settings = {"allowPlace": "true", "allowBreak": "true"}
        self.placed = []
        self.trimmed = []
        self.reject = None
        self.loaded = True
        self.entities = []

    def dispatch(self, route, params):
        player = dict(world_time=1000, is_raining=False, is_thundering=False, block_position=coords(self.pos), dimension="minecraft:overworld",
                      food_level=20, screen="none", on_fire=False, eyes_in_water=False,
                      has_gui=False, is_using_item=False, path_calculating=False,
                      game_mode="survival", is_on_ground=True, health=20, is_dead=False,
                      position=coords(self.pos), velocity=coords((0, 0, 0)), is_pathing=False, fall_distance=0)
        if route == "get_state":
            return player
        if route == "get_combat_snapshot":
            return dict(radius=12, player=player, entities=self.entities, count=len(self.entities), skipped_count=0,
                        tick=20, snapshot_version=1)
        if route == "settings":
            if "set" in params:
                self.settings[params["set"]] = params["value"]
                return {"status": "requested"}
            return {"key": params["get"], "value": self.settings[params["get"]]}
        if route == "get_view":
            return {"voxels": [dict(coords(p), id=b) for p, b in self.blocks.items()]}
        p = x, y, z = tuple(params[k] for k in "xyz")
        if route == "get_block":
            return {"loaded": self.loaded, "id": self.blocks.get(p, "minecraft:air")}
        if route == "attack_block":
            assert self.blocks[p] in ("minecraft:short_grass", "minecraft:leaf_litter")
            self.trimmed.append(p)
            del self.blocks[p]
            return {}
        assert route == "place_block"
        assert self.settings == {"allowPlace": "false", "allowBreak": "false"}
        assert params["expected_item"] == params["block"] == STONE
        assert p not in self.blocks
        face = params["support_face"]
        if face == "up":
            assert y < self.pos[1] + 1.62
            assert (x, y - 1, z) in self.blocks
        else:
            assert face in ("south", "east")
            assert (x - int(face == "east"), y, z - int(face == "south")) in self.blocks
            assert self.pos == (x, y - 2, z)
        if self.reject != len(self.placed):
            self.placed.append(p)
            self.blocks[p] = STONE
        return {"accepted": True}


@pytest.fixture
def world(monkeypatch):
    def goto(client, *point, **kwargs):
        assert point not in client.blocks
        assert (point[0], point[1] - 1, point[2]) in client.blocks
        client.pos = point
        return True

    monkeypatch.setattr(shelter.navigation, "goto", goto)
    monkeypatch.setattr(shelter.inventory, "get_inventory", lambda c: {STONE: 29 - len(c.placed)})
    monkeypatch.setattr(shelter.inventory, "select_item", lambda *a, **kw: True)
    return World()


@pytest.mark.parametrize("hazard", ["menu", "enemy", "using", "calculating", "after_selection"])
def test_place_checks_safety_before_and_after_selection(world, monkeypatch, hazard):
    dispatch = world.dispatch
    selected = []

    def observe(route, params):
        frame = dispatch(route, params)
        if route == "get_combat_snapshot":
            if hazard == "enemy":
                mob = dict(type="minecraft:zombie", id=1, distance=1, position=coords((1, 64, 0)),
                           velocity=coords((0, 0, 0)))
                frame.update(entities=[mob], count=1)
            if hazard == "menu" or selected:
                frame["player"].update(screen="ContainerScreen", has_gui=True)
            if hazard == "using":
                frame["player"]["is_using_item"] = True
            if hazard == "calculating":
                frame["player"]["path_calculating"] = True
        return frame

    def select(client, item, **kwargs):
        selected.append(item)
        return True

    monkeypatch.setattr(world, "dispatch", observe)
    monkeypatch.setattr(shelter.inventory, "select_item", select)
    assert not shelter._place(world, (1, 64, 0), "up", CENTER, STONE)
    assert selected == ([STONE] if hazard == "after_selection" else [])
    assert not world.placed


def test_build_verify_reuse_and_repair(world):
    assert shelter.prepare(world, world.state, CENTER) == CENTER
    assert len(world.placed) == 29
    assert shelter.saved_center(world.state) == CENTER
    assert shelter.covered(world, CENTER)
    assert world.settings == {"allowPlace": "true", "allowBreak": "true"}
    assert shelter.prepare(world, world.state, CENTER) == CENTER
    assert len(world.placed) == 29
    del world.blocks[world.placed.pop()]
    assert not shelter.covered(world, CENTER)
    assert shelter.prepare(world, world.state, CENTER) == CENTER
    assert len(world.placed) == 29
    world.pos = (1, 64, 0)
    assert not shelter.covered(world, CENTER)


def test_partial_build_resumes_from_physical_evidence(world):
    world.reject = 10
    assert shelter.prepare(world, world.state, CENTER) is None
    assert len(world.placed) == 10
    assert not world.state.custom_data["pearl_shelter"]["complete"]
    assert world.settings["allowBreak"] == "true"
    world.reject = None
    assert shelter.prepare(world, world.state, CENTER) == CENTER
    assert len(world.placed) == 29


@pytest.mark.parametrize("failure", ["water", "chest", "pit", "player", "home", "unloaded", "inventory"])
def test_aborts_without_mutation(world, failure, monkeypatch):
    if failure == "water":
        world.blocks[CENTER] = "minecraft:water"
    elif failure == "chest":
        world.blocks[(0, 66, 0)] = "minecraft:chest"
    elif failure == "pit":
        del world.blocks[(0, 63, 0)]
    elif failure == "player":
        world.entities = [dict(type="minecraft:player", id=1, distance=1, position=coords((1, 64, 0)),
                               velocity=coords((0, 0, 0)))]
    elif failure == "home":
        world.state.custom_data["base_location"] = list(CENTER)
    elif failure == "unloaded":
        world.loaded = False
    elif failure == "inventory":
        monkeypatch.setattr(shelter.inventory, "get_inventory", lambda c: {STONE: 28})
    assert shelter.prepare(world, world.state, CENTER) is None
    assert not world.placed


def test_natural_cover_and_observation_failure(world, monkeypatch):
    for x, y, z in shelter._square(CENTER):
        world.blocks[x, y + 2, z] = "minecraft:stone"
    assert shelter.prepare(world, world.state, CENTER) == CENTER
    assert not world.placed
    world.blocks[(0, 65, 0)] = "minecraft:stone"
    assert not shelter.covered(world, CENTER)

    def death(*a):
        raise PlayerDeathDetected()

    monkeypatch.setattr(world, "dispatch", death)
    with pytest.raises(PlayerDeathDetected):
        shelter.covered(world, CENTER)
    with pytest.raises(PlayerDeathDetected):
        shelter.prepare(world, world.state, CENTER)


@pytest.mark.parametrize("cover", ["minecraft:short_grass", "minecraft:leaf_litter"])
def test_ground_cover_on_flat_natural_site_only(world, cover):
    targets = [(2, 64, 2), (-3, 64, -2), (-3, 64, -1)]
    for p in targets:
        world.blocks[p] = cover
    assert shelter.prepare(world, world.state, CENTER) == CENTER
    assert set(world.trimmed) == set(targets)
    assert len(world.placed) == 29


@pytest.mark.parametrize("hazard", ["changed", "flower", "soil", "danger", "no_break"])
def test_trim_refuses_unverified_site_or_change(world, hazard, monkeypatch):
    p = (2, 64, 2)
    world.blocks[p] = "minecraft:short_grass"
    if hazard == "soil":
        world.blocks[(0, 63, 1)] = "minecraft:farmland"
    if hazard == "flower":
        world.blocks[(0, 64, 1)] = "minecraft:poppy"
    dispatch = world.dispatch

    def observe(route, params):
        if hazard == "changed" and route == "get_block":
            world.blocks[p] = "minecraft:chest"
        if hazard == "danger" and route == "get_combat_snapshot":
            world.entities = [{}]
        if hazard == "no_break" and route == "attack_block":
            return {"accepted": True}
        return dispatch(route, params)

    monkeypatch.setattr(world, "dispatch", observe)
    assert shelter.prepare(world, world.state, CENTER) is None
    assert not world.trimmed and not world.placed


def test_mixed_polished_ground_and_short_grass_form_usable_shelter(world):
    world.blocks[(-1, 63, 0)] = "minecraft:polished_andesite"
    world.blocks[(1, 63, 0)] = "minecraft:dirt"
    world.blocks[(2, 64, 2)] = "minecraft:short_grass"
    assert shelter.prepare(world, world.state, CENTER) == CENTER
    assert shelter.covered(world, CENTER)
    assert world.trimmed == [(2, 64, 2)]
    assert world._pearl_build_progress == 30
    assert world._pearl_build_stop == "built"
    assert world.blocks[(-1, 63, 0)] == "minecraft:polished_andesite"


def test_candidate_choice_avoids_obstacle_without_destroying_it(world):
    # Extend the surveyed pad to leave an alternate complete footprint.
    world.blocks.update({(x, 63, z): "minecraft:grass_block"
                         for x in range(-6, 6) for z in range(-5, 6)})
    obstacle = (2, 64, 2)
    world.blocks[obstacle] = "minecraft:chest"
    chosen = shelter.prepare(world, world.state, CENTER)
    assert chosen is not None and chosen != CENTER
    assert shelter.covered(world, chosen)
    assert world.blocks[obstacle] == "minecraft:chest"
    assert not world.trimmed


@pytest.mark.parametrize("cell,reason", [
    ((0, 63, 0), "unsupported_floor"),
    ((0, 64, 0), "feet_obstructed"),
    ((0, 65, 0), "head_obstructed"),
    ((-3, 66, -1), "scaffold_head_obstructed"),
    ((0, 66, 0), "build_cell_occupied"),
])
def test_physical_rejection_reports_exact_obstruction(world, cell, reason):
    world.blocks[cell] = "minecraft:chest"
    problem = shelter._layout_problem(world.blocks, CENTER, False)
    assert problem == dict(reason=reason, cell=cell, block="minecraft:chest")
    assert not world.placed


def test_no_clear_site_and_partial_build_expose_actionable_progress(world, monkeypatch):
    events = []
    monkeypatch.setattr(shelter, "emit_diagnostic", lambda event, **fields: events.append((event, fields)))
    world.blocks[(0, 65, 0)] = "minecraft:stone"
    assert shelter.prepare(world, world.state, CENTER) is None
    event, evidence = events[-1]
    assert event == "pearl_shelter" and evidence["reason"] == "no_clear_site"
    assert evidence["rejections"]["head_obstructed"] > 0
    assert evidence["first_rejection"]["cell"] == (0, 65, 0)
    assert world._pearl_build_progress == 0 and world._pearl_build_stop == "no_clear_site"
    del world.blocks[(0, 65, 0)]
    world.reject = 10
    assert shelter.prepare(world, world.state, CENTER) is None
    assert world._pearl_build_progress == 10 and world._pearl_build_stop == "placement_unverified"
    assert any(row.get("reason") == "placement_postcondition_missing" for _, row in events)
    assert events[-1][1]["stage"] == "place" and "target" in events[-1][1]


def test_resume_checks_actual_scaffold_headroom(world):
    world.reject = 3
    assert shelter.prepare(world, world.state, CENTER) is None
    world.blocks[(-3, 66, -1)] = "minecraft:stone"
    previous = list(world.placed)
    assert shelter.prepare(world, world.state, CENTER) is None
    assert world.placed == previous


def test_delayed_grass_clear_observed_without_repeating_swing(world, monkeypatch):
    grass = (1, 64, 1)
    world.blocks[grass] = "minecraft:short_grass"
    reads = []
    dispatch = world.dispatch

    def delayed(route, params):
        if route == "get_block" and params == coords(grass) and world.trimmed and len(reads) < 5:
            reads.append(params)
            return {"loaded": True, "id": "minecraft:short_grass"}
        return dispatch(route, params)

    monkeypatch.setattr(world, "dispatch", delayed)
    monkeypatch.setattr(shelter.time, "sleep", lambda *_: None)
    assert shelter.prepare(world, world.state, CENTER) == CENTER
    assert len(reads) == 5 and world.trimmed == [grass]


def test_trim_from_nearby_safe_stand_without_walking_into_grass(world, monkeypatch):
    world.pos = (1, 64, 1)
    world.blocks[CENTER] = "minecraft:short_grass"
    monkeypatch.setattr(shelter.navigation, "goto", lambda *a, **kw: pytest.fail("unnecessary walk"))
    assert shelter._trim(world, CENTER, CENTER)
    assert world.trimmed == [CENTER]


@pytest.mark.parametrize("change", [
    {"world_time": 12000}, {"world_time": None}, {"is_raining": True},
    {"is_thundering": True}, {"is_raining": None}, {"dimension": "minecraft:the_nether"},
])
def test_build_window_fails_closed(change):
    live = dict(world_time=6000, is_raining=False, is_thundering=False, dimension="minecraft:overworld")
    assert not shelter.build_window({**live, **change})


def test_dusk_pauses_partial_roof_and_daylight_resumes(world, monkeypatch):
    dispatch = world.dispatch

    def changing(route, params):
        response = dispatch(route, params)
        if route == "get_state" and world.placed:
            response["world_time"] = 12000
        return response

    monkeypatch.setattr(world, "dispatch", changing)
    assert shelter.prepare(world, world.state, CENTER) is None
    assert world._pearl_build_stop == "await_daylight"
    assert len(world.placed) == 1
    assert world.state.custom_data["pearl_shelter"]["complete"] is False
    monkeypatch.setattr(world, "dispatch", dispatch)
    assert shelter.prepare(world, world.state, CENTER) == CENTER
    assert len(world.placed) == 29
    monkeypatch.setattr(world, "dispatch", changing)
    assert shelter.prepare(world, world.state, CENTER) == CENTER
    assert len(world.placed) == 29


def test_storm_during_selection_is_a_pause_not_a_bad_site(world, monkeypatch):
    dispatch = world.dispatch
    selected = []

    def observe(route, params):
        response = dispatch(route, params)
        if route == "get_state" and selected:
            response["is_thundering"] = True
        return response

    monkeypatch.setattr(world, "dispatch", observe)
    monkeypatch.setattr(shelter.inventory, "select_item", lambda *a, **k: selected.append(True) or True)
    assert shelter.prepare(world, world.state, CENTER) is None
    assert selected and not world.placed and world._pearl_build_stop == "await_daylight"


def test_damaged_roof_cannot_be_revisited_as_complete_at_night(world, monkeypatch):
    assert shelter.prepare(world, world.state, CENTER) == CENTER
    del world.blocks[(0, 66, 0)]
    dispatch = world.dispatch
    monkeypatch.setattr(world, "dispatch", lambda route, params: (
        dict(dispatch(route, params), world_time=16000) if route == "get_state" else dispatch(route, params)))
    assert shelter.prepare(world, world.state, CENTER) is None
    assert world._pearl_build_stop == "await_daylight"
    assert world.state.custom_data["pearl_shelter"]["complete"] is False
    assert len(world.placed) == 29


@pytest.mark.parametrize("conflict", ["controls_busy", "path_calculating", "using_item"])
def test_short_control_conflict_resumes_partial_roof_once(world, monkeypatch, conflict):
    from contextlib import nullcontext

    events, locks, clicks, selected = [], [], [], []
    dispatch = world.dispatch

    def lock(*args, **kwargs):
        if len(world.placed) == 11:
            locks.append(True)
        return nullcontext(conflict != "controls_busy" or len(locks) != 1)

    def observe(route, params):
        if route == "place_block":
            clicks.append(tuple(params[k] for k in "xyz"))
        result = dispatch(route, params)
        if route == "get_combat_snapshot" and len(locks) == 1:
            result["player"]["is_using_item" if conflict == "using_item" else conflict] = True
        return result

    monkeypatch.setattr(shelter, "exclusive_combat_action", lock)
    monkeypatch.setattr(shelter, "emit_diagnostic", lambda event, **kw: events.append(kw))
    monkeypatch.setattr(shelter.inventory, "select_item", lambda c, item, **kw: selected.append(item) or True)
    monkeypatch.setattr(world, "dispatch", observe)
    assert shelter.prepare(world, world.state, CENTER) == CENTER
    assert len(locks) == 2 and len(selected) == len(clicks) == len(set(clicks)) == 29
    assert events[0]["reason"] == "placement_wait" and events[0]["detail"] == conflict
    assert events[0]["target"] == clicks[11]


@pytest.mark.parametrize("issue", ["busy", "moved", "threat", "night", "missing", "after_selection", "rejected"])
def test_placement_rechecks_before_click_and_never_repeats_input(world, monkeypatch, issue):
    from contextlib import nullcontext

    dispatch = world.dispatch
    events, locks, clicks, selected = [], [], [], []

    def lock(*args, **kwargs):
        locks.append(True)
        if len(locks) > 1 and issue == "moved":
            world.pos = (1, 64, 1)
        return nullcontext(len(locks) > 1 and issue != "busy")

    def observe(route, params):
        if route == "place_block":
            clicks.append(True)
            return {"accepted": True}
        data = dispatch(route, params)
        if route == "get_state" and issue == "night":
            data["world_time"] = 12000
        if route == "get_combat_snapshot":
            if issue == "missing":
                del data["player"]["path_calculating"]
            if issue == "after_selection" and selected:
                data["player"]["is_using_item"] = True
            if issue == "threat":
                data["entities"] = [dict(type="minecraft:zombie", id=1, distance=2,
                                         position=coords((2, 64, 0)), velocity=coords((0, 0, 0)))]
                data["count"] = 1
        return data

    monkeypatch.setattr(shelter, "exclusive_combat_action", lock)
    monkeypatch.setattr(shelter, "emit_diagnostic", lambda event, **kw: events.append(kw))
    monkeypatch.setattr(shelter.inventory, "select_item", lambda c, item, **kw: selected.append(item) or True)
    monkeypatch.setattr(world, "dispatch", observe)
    if issue == "night":
        with pytest.raises(shelter._BuildWindowClosed):
            shelter._place(world, (1, 64, 0), "up", CENTER, STONE)
    else:
        assert not shelter._place(world, (1, 64, 0), "up", CENTER, STONE)
    assert len(locks) == (3 if issue == "busy" else 2)
    assert len(selected) == int(issue in ("after_selection", "rejected"))
    assert len(clicks) == int(issue == "rejected")
    if issue == "threat":
        assert "zombie" in events[-1]["detail"]
    elif issue == "busy":
        assert events[-1]["detail"] == "controls_busy"
