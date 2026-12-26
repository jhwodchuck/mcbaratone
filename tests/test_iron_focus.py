"""Urgent repair trips focus on iron while preserving the escape kit."""

import pytest

from baritone_client.automator import iron_stockpile as trips
from baritone_client.common import escape_kit, incidental_ores, piglin_ward, tunnel_miner as tm
from tests.test_escape_kit import Client, IRON, stack
from tests.test_iron_stockpile import bot, state  # noqa: F401


def test_repair_trip_ignores_side_ores_and_saves_ingots(bot, monkeypatch):
    spine = [[16 + n, 70, 0] for n in range(3)]
    st = state({trips.KEY: {"entrance": spine[0], "spine": spine}, "pearl_gear_resupply": True})
    bot.ingots = 2

    def mine(miner, goal, count):
        assert miner.prefer_stone and miner.ores == tm.IRON_ORES
        assert miner.reserve_escape_pick and goal == 5
        bot.raw_iron += goal
        return "quota"

    monkeypatch.setattr(tm.TunnelMiner, "descend", lambda *_: None)
    monkeypatch.setattr(tm.TunnelMiner, "mine", mine)
    monkeypatch.setattr(tm.TunnelMiner, "retreat", lambda *_: True)
    monkeypatch.setattr(trips, "_ensure_iron_pickaxe", lambda *_: pytest.fail("spent repair iron"))
    monkeypatch.setattr(piglin_ward, "gold_wanted", lambda *_: True)
    monkeypatch.setattr(incidental_ores, "wanted_ores", lambda *a, **k: pytest.fail("side quest"))
    monkeypatch.setattr("baritone_client.automator.pearl_armor_kit.gaps", lambda _: {"minecraft:iron_leggings": 7})
    assert trips.run_supply_trip(bot, st, now=1000)[0]


@pytest.mark.parametrize("iron,stone,hard,expected", [
    (250, 131, False, 1), (250, 33, False, 1), (250, 32, False, 0),
    (250, 131, True, 0), (32, 131, True, None), (32, 96, False, None),
    (96, 97, False, 1), (97, 96, False, 1), (33, 96, False, 0),
])
def test_repair_pick_choice(monkeypatch, iron, stone, hard, expected):
    client = Client()
    client.slots[:2] = [stack(IRON, uses=iron), stack(escape_kit.STONE, uses=stone)]
    raw = dict(client.dispatch("get_inventory", {}), selected_slot=0)

    def select(_client, item, *, slot, allow_swap):
        raw["selected_slot"] = slot
        return True

    monkeypatch.setattr(client, "dispatch", lambda *_: raw)
    monkeypatch.setattr("baritone_client.common.inventory.select_item", select)
    miner = tm.TunnelMiner(client, surface_y=70, deadline=1, prefer_stone=True)
    miner.reserve_escape_pick = True
    picks = tm.IRON_TIER_PICKAXES if hard else tm.MINING_PICKAXES
    if expected is None:
        with pytest.raises(tm.MineAbort, match="reserve"):
            miner.equip(picks)
    else:
        miner.equip(picks)
        assert raw["selected_slot"] == expected
