"""End preparation can bank loose ore and cleric output without spending repair inputs."""
from types import SimpleNamespace

import pytest

from baritone_client.automator import goal_reservations, mining_storage, pack_upkeep
from baritone_client.automator.state_manager import Phase
from baritone_client.common import food_workstation, inventory, storage_catalog
from baritone_client.inventory_evidence import observed_free_slots
from tests.test_pack_pressure import pack
from tests.test_pack_upkeep import HOME, _state

ORES = {"minecraft:redstone", "minecraft:diamond"}
TRADE = {"minecraft:lapis_lazuli", "minecraft:glowstone"}
RIGHT, LEFT = (104, 64, 100), (105, 64, 100)


def supplies():
    raw = pack(8)
    items = ("redstone", "diamond", "emerald", "ender_pearl", "blaze_rod", "iron_ingot",
             "copper_ingot", "gold_ingot", "iron_pickaxe", "copper_chestplate", "shield",
             "torch", "bread", "iron_leggings", "golden_helmet", "oak_planks", "stick")
    for slot, name in enumerate(items, 8):
        raw["inventory"][slot].update(id="minecraft:" + name, count=1, plain_for_feed=True)
    return raw


@pytest.mark.parametrize("scheduled", [True, False])
def test_two_free_slots_from_assigned_ore_chest(monkeypatch, scheduled):
    raw = supplies()
    state = _state(pearl_gear_resupply=True)
    if scheduled:
        goal_reservations.set_goal(state, Phase.WORLD_UNLOCK)
    else:
        state.current_phase = Phase.WORLD_UNLOCK
    calls = []

    def dispatch(cmd, payload):
        if cmd == "get_inventory":
            return raw
        assert cmd == "get_block"
        pos = tuple(payload[k] for k in "xyz")
        side = {RIGHT: "right", LEFT: "left"}.get(pos, "single")
        return dict(id="minecraft:chest", state=dict(type=side, facing="south"))

    def row(at, purpose="quartermaster:ores", used=3, **meta):
        return dict(zip("xyz", at), purpose=purpose, container_type="minecraft:chest",
                    dimension="minecraft:overworld", capacity_slots=54, occupied_slots=used,
                    metadata_json=meta)

    catalog = SimpleNamespace(list_containers=lambda: [
        row((98, 64, 100), player_owned=True), row(HOME, "quartermaster:food"),
        row((100, 64, 102), "general_storage", used=54 if scheduled else 3), row(RIGHT), row(LEFT),
    ])
    client = SimpleNamespace(transport=SimpleNamespace(dispatch=dispatch))
    monkeypatch.setattr(storage_catalog, "catalog_for", lambda *_: catalog)
    monkeypatch.setattr(food_workstation, "_fresh_safe_position", lambda *a, **kw: HOME)

    def store(client, chest, *, deposit_items, retain_counts, state):
        calls.append(chest)
        assert chest == RIGHT and deposit_items == ORES
        assert retain_counts["minecraft:carrot"] >= 54
        for slot in raw["inventory"]:
            if slot["id"] in deposit_items:
                slot.update(id="minecraft:air", count=0)
        return 2

    monkeypatch.setattr(inventory, "deposit_excess_to_chest", store)
    assert pack_upkeep.prepare_departure(client, state)
    assert calls == [RIGHT] and observed_free_slots(raw) == 10
    assert raw["inventory"][10:] == supplies()["inventory"][10:]


@pytest.mark.parametrize("book", [None, {"trip": {}}, {"pending": {}}, "bad"])
def test_cargo_must_be_outside_a_trip_and_all_pending_receipts(book):
    raw = supplies()
    state = _state(pearl_trading=book)
    goal_reservations.set_goal(state, Phase.WORLD_UNLOCK)
    assert not ORES.intersection(pack_upkeep._room_items(raw, state))


def test_active_other_phase_protects_loose_gems():
    state = _state()
    state.current_phase = Phase.WORLD_UNLOCK
    goal_reservations.set_goal(state, Phase.NETHER_AND_BLAZE)
    assert not ORES.intersection(pack_upkeep._room_items(supplies(), state))
    assert not ORES.intersection(pack_upkeep._room_items(supplies(), _state()))


def test_unknown_or_custom_twins_keep_the_whole_item_type():
    raw = supplies()
    state = _state()
    goal_reservations.set_goal(state, Phase.WORLD_UNLOCK)
    raw["inventory"][19].update(id="minecraft:redstone", plain_for_feed=False)
    raw["inventory"][20].update(id="minecraft:diamond")
    del raw["inventory"][20]["plain_for_feed"]
    assert not ORES.intersection(pack_upkeep._room_items(raw, state))


def test_overflow_sees_only_remaining_eligible_cargo(monkeypatch):
    raw = supplies()
    state = _state()
    goal_reservations.set_goal(state, Phase.WORLD_UNLOCK)
    raw["inventory"][8].update(id="minecraft:lapis_lazuli")
    raw["inventory"][9].update(id="minecraft:glowstone")
    raw["inventory"][23]["count"] = 14
    calls = []
    monkeypatch.setattr(mining_storage, "bank_mining_overflow",
                        lambda *args: calls.append(args[4]) or False)
    assert pack_upkeep._try_pack_overflow(None, state, HOME, raw, 8, ()) == "overflow_insufficient"
    assert calls == [TRADE]


def test_plain_crystals_are_cargo_after_return():
    raw = supplies()
    state = _state()
    goal_reservations.set_goal(state, Phase.WORLD_UNLOCK)
    item = "minecraft:prismarine_crystals"
    raw["inventory"][25].update(id=item, plain_for_feed=True)
    assert item in pack_upkeep._room_items(raw, state)
    raw["inventory"][25]["plain_for_feed"] = False
    assert item not in pack_upkeep._room_items(raw, state)


@pytest.mark.parametrize("deposited", [True, False])
def test_one_capacity_attempt_even_after_success_and_verify_departure(monkeypatch, deposited):
    from baritone_client.automator import home_capacity, spent_gear

    raw = supplies()
    state = _state(mining_storage=dict(chest=list(RIGHT)))
    client = SimpleNamespace(transport=SimpleNamespace(dispatch=lambda *_: raw))
    attempts = []

    def bank(*args):
        if deposited:
            raw.update(pack(10))
        return deposited

    def grow(*args):
        attempts.append(observed_free_slots(raw))
        raw.update(pack(9))
        return True

    monkeypatch.setattr(food_workstation, "_fresh_safe_position", lambda *a, **kw: HOME)
    monkeypatch.setattr(mining_storage, "bank_home_excess", bank)
    monkeypatch.setattr(spent_gear, "bank_spent_gear_at_home", lambda *_: 0)
    monkeypatch.setattr(home_capacity, "expand_if_needed", grow)
    monkeypatch.setattr(pack_upkeep, "_try_pack_overflow", lambda *_: pytest.fail("second placement"))
    assert not pack_upkeep.prepare_departure(client, state)
    assert attempts == [10 if deposited else 8]
