from unittest.mock import Mock

import pytest

from baritone_client.automator import pen_scout as scout


@pytest.fixture
def trip(monkeypatch):
    client = Mock()
    snapshot = dict(skipped_count=0, radius=16, entities=[dict(type="minecraft:pig", is_aggressive=False)],
                    player=dict(dimension="minecraft:overworld", world_time=1000, food_level=20, health=20))
    client.transport.dispatch.return_value = snapshot
    monkeypatch.setattr(scout.inventory, "count_item", lambda *_: 3)
    monkeypatch.setattr(scout.navigation, "goto_xz", Mock(return_value=True))
    monkeypatch.setattr(scout.navigation, "goto", Mock(return_value=True))
    monkeypatch.setattr(scout.herd_ops, "census", Mock(return_value=({}, {})))
    return client, (0, 64, 0), 7, (3, 65, 0), {}, {"pig": [{"is_baby": False}]}, {}


def test_scout_supplies_live_mate_without_opening_gate(trip):
    scout.herd_ops.census.return_value = {}, {"pig": [{"id": 23}], "cow": [{"id": 5}]}
    assert scout.scout_mate(*trip) is None
    assert trip[-1] == {"pig": [{"id": 23}]}
    assert scout.herd_ops.census.call_args.kwargs == {"mate_family": "pig"}
    scout.navigation.goto.assert_not_called()
    assert trip[0].transport.dispatch.call_args.args == ("chat", {"message": "#set allowBreak true"})


def test_empty_sector_returns_home_and_rotates(trip):
    assert "sector 0" in scout.scout_mate(*trip)
    assert "sector 1" in scout.scout_mate(*trip)
    assert scout.navigation.goto.call_count == 2
    first, second = scout.navigation.goto_xz.call_args_list
    assert first.args != second.args


@pytest.mark.parametrize("key,value", [("health", 10), ("world_time", 18000), ("food_level", 7),
                                       ("dimension", "minecraft:the_nether"), ("is_thundering", True)])
def test_unsafe_search_deferred(trip, key, value):
    trip[0].transport.dispatch.return_value["player"][key] = value
    assert "waiting" in scout.scout_mate(*trip)
    scout.navigation.goto_xz.assert_not_called()


def test_abort_never_retargets(trip):
    scout.navigation.goto_xz.return_value = False
    assert "safety" in scout.scout_mate(*trip)
    scout.herd_ops.census.assert_not_called()
    scout.navigation.goto.assert_not_called()


def test_visible_mate_prevents_scouting(trip):
    trip[-1]["pig"] = [{"id": 23}]
    assert scout.scout_mate(*trip) is None
    scout.navigation.goto_xz.assert_not_called()
