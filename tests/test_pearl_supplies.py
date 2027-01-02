from types import SimpleNamespace

import pytest

from baritone_client.automator import pearl_supplies as supplies
from baritone_client.common.tasks import SurvivalRecoveryRequired

COBBLE = "minecraft:cobblestone"
STONE = "minecraft:stone"
HOME = (0, 64, 0)


@pytest.fixture
def kit(monkeypatch):
    state = SimpleNamespace(custom_data={"base_location": HOME})
    pack = {COBBLE: 23, "minecraft:stone_bricks": 3}
    visits = []

    def take(client, pos, items, *, target_total, open_attempts, allow_recovery_access, require_single_chest):
        assert open_attempts == 1 and not allow_recovery_access
        assert require_single_chest is (pos == (2, 64, 1))
        item, = items
        visits.append((item, target_total))
        moved = min(10, target_total - pack.get(item, 0))
        pack[item] = pack.get(item, 0) + moved
        return moved

    monkeypatch.setattr(supplies.inventory, "get_inventory", lambda _: pack.copy())
    monkeypatch.setattr(supplies.inventory, "free_inventory_slots", lambda _: 3)
    monkeypatch.setattr(supplies, "_fresh_safe_position", lambda *a, **kw: HOME)
    monkeypatch.setattr(supplies.pearl_shelter, "_safe", lambda *_: True)
    monkeypatch.setattr(supplies, "_sources", lambda *_: [((2, 64, 1), COBBLE, True), ((0, 64, 2), STONE, False)])
    monkeypatch.setattr(supplies, "withdraw_bounded_items", take)
    return SimpleNamespace(state=state, pack=pack, visits=visits, client=SimpleNamespace())


@pytest.mark.parametrize("complete,dry", [(False, 0), (False, 2), (True, 2)])
def test_mixed_sources_for_partial_or_rotating_identical_site(kit, complete, dry):
    center = [14, 64, 3]
    kit.state.custom_data.update(pearl_shelter=dict(center=center, complete=complete),
                                 pearl_scout=dict(dry=dry, alternate=center, alternate_complete=True))
    supplies.top_up(kit.client, kit.state)
    assert kit.visits == [(COBBLE, 37), (STONE, 4)]
    assert supplies._total(kit.pack) == 37


def test_complete_saved_roof_needs_no_spare_build(kit):
    kit.state.custom_data["pearl_shelter"] = dict(center=[14, 64, 3], complete=True)
    supplies.top_up(kit.client, kit.state)
    assert not kit.visits


def test_preserve_last_slot_when_no_merge(kit, monkeypatch):
    monkeypatch.setattr(supplies.inventory, "free_inventory_slots", lambda _: 1)
    supplies.top_up(kit.client, kit.state)
    assert kit.visits == [(COBBLE, 37)]


def test_no_claim_without_inventory_change(kit, monkeypatch):
    def uncertain(*args, **kw):
        kit.visits.append(True)
        return 10
    monkeypatch.setattr(supplies, "withdraw_bounded_items", uncertain)
    supplies.top_up(kit.client, kit.state)
    assert kit.visits == [True]


def test_danger_interrupts_departure(kit):
    kit.client._storage_survival_abort = True
    with pytest.raises(SurvivalRecoveryRequired):
        supplies.top_up(kit.client, kit.state)


@pytest.mark.parametrize("position", [None, (0, 20, 0), (500, 65, 0)])
def test_never_travel_to_home_from_a_remote_or_unknown_position(kit, monkeypatch, position):
    monkeypatch.setattr(supplies, "_fresh_safe_position", lambda *a, **kw: position)
    supplies.top_up(kit.client, kit.state)
    assert not kit.visits


def test_managed_sources_exclude_player_adjacent_and_machine_chests(monkeypatch):
    rows = [dict(x=x, y=64, z=0, dimension="minecraft:overworld", purpose="general_storage",
                 container_type="minecraft:chest", capacity_slots=27, count=128,
                 metadata_json={"player_owned": x == 1}) for x in (1, 2, 3, 4, 40)]
    catalog = SimpleNamespace(list_containers=lambda: rows, machine_cells={(3, 64, 0)},
                              find_item=lambda item: rows if item == COBBLE else [])
    monkeypatch.setattr(supplies, "_Stock", lambda _: catalog)
    assert supplies._sources(SimpleNamespace(), HOME, HOME, {}) == [((4, 64, 0), COBBLE, False)]


def test_stone_banked_in_own_overflow_chest_supplies_the_shelter(monkeypatch):
    """Live: 180 blocks sat beside a hunter that reported none for a whole evening."""
    stock = {(1, 64, 0): ("minecraft:andesite", 3), (3, 64, 0): (COBBLE, 160), (5, 64, 0): (COBBLE, 64)}
    rows = [dict(x=x, y=y, z=z, dimension="minecraft:overworld", purpose="mining_overflow",
                 container_type="minecraft:chest", capacity_slots=27, metadata_json="{}")
            for x, y, z in stock]
    rows[2]["metadata_json"] = {"player_owned": True}

    def find(item):
        return [dict(row, count=stock[row["x"], 64, 0][1]) for row in rows
                if stock[row["x"], 64, 0][0] == item]

    catalog = SimpleNamespace(list_containers=lambda: rows, machine_cells=(), find_item=find)
    monkeypatch.setattr(supplies, "_Stock", lambda _: catalog)
    wanted = [((3, 64, 0), COBBLE, True), ((1, 64, 0), "minecraft:andesite", True)]
    assert supplies._sources(SimpleNamespace(), HOME, HOME, {}) == wanted
    assert supplies._sources(SimpleNamespace(), HOME, HOME, {}, trade=True) == []


def test_end_unlock_top_up_immediately_precedes_hunt(kit, monkeypatch):
    from baritone_client.automator.phases import end_game
    from baritone_client.common import food_workstation
    monkeypatch.setattr(food_workstation, "_fresh_safe_position", lambda *a, **kw: HOME)
    handler = end_game.WorldUnlockHandler()
    from baritone_client.automator import pearl_armor_kit as kit_gate
    from baritone_client.automator.phases.nether_prep import NetherAndBlazeHandler
    monkeypatch.setattr(kit_gate, "gaps", lambda _: {})
    monkeypatch.setattr(kit_gate, "eat_until_hunger", lambda *a, **k: True)
    monkeypatch.setattr(kit_gate, "recover_health", lambda *a, **k: True)
    monkeypatch.setattr(kit_gate.inventory, "equip_best_armor", lambda _: 4)
    monkeypatch.setattr(kit_gate.pack_upkeep, "prepare_departure", lambda *a: True, raising=False)
    monkeypatch.setattr(NetherAndBlazeHandler, "_nether_loadout_ready", lambda _: True)
    monkeypatch.setattr(end_game, "withdraw_required_from_catalog", lambda *a, **kw: 0)
    monkeypatch.setattr(end_game, "count_item", lambda client, item: 6 if item == "minecraft:blaze_rod" else 0)
    observations = []
    monkeypatch.setattr(end_game, "hunt_endermen", lambda *a, **kw: observations.append(supplies._total(kit.pack)))
    assert not handler._craft_eyes(kit.client, kit.state, None)
    assert observations == [37]


def test_pending_dig_blocks_supply_access(kit):
    supplies.pearl_recovery._pending(kit.client, True)
    supplies.top_up(kit.client, kit.state)
    assert not kit.visits
