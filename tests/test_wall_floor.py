"""Offline checks for daylight repairs in the walled yard."""

from types import SimpleNamespace

import pytest

from baritone_client.automator import wall_yard as yard
from baritone_client.common.tasks import PlayerDeathDetected, SurvivalRecoveryRequired
from tests.test_path_lighting import live, xyz

FLOOR = (0, 63, 0)
STAND = (1, 64, 0)
BASE = (0, 62, 0)
STONE = "minecraft:stone"
COBBLE = "minecraft:cobblestone"
BOUNDS = (-6, -6, 6, 6, 64)


class Site:
    def __init__(self):
        self.transport = self
        self.state = SimpleNamespace(custom_data={"base_wall": {"ring": list(BOUNDS[:4])}})
        self.here = STAND
        self.clock = 40
        self.placed = []
        self.walks = []
        self.calls = []
        self.loaded = self.complete = self.appear = True
        self.entities = []
        self.blocks = {(i, 63, j): STONE for i in range(-3, 4) for j in range(-3, 4)}
        self.blocks[BASE] = self.blocks.pop(FLOOR)

    def dispatch(self, route, params):
        self.calls.append(route)
        player = live(self.here, is_thundering=False, world_time=self.clock, path_calculating=False,
                      screen="none", has_gui=False, is_using_item=False)
        if route == "get_state":
            return player
        if route == "get_combat_snapshot":
            return dict(player=player, entities=self.entities, count=len(self.entities), tick=20,
                        snapshot_version=1, skipped_count=0, radius=12)
        if route == "find_blocks":
            rows = [dict(xyz(p), block=b) for p, b in self.blocks.items() if b in params["blocks"]]
            return dict(dimension="minecraft:overworld", count=len(rows), found=rows,
                        complete=self.complete, center=params["center"])
        if route == "get_view":
            return dict(voxels=[dict(xyz(p), id=b) for p, b in self.blocks.items()])
        point = tuple(params[k] for k in "xyz")
        if route == "get_block":
            return dict(loaded=self.loaded, id=self.blocks.get(point, "minecraft:air"))
        assert route == "place_block"
        assert params["block"] == params["expected_item"] == COBBLE
        assert params["support_face"] == ("east" if point == BASE else "up")
        assert point not in self.blocks
        assert (point[0], point[1] - 1, point[2]) in self.blocks
        self.placed.append(point)
        if self.appear:
            self.blocks[point] = COBBLE
        return dict(placed=True)

    def maintain(self):
        return yard.maintain(self, self.state)


@pytest.fixture
def site(monkeypatch):
    def walk(client, cell):
        client.walks.append(cell)
        client.here = cell
        return True

    monkeypatch.setattr(yard.base_wall, "wall_bounds", lambda state: BOUNDS)
    monkeypatch.setattr(yard.wall_debris, "wall_bounds", lambda state: BOUNDS)
    monkeypatch.setattr(yard.wall_debris, "walk", walk)
    monkeypatch.setattr(yard.inventory, "get_inventory", lambda c: {COBBLE: 20})
    monkeypatch.setattr(yard.inventory, "select_item", lambda *a, **kw: True)
    return Site()


@pytest.mark.parametrize("after", [False, True])
def test_menu_before_or_after_selection_prevents_fill(site, monkeypatch, after):
    dispatch = site.dispatch
    selected = []

    def observe(route, params):
        data = dispatch(route, params)
        if route == "get_state" and (not after or selected):
            data.update(has_gui=True, screen="ContainerScreen")
        return data

    def select(client, item, **kwargs):
        selected.append(item)
        return True

    monkeypatch.setattr(site, "dispatch", observe)
    monkeypatch.setattr(yard.inventory, "select_item", select)
    with pytest.raises(ValueError, match=yard.wall_debris.STOP):
        yard._place(site, site.state, BOUNDS, STAND, FLOOR, COBBLE, 1)
    assert selected == ([COBBLE] if after else [])
    assert not site.placed


def test_repair_one_hole_and_then_verify_without_rebuilding(site):
    assert site.maintain()[0] == 1
    assert site.placed == [FLOOR]
    assert site.state.custom_data["wall_yard"]["filled"] == 1
    assert site.maintain()[0] == 0
    assert site.placed == [FLOOR]


def test_bottom_up_never_descends_and_cleanup_count_is_separate(site, monkeypatch):
    site.blocks[(0, 61, 0)] = site.blocks.pop(BASE)
    site.blocks[(-1, 62, 0)] = STONE
    site.here = (2, 64, 0)

    def cleanup(*args):
        assert "find_blocks" not in site.calls
        return 1, "removed"

    monkeypatch.setattr(yard.wall_debris, "clear", cleanup)
    assert site.maintain()[0] == 3
    assert site.placed == [BASE, FLOOR] and site.walks == [STAND]
    assert site.state.custom_data["wall_yard"]["filled"] == 2


@pytest.mark.parametrize("block", ["water", "torch", "wheat", "oak_door", "chest", "nether_portal", "red_bed"])
def test_preserves_live_features(site, block):
    site.blocks[(0, 64, 1)] = "minecraft:" + block
    assert site.maintain()[0] == 0
    assert not site.placed


@pytest.mark.parametrize("record", [
    {"iron_stockpile": {"entrance": FLOOR}}, {"nether_portal": xyz(FLOOR)},
    {"animal_pen": {"origin": FLOOR}}, {"food_worker": {"farm_plots": [FLOOR]}},
    {"home_respawn": {"bed": FLOOR}}, {"structures": {"starter_house": {"origin": FLOOR}}},
])
def test_preserves_registered_access_and_structures(site, record):
    site.state.custom_data.update(record)
    assert site.maintain()[0] == 0 and not site.walks and not site.placed


@pytest.mark.parametrize("unsafe", ["night", "shaft", "unloaded", "partial", "cow", "player", "ack_only"])
def test_rejects_uncertain_or_unsafe_work(site, unsafe):
    if unsafe == "night":
        site.clock = 18000
    elif unsafe == "shaft":
        site.blocks.pop(BASE)
    elif unsafe == "unloaded":
        site.loaded = False
    elif unsafe == "partial":
        site.complete = False
    elif unsafe == "ack_only":
        site.appear = False
    else:
        site.entities.append(dict(id=4, type="minecraft:" + unsafe, position=xyz(FLOOR),
                                  velocity=xyz((0, 0, 0)), distance=1))
    assert site.maintain()[0] == 0
    assert site.placed == ([FLOOR] if unsafe == "ack_only" else [])


@pytest.mark.parametrize("exc", [PlayerDeathDetected, SurvivalRecoveryRequired, None])
def test_no_survey_after_cleanup_abort(site, monkeypatch, exc):
    def stop(*args):
        if exc:
            raise exc()
        return 0, yard.wall_debris.STOP

    monkeypatch.setattr(yard.wall_debris, "clear", stop)
    if exc:
        with pytest.raises(exc):
            site.maintain()
    else:
        assert site.maintain()[0] == 0
    assert "find_blocks" not in site.calls and not site.walks and not site.placed
