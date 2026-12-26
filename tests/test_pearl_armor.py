from types import SimpleNamespace

import pytest

from baritone_client.automator import pearl_armor as armor
from baritone_client.common.tasks import PacingHoldRequired
from tests.test_gear_recycling import Menu, HOME, empty, piece


LEGS = "minecraft:iron_leggings"
CHEST = "minecraft:iron_chestplate"
POS = (2, 70, 0)


@pytest.fixture
def kit(monkeypatch):
    client = Menu()
    client.slots[6] = piece(6, 1, CHEST)
    client.slots[7] = piece(7, 206, LEGS)
    client.slots[8] = piece(8, 1, "minecraft:iron_boots")
    client.slots[10:12] = [empty(10), empty(11)]
    state = SimpleNamespace(custom_data={"base_location": HOME})
    stock = [empty(i) for i in range(27)]
    stock[:3] = [piece(0, 162, LEGS), piece(1, 194, LEGS), piece(2, 205, LEGS)]

    def open_chest(c, pos, **kwargs):
        assert pos == POS
        c.chest = stock
        return c.dispatch("get_screen", {})

    def equip(c, name, item):
        assert name == "leggings"
        idx = item["slot"]
        c.slots[7], c.slots[idx] = dict(c.slots[idx], slot=7), dict(c.slots[7], slot=idx)

    monkeypatch.setattr(armor, "_candidates", lambda *_: [POS])
    monkeypatch.setattr(armor.gear, "open_verified_container", open_chest)
    monkeypatch.setattr(armor.gear, "observe_open_container", lambda *a, **kw: None)
    monkeypatch.setattr(armor.gear.time, "sleep", lambda *_: None)
    monkeypatch.setattr(armor, "swap_armor_in", equip)
    monkeypatch.setattr(armor.inventory, "get_equipped_armor_details", lambda c: {"leggings": c.slots[7]})
    return client, state, stock


def test_two_retired_plain_spares_repaired_and_equipped(kit):
    client, state, stock = kit
    assert armor.equip_home_spares(client, state) == 1
    assert client.slots[7] == piece(7, 30, LEGS)
    assert client.slots[12] == piece(12, 206, LEGS)
    assert stock[:2] == [empty(0), empty(1)] and stock[2]["damage"] == 205


def test_durable_single_preferred(kit):
    client, state, stock = kit
    stock[2] = piece(2, 161, LEGS)
    assert armor.equip_home_spares(client, state) == 1
    assert len(client.clicks) == 1 and client.slots[7]["damage"] == 161


def test_unknown_equip_is_not_success_or_retry(kit, monkeypatch):
    client, state, stock = kit
    monkeypatch.setattr(armor, "swap_armor_in", lambda *_: None)
    with pytest.raises(PacingHoldRequired):
        armor.equip_home_spares(client, state)
    assert client.slots[7]["damage"] == 206


@pytest.mark.parametrize("field", ["plain_for_repair", "enchantments", "name", "components"])
def test_custom_inputs_and_insufficient_pairs_are_untouched(kit, field):
    client, state, stock = kit
    stock[0][field] = None
    assert armor.equip_home_spares(client, state) == 0
    assert not client.clicks


def test_managed_mining_overflow_allowed_but_player_neighbors_excluded(monkeypatch):
    rows = [dict(x=x, y=70, z=0, purpose="mining_overflow", dimension=armor.gear.OVERWORLD,
                 container_type="minecraft:chest", capacity_slots=54, count=3,
                 metadata_json={"player_owned": x == 4}) for x in (2, 3, 4)]
    catalog = SimpleNamespace(list_containers=lambda: rows,
                              find_item=lambda *_a, **kw: [] if kw else rows)
    monkeypatch.setattr(armor, "_Stock", lambda _: catalog)
    assert armor._candidates(SimpleNamespace(), HOME, LEGS) == [POS]


def test_unsafe_position_logged_without_clicks(kit, monkeypatch):
    client, state, stock = kit
    state.custom_data["base_location"] = [300, 70, 0]
    events = []
    monkeypatch.setattr(armor, "emit_diagnostic", lambda event, **fields: events.append(fields))
    assert not armor.equip_home_spares(client, state)
    assert events == [{"reason": "unsafe_or_away"}] and not client.clicks


def test_no_source_logged(kit, monkeypatch):
    client, state, stock = kit
    events = []
    monkeypatch.setattr(armor, "emit_diagnostic", lambda event, **fields: events.append(fields))
    monkeypatch.setattr(armor, "_candidates", lambda *_: [])
    assert not armor.equip_home_spares(client, state)
    assert events == [{"reason": "no_eligible_source", "item": LEGS}]


@pytest.mark.parametrize("returned", [True, False])
def test_worn_armor_returns_before_new_iron_search(monkeypatch, returned):
    from baritone_client.automator import armor_upkeep
    from baritone_client.common import food_workstation, navigation

    client = SimpleNamespace()
    state = SimpleNamespace(custom_data={"base_location": HOME})
    visits = []
    positions = iter([(48, 70, 0), HOME])
    monkeypatch.setattr(armor_upkeep, "worn_out_pieces", lambda c: [(LEGS, 7)])
    monkeypatch.setattr(food_workstation, "_fresh_safe_position", lambda *a, **k: next(positions))
    monkeypatch.setattr(navigation, "recovery_goto", lambda *a, **k: returned)
    monkeypatch.setattr(armor, "equip_home_spares", lambda *a: visits.append(1))
    assert armor.prepare_home_armor(client, state) is returned
    assert len(visits) == int(returned)


@pytest.mark.parametrize("result,after,expected", [
    (False, HOME, False), (True, None, False), (True, (0, 54, 0), False),
    (True, (20, 68, 0), True),
])
def test_deep_mine_recovery_before_scouting_even_in_good_armor(monkeypatch, result, after, expected):
    from baritone_client.automator import armor_upkeep, base_wall
    from baritone_client.common import food_workstation, pearl_egress

    client = SimpleNamespace()
    state = SimpleNamespace(custom_data={"base_location": HOME})
    bounds = (-12, -12, 12, 12, 70)
    positions = iter([(0, 17, -12), after])
    calls = []
    monkeypatch.setattr(base_wall, "wall_bounds", lambda s: bounds)
    monkeypatch.setattr(armor_upkeep, "worn_out_pieces", lambda c: [])
    monkeypatch.setattr(food_workstation, "_fresh_safe_position", lambda *a, **kw: next(positions))
    monkeypatch.setattr(pearl_egress, "recover_to_surface", lambda *args: calls.append(args) or result)
    assert armor.prepare_home_armor(client, state) is expected
    assert calls == [(client, HOME, bounds)]
    assert bool(state.custom_data.get("pearl_ascent_pending")) is not expected
    if not expected:
        positions = iter([(0, 59, -12), after])
        assert not armor.prepare_home_armor(client, state)
        assert len(calls) == 2


def test_home_respawn_clears_interrupted_ascent(monkeypatch):
    from baritone_client.automator import armor_upkeep
    from baritone_client.common import food_workstation

    state = SimpleNamespace(custom_data={"base_location": HOME, "pearl_ascent_pending": True})
    monkeypatch.setattr(armor_upkeep, "worn_out_pieces", lambda c: [])
    monkeypatch.setattr(food_workstation, "_fresh_safe_position", lambda *a, **kw: HOME)
    assert armor.prepare_home_armor(SimpleNamespace(), state)
    assert "pearl_ascent_pending" not in state.custom_data


def test_separate_chests_rechecked_before_combining(kit, monkeypatch):
    client, state, stock = kit
    second = (3, 70, 0)
    stock[:3] = [piece(0, 163, LEGS), empty(1), empty(2)]
    spare = [empty(i) for i in range(27)]
    spare[1] = piece(1, 218, LEGS)
    visits = []

    def open_chest(c, pos, **kwargs):
        visits.append(pos)
        c.chest = stock if pos == POS else spare
        return c.dispatch("get_screen", {})

    monkeypatch.setattr(armor, "_candidates", lambda *_: [POS, second])
    monkeypatch.setattr(armor.gear, "open_verified_container", open_chest)
    assert armor.equip_home_spares(client, state) == 1
    assert visits == [POS, second, POS]
    assert not stock[0]["count"] and not spare[1]["count"]


def test_missing_armor_returns_even_when_remaining_pieces_fresh(monkeypatch):
    from baritone_client.automator import armor_upkeep, pearl_armor_kit
    from baritone_client.common import food_workstation, navigation

    state = SimpleNamespace(custom_data={"base_location": HOME})
    monkeypatch.setattr(armor_upkeep, "worn_out_pieces", lambda _: [])
    monkeypatch.setattr(pearl_armor_kit, "gaps", lambda _: {CHEST: 8})
    monkeypatch.setattr(food_workstation, "_fresh_safe_position", lambda *a, **k: (55, 70, 0))
    visits = []
    monkeypatch.setattr(navigation, "recovery_goto", lambda c, *a, **k: visits.append(a))
    assert not armor.prepare_home_armor(SimpleNamespace(), state)
    assert visits == [HOME]
