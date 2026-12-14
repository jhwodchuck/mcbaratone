"""Raw stone refined into polished blocks, four for four, in the crafting grid."""

from types import SimpleNamespace

import pytest

from baritone_client.automator import base_wall, refined_stone, stone_house
from baritone_client.common.tasks import PlayerDeathDetected, SurvivalRecoveryRequired
from baritone_client.common.house_clearing import STONE_SHELL_BLOCKS

DEEPSLATE, POLISHED = "minecraft:cobbled_deepslate", "minecraft:polished_deepslate"
ANDESITE, P_ANDESITE = "minecraft:andesite", "minecraft:polished_andesite"
COBBLE = "minecraft:cobblestone"


class Bot:
    def __init__(self, pack, table=True):
        self.pack = dict(pack)
        self.table = table
        self.crafts = []
        self.routes = []
        self.home = {}
        self.transport = SimpleNamespace(dispatch=self.dispatch)

    def dispatch(self, route, _payload=None, **_kwargs):
        self.routes.append(route)
        return {}


@pytest.fixture
def bot(monkeypatch):
    def build(pack, table=True):
        b = Bot(pack, table)

        def craft_grid(_client, result, placements, crafts=1, output_per_recipe=1):
            raw = placements[0][0]
            assert [slot for _item, slot in placements] == [1, 2, 4, 5]
            assert {item for item, _slot in placements} == {raw}
            made = min(crafts, b.pack.get(raw, 0) // 4)
            b.pack[raw] = b.pack.get(raw, 0) - 4 * made
            b.pack[result] = b.pack.get(result, 0) + output_per_recipe * made
            b.crafts.append((result, crafts))
            b.routes.append("craft")
            return made > 0

        def withdraw(_client, _state, item, target, **_kwargs):
            moved = max(0, min(b.home.get(item, 0), target - b.pack.get(item, 0)))
            b.home[item] = b.home.get(item, 0) - moved
            b.pack[item] = b.pack.get(item, 0) + moved

        monkeypatch.setattr("baritone_client.common.inventory.get_inventory", lambda _c: dict(b.pack))
        monkeypatch.setattr("baritone_client.common.harness_ops.ensure_crafting_table_open",
                            lambda *_a, **_k: b.table)
        monkeypatch.setattr("baritone_client.common.harness_ops.craft_recipe_manual", craft_grid)
        monkeypatch.setattr("baritone_client.common.home_respawn.withdraw_from_home_containers", withdraw)
        monkeypatch.setattr(refined_stone, "home_counts", lambda _s: dict(b.home))
        return b
    return build


def _state():
    return SimpleNamespace(custom_data={"base_location": [0, 64, 0]})


def test_every_polished_block_counts_as_house_stone():
    # House repair and the storehouse check walls against this set; a block
    # missing from it would be torn out as wrong.
    assert set(refined_stone.REFINED) <= STONE_SHELL_BLOCKS


def test_only_crafts_what_is_short_and_closes_the_screen(bot):
    b = bot({DEEPSLATE: 100, POLISHED: 3})

    assert refined_stone.refine(b, 10) == 3 + 8
    assert b.crafts == [(POLISHED, 2)] and b.pack[DEEPSLATE] == 92
    assert b.routes[-1] == "close_screen", "a screen left open swallows the next click"


def test_moves_on_to_the_next_raw_stone_when_one_runs_out(bot):
    b = bot({DEEPSLATE: 5, ANDESITE: 40})

    assert refined_stone.refine(b, 12) == 12
    assert b.pack[POLISHED] == 4 and b.pack[P_ANDESITE] == 8 and b.pack[DEEPSLATE] == 1


def test_cobblestone_is_never_refined_or_counted(bot):
    b = bot({COBBLE: 500})

    assert refined_stone.refine(b, 8) == 0 and not b.crafts
    assert refined_stone.usable_stone({COBBLE: 500}) == 0


def test_without_a_crafting_table_nothing_is_refined(bot):
    b = bot({DEEPSLATE: 100}, table=False)

    assert refined_stone.refine(b, 8) == 0 and not b.crafts


def test_fetch_takes_banked_polished_stone_then_raw_in_whole_crafts(bot):
    b = bot({})
    b.home = {POLISHED: 5, DEEPSLATE: 100, COBBLE: 900}

    assert refined_stone.fetch_refined(b, _state(), 14) == 5 + 12  # whole crafts of four
    assert b.home[POLISHED] == 0 and b.home[DEEPSLATE] == 100 - 12  # 9 short -> 3 crafts
    assert b.home[COBBLE] == 900


def test_usable_stone_counts_polished_and_refinable_raw():
    assert refined_stone.usable_stone({POLISHED: 2, ANDESITE: 7, COBBLE: 50, "minecraft:dirt": 9}) == 6
    assert refined_stone.usable_stone({ANDESITE: 3, DEEPSLATE: 1}) == 0
    assert list(refined_stone.refined_counts({P_ANDESITE: 1, POLISHED: 2})) == [POLISHED, P_ANDESITE]


def test_incomplete_raw_does_not_hide_next_recipe(bot):
    b = bot({ANDESITE: 2})
    b.home = {DEEPSLATE: 3, ANDESITE: 5}
    assert refined_stone.fetch_refined(b, _state(), 8) == 4
    assert b.home == {DEEPSLATE: 3, ANDESITE: 3}
    assert b.crafts == [(P_ANDESITE, 1)]


def test_carry_partial_batch_and_add_only_missing_matching_raw(bot):
    b = bot({DEEPSLATE: 7, ANDESITE: 3})
    b.home = {DEEPSLATE: 1, ANDESITE: 1}
    assert refined_stone.fetch_refined(b, _state(), 8) == 8
    assert b.home == {DEEPSLATE: 0, ANDESITE: 1}


def test_home_counts_exclude_player_paired_distant_and_cross_dimension(monkeypatch, tmp_path):
    state = _state()
    state.checkpoint_dir = str(tmp_path)

    def row(x, y=64, dimension="minecraft:overworld"):
        return {"dimension": dimension, "x": x, "y": y, "z": 0, "count": 2}

    rows = [row(0), row(1), row(4), row(8), row(100), row(3, 99), row(7, dimension="minecraft:the_nether")]
    catalog = SimpleNamespace(
        list_containers=lambda: [dict(row(0), metadata_json={"player_owned": True})],
        find_item=lambda item: rows if item == ANDESITE else [],
    )
    monkeypatch.setattr("baritone_client.common.storage_catalog.catalog_for", lambda *_: catalog)
    assert refined_stone.home_counts(state) == {ANDESITE: 4}


@pytest.mark.parametrize("fetch", [base_wall._material, stone_house.fetch_stone])
@pytest.mark.parametrize("signal", [PlayerDeathDetected, SurvivalRecoveryRequired])
@pytest.mark.parametrize("route", ["inventory.get_inventory", "harness_ops.craft_recipe_manual",
                                   "home_respawn.withdraw_from_home_containers"])
def test_builders_propagate_survival_signals(bot, monkeypatch, fetch, signal, route):
    b = bot({})
    b.home = {DEEPSLATE: 4}

    def interrupt(*args, **kwargs):
        raise signal("stop")

    monkeypatch.setattr("baritone_client.common." + route, interrupt)
    with pytest.raises(signal, match="stop"):
        fetch(b, _state(), 4)
    assert not b.crafts


def test_storage_abort_stops_before_another_withdrawal_or_craft(bot, monkeypatch):
    b = bot({DEEPSLATE: 4})
    b.home = {POLISHED: 1, ANDESITE: 4}
    attempts = []

    def interrupt(client, state, item, target, **kwargs):
        attempts.append(item)
        client._storage_survival_abort = True

    monkeypatch.setattr("baritone_client.common.home_respawn.withdraw_from_home_containers", interrupt)
    with pytest.raises(SurvivalRecoveryRequired):
        base_wall._material(b, _state(), 9)
    assert attempts == [POLISHED] and not b.crafts
