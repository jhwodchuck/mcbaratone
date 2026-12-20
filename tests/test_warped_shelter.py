"""Exercise opt-in survey, placement and reuse with synthetic warped forest terrain."""

import pytest

from baritone_client.common import pearl_shelter as roof
from baritone_client.common import pearl_sites as sites
from baritone_client.common import warped_shelter as warped
from baritone_client.common.navigation import _verified_navigation_state
from baritone_client.common.tasks import PlayerDeathDetected
from tests.test_pearl_shelter import CENTER, STONE, World


class Forest(World):
    def __init__(self):
        super().__init__()
        self.state.custom_data.update(
            warped_expedition={"portal": [42, 70, 42]},
            pearl_shelter={"center": [0, 64, 0], "complete": True},
        )
        self.blocks = {(i, 63, j): warped.NYLIUM for i, j in sites.PAD}
        self.blocks[-3, 63, -2] = "minecraft:netherrack"
        self.live = dict(dimension=sites.NETHER, biome=warped.BIOME)
        self.walks = []
        self.scans = 0
        self.complete = True

    def dispatch(self, route, params):
        if route == "find_blocks":
            self.scans += 1
            center = params["center"]
            rows = [dict(zip("xyz", p), block=block) for p, block in self.blocks.items()
                    if block in params["blocks"] and all(
                        abs(n - center[k]) <= params["radius"] for n, k in zip(p, "xyz"))]
            return dict(center=center, dimension=self.live["dimension"], complete=self.complete,
                        found=rows, count=len(rows))
        result = super().dispatch(route, params)
        if route == "get_block":
            result["block_light"] = 0
        if route == "get_state":
            result.update(self.live)
        if route == "get_combat_snapshot":
            result["player"].update(self.live)
        return result

    def build(self):
        return roof.prepare(self, self.state, CENTER, warped=True)

    def survey(self):
        return sites.sites(self, CENTER, set(), warped=True, state=self.state)


@pytest.fixture
def forest(monkeypatch):
    def walk(client, *point, route_guard, **kwargs):
        state = _verified_navigation_state(client.dispatch("get_state", {}))
        assert route_guard(state)
        assert not route_guard(dict(state, biome="minecraft:nether_wastes"))
        assert not route_guard(dict(state, position=dict(x=7, y=64, z=0), block_position=dict(x=7, y=64, z=0)))
        assert point not in client.blocks and (point[0], point[1] - 1, point[2]) in client.blocks
        client.walks.append(point)
        client.pos = point
        return True

    monkeypatch.setattr(roof.navigation, "goto", walk)
    monkeypatch.setattr(roof.inventory, "get_inventory", lambda client: {STONE: 29 - len(client.placed)})
    monkeypatch.setattr(roof.inventory, "select_item", lambda *a, **kw: True)
    return Forest()


def test_survey_from_boundary_then_build_only_inside_forest(forest):
    forest.live["biome"] = "minecraft:nether_wastes"
    assert forest.survey() == [CENTER]
    assert forest.scans == sites.MAX_SCANS + 1
    assert not forest.build() and not forest.walks
    forest.live["biome"] = warped.BIOME
    assert not roof.prepare(forest, forest.state, CENTER)
    assert not forest.placed
    assert forest.build() == CENTER
    assert len(forest.placed) == 29 and not forest.trimmed
    assert forest.state.custom_data["pearl_shelter"] == {"center": list(CENTER), "complete": True}
    assert roof.saved_center(forest.state, warped=True) == CENTER
    assert forest.state.custom_data[warped.KEY]["complete"]
    assert not roof.covered(forest, CENTER)
    assert roof.covered(forest, CENTER, warped=True)
    assert forest.settings == {"allowPlace": "true", "allowBreak": "true"}
    assert forest.build() == CENTER and len(forest.placed) == 29
    assert forest._pearl_build_stop == "reused"
    forest.blocks[1, 66, 1] = "minecraft:lava"
    assert not roof.covered(forest, CENTER, warped=True)
    assert not forest.build()


@pytest.mark.parametrize("cell,material", [
    ((0, 63, 1), None), ((-3, 63, -1), "minecraft:gravel"), ((-2, 64, -2), "minecraft:warped_roots"),
    ((0, 64, 0), "minecraft:warped_fungus"), ((1, 66, 1), "minecraft:warped_wart_block"),
    ((4, 64, 1), "minecraft:lava"), ((-4, 65, -2), "minecraft:soul_fire"),
    ((4, 64, 1), "minecraft:magma_block"), ((-7, 64, 0), "minecraft:obsidian"),
    ((-9, 64, 0), "minecraft:nether_portal"),
    ((7, 64, 0), "minecraft:nether_portal"), ((0, 64, -4), "minecraft:chest"),
    ((1, 65, 3), "minecraft:nether_bricks"),
])
def test_bad_geometry_rejected_without_clearing(forest, cell, material):
    if material:
        forest.blocks[cell] = material
    else:
        del forest.blocks[cell]
    assert not forest.survey()
    assert not forest.build()
    assert not forest.placed and not forest.walks and not forest.trimmed


@pytest.mark.parametrize("portal", [None, [0, 66, 7], [9, 66, False], [-9, 64, 0]])
def test_missing_or_close_portal_evidence(forest, portal):
    forest.state.custom_data["warped_expedition"]["portal"] = portal
    assert not forest.survey()
    assert not forest.build() and not forest.walks


def test_no_foreign_scaffold_adoption_or_incomplete_survey(forest):
    forest.complete = False
    assert not forest.survey()
    forest.blocks[-3, 64, -1] = STONE
    assert not forest.build()
    assert not forest.walks and not forest.placed


@pytest.mark.parametrize("fault", [{"on_fire": True}, {"game_mode": "creative"}, {"dimension": sites.OVERWORLD},
                                    {"health": 10}, {"is_pathing": True}, {"is_on_ground": False}])
def test_unsafe_live_state(forest, fault):
    forest.live.update(fault)
    assert not forest.build() and not forest.walks and not forest.placed


def test_change_after_selection_stops_placement(forest, monkeypatch):
    def select(client, *args, **kwargs):
        client.live["biome"] = "minecraft:crimson_forest"
        return True
    monkeypatch.setattr(roof.inventory, "select_item", select)
    assert not forest.build() and not forest.placed


def test_partial_resume_and_death(forest, monkeypatch):
    forest.reject = 7
    assert not forest.build()
    assert forest._pearl_build_progress == 7
    assert not forest.state.custom_data[warped.KEY]["complete"]
    forest.reject = None
    assert forest.build() == CENTER and len(forest.placed) == 29

    def died(*args):
        raise PlayerDeathDetected("interrupted")
    monkeypatch.setattr(forest, "dispatch", died)
    with pytest.raises(PlayerDeathDetected):
        forest.build()


def test_unrelated_hazard_outside_buffer_does_not_hide_pad(forest):
    forest.blocks[9, 64, 0] = "minecraft:nether_portal"
    assert forest.survey() == [CENTER]
