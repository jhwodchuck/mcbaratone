"""A new hunt under verified cover still requires an expedition-ready kit."""

from types import SimpleNamespace

import pytest

from baritone_client.automator import pearl_armor, pearl_armor_kit as kit, pearl_supplies
from baritone_client.automator.phases import end_game, nether_prep
from baritone_client.common import pearl_shelter
from baritone_client.common.tasks import PacingHoldRequired
from tests.test_pack_pressure import pack
from tests.test_pearl_shelter import CENTER, STONE, World


@pytest.fixture
def roof(monkeypatch):
    client = World()
    client.state.custom_data.update(pearl_shelter=dict(center=list(CENTER), complete=True),
                                    pearl_scout=dict(dry=1))
    for x, y, z in pearl_shelter._square(CENTER):
        client.blocks[x, y+2, z] = STONE
    case = SimpleNamespace(client=client, calls=[], free=10, time=17000, rods=6)
    dispatch = client.dispatch

    def observe(route, params):
        if route == "get_inventory":
            case.calls.append("space")
            return pack(case.free)
        response = dispatch(route, params)
        if route == "get_state":
            response["world_time"] = case.time
        return response

    monkeypatch.setattr(client, "dispatch", observe)
    monkeypatch.setattr(end_game, "count_item", lambda c, item: case.rods if item.endswith("rod") else 0)
    monkeypatch.setattr(end_game, "withdraw_required_from_catalog", lambda *a, **kw: case.calls.append("catalog"))
    monkeypatch.setattr(pearl_armor, "prepare_home_armor", lambda *a: case.calls.append("armor") or True)
    monkeypatch.setattr(kit, "eat_until_hunger", lambda *a, **kw: case.calls.append("food") or True)
    monkeypatch.setattr(kit, "recover_health", lambda *a, **kw: case.calls.append("health") or True)
    monkeypatch.setattr(kit.inventory, "equip_best_armor", lambda c: 4)
    monkeypatch.setattr(kit, "gaps", lambda c: {})
    monkeypatch.setattr(kit.pack_upkeep, "make_pack_space", lambda *a: None)
    monkeypatch.setattr(nether_prep.NetherAndBlazeHandler, "_nether_loadout_ready",
                        lambda *a: case.calls.append("kit") or True)
    monkeypatch.setattr(pearl_supplies, "top_up", lambda *a: None)
    monkeypatch.setattr(end_game, "hunt_endermen", lambda *a, **kw: case.calls.append(
        "partial" if kw.get("local_only") else "hunt"))
    case.run = lambda: end_game.WorldUnlockHandler()._craft_eyes(client, client.state, None)
    return case


def test_repeat_hunt_skips_catalog_with_full_checks(roof):
    assert not roof.run()
    assert roof.calls == ["armor", "food", "health", "space", "kit", "hunt"]


def test_completed_roof_cannot_use_partial_build_space_allowance(roof):
    roof.free = 9
    assert not roof.run()
    assert "catalog" not in roof.calls and "space" in roof.calls
    assert "hunt" not in roof.calls and "partial" not in roof.calls
    assert roof.client.state.custom_data["pearl_return_for_space"]


@pytest.mark.parametrize("fault", ["off_center", "broken_roof", "no_rods"])
def test_catalog_unchanged_away_from_cover_or_when_rods_needed(roof, fault):
    if fault == "off_center":
        roof.client.pos = (1, 64, 0)
    elif fault == "broken_roof":
        del roof.client.blocks[1, 66, 1]
    else:
        roof.rods = 0
    assert not roof.run()
    assert roof.calls[0] == "catalog"


def test_roof_lost_during_readiness_does_not_launch_hunt(roof, monkeypatch):
    monkeypatch.setattr(pearl_supplies, "top_up", lambda *a: roof.client.blocks.pop((1, 66, 1)))
    assert not roof.run()
    assert "kit" in roof.calls and "hunt" not in roof.calls and "catalog" not in roof.calls


def test_rotation_waits_under_cover_until_clear_daylight(roof):
    scout = roof.client.state.custom_data["pearl_scout"]
    scout["dry"] = 2
    with pytest.raises(PacingHoldRequired, match="rotation needs clear daylight"):
        roof.run()
    assert not roof.calls and scout["dry"] == 2
    roof.time = 500
    assert not roof.run()
    assert roof.calls[0] == "catalog" and roof.calls[-1] == "hunt"
