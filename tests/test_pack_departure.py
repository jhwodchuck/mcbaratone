"""A departure requires observed headroom after equipment and supplies."""

from types import SimpleNamespace as NS

import pytest

from baritone_client.automator import gear_recycling as gear, machine_materials, mining_storage
from baritone_client.automator import pack_supplies as supply, pack_upkeep as upkeep, spent_gear
from baritone_client.common import food_workstation
from baritone_client.common.tasks import PacingHoldRequired
from tests.test_gear_recycling import Menu, HOME, piece
from tests.test_mining_storage import bank, home  # noqa: F401
from tests.test_pack_pressure import pack
from tests.test_spent_gear import ChestWorld, opened  # noqa: F401


def client(raw):
    return NS(transport=NS(dispatch=lambda *_: raw))


def state():
    return NS(custom_data={"base_location": list(HOME)}, checkpoint_dir="fake")


@pytest.mark.parametrize("free,after,expected", [(0, 9, False), (0, 10, True), (9, None, False), (10, None, True)])
def test_only_current_verified_room_permits_departure(monkeypatch, free, after, expected):
    raw = pack(free)

    def unload(*_):
        assert free < 10
        raw.clear()
        if after is not None:
            raw.update(pack(after))
        return not expected

    monkeypatch.setattr(upkeep, "make_pack_space", unload)
    assert upkeep.prepare_departure(client(raw), state()) is expected


def test_pressure_cooldown_does_not_suppress_ready_or_retry_unknown(monkeypatch):
    s = state()
    s.custom_data["pack_upkeep"] = {"room_retry": float("inf")}
    monkeypatch.setattr(upkeep, "make_pack_space", lambda *_: pytest.fail("unexpected tidy"))
    assert upkeep.prepare_departure(client(pack(10)), s)
    assert not upkeep.prepare_departure(client(pack(9)), s)
    assert not upkeep.prepare_departure(client({}), state())


def test_full_pack_consolidation_never_withdraws_and_rechecks_grid(monkeypatch):
    bot = Menu()
    for i in range(9, 45):
        if not bot.slots[i]["count"]:
            bot.slots[i] = dict(slot=i, id="minecraft:cobblestone", count=20, max_count=64)
    before = bot.slots[5].copy()
    original = bot.dispatch

    def dispatch(route, data):
        if route == "inventory_click" and data["type"] == "QUICK_MOVE":
            bot.slots[10] = dict(bot.slots[0], slot=10)
            bot.mode = "no_result"
        return original(route, data)

    bot.dispatch = dispatch
    monkeypatch.setattr(gear, "_withdraw", lambda *_: pytest.fail("unexpected withdrawal"))
    gear.consolidate_carried(bot, state(), HOME, 10)
    assert bot.slots[10] == piece(10, 30) and not bot.slots[11]["count"]
    assert bot.slots[5] == before


def test_uncertain_repair_stops_before_more_clicks():
    bot = Menu()
    bot.mode = "timeout"
    with pytest.raises(PacingHoldRequired):
        gear.consolidate_carried(bot, state(), HOME, 36)
    assert len(bot.clicks) == 1


def test_bank_plain_backup_bows_only_and_keep_both_escape_picks(opened):
    rows = pack(0)["inventory"]
    for i, wear in enumerate((55, 305, 240, 300)):
        rows[i].update(id="minecraft:bow", damage=wear, max_damage=384, plain_for_repair=i != 3)
    rows[4] = piece(4, 210, "minecraft:iron_pickaxe")
    rows[5] = piece(5, 14, "minecraft:stone_pickaxe")
    rows[6] = piece(6, 80, "minecraft:stone_pickaxe")
    world = ChestWorld(rows, free_chest_slots=27)
    assert spent_gear.bank_spent_gear(world, HOME, state=state()) == 3
    assert set(range(7)).intersection(world.pack) == {0, 3, 4, 5}


def test_carry_reserves_survive_ordinary_pressure():
    raw = pack(0)
    for i, item in enumerate(("crafting_table", "stick", "oak_planks", "birch_planks", "raw_copper",
                              "stone_bricks", "polished_andesite_stairs", "cobblestone")):
        raw["inventory"][i].update(id="minecraft:" + item, count=2)
    limits = upkeep._room_limits()
    eligible = {row["id"] for row in raw["inventory"] if row["id"] in upkeep._room_items(raw)
                and row["count"] > limits.get(row["id"], 0)}
    assert eligible == {"minecraft:raw_copper", "minecraft:stone_bricks", "minecraft:polished_andesite_stairs"}


@pytest.mark.parametrize("case", ["good", "short", "no_delta", "deep", "full"])
def test_managed_wood_expands_even_after_partial_cleanup(monkeypatch, case):
    raw = pack(0)
    raw["inventory"][19].update(id="minecraft:granite", count=12)
    calls = []
    pos = (2, 50 if case == "deep" else 70, 0)
    plank = "minecraft:birch_planks"

    def unload(*_):
        if case != "full":
            for slot in raw["inventory"][:4]:
                slot.update(id="minecraft:air", count=0)
        return False

    def withdraw(c, chest, items, **kwargs):
        calls.append("wood")
        assert chest == pos and items == [plank] and kwargs["target_total"] == 12
        assert kwargs["require_plain_feed"] and not kwargs["allow_recovery_access"]
        if case != "no_delta":
            raw["inventory"][0].update(id=plank, count=12, plain_for_feed=True)
        return 9 if case == "short" else 12

    def expand(c, active, anchor, required, items, retains):
        assert plank not in items and "minecraft:granite" in items
        assert retains["minecraft:cobblestone"] >= 32 and required == 10
        calls.append("expand")
        raw.update(pack(10))
        return True

    monkeypatch.setattr(food_workstation, "_fresh_safe_position", lambda *a, **kw: HOME)
    monkeypatch.setattr(supply, "_near", lambda *_: True)
    monkeypatch.setattr(supply, "withdraw_bounded_items", withdraw)
    monkeypatch.setattr(supply, "gather_charcoal_logs", lambda *_: 0)
    monkeypatch.setattr(supply, "bind_home_surface", lambda *_: None)
    monkeypatch.setattr(machine_materials, "_sources", lambda *_: {plank: (64, pos)})
    monkeypatch.setattr(mining_storage, "bank_home_excess", unload)
    monkeypatch.setattr(mining_storage, "bank_mining_overflow", expand)
    monkeypatch.setattr(spent_gear, "bank_spent_gear_at_home", lambda *_: 0)
    monkeypatch.setattr("baritone_client.automator.mining_compaction.compact_home_stacks", lambda *_: 0)
    assert upkeep.prepare_departure(client(raw), state()) is (case == "good")
    expected = [] if case in ("full", "deep") else ["wood"]
    assert calls == (expected + ["expand"] if case == "good" else expected)


def test_full_chest_partner_needs_no_second_open_before_expansion(home, monkeypatch):
    old, partner = (5, 71, 1), (5, 71, 2)
    home[1].custom_data["mining_storage"] = {"chest": list(old)}
    home[3].update({old: "minecraft:chest", partner: "minecraft:chest",
                    (5, 70, 5): "minecraft:polished_andesite", (6, 71, 5): "minecraft:oak_planks"})
    monkeypatch.setattr("baritone_client.common.chest_pairs.chest_partner", lambda *_: partner)
    monkeypatch.setattr(mining_storage, "_full", lambda _, cell: cell == old)
    home[6].bank = False
    assert not bank(home)  # no false credit when a deposit does not free slots
    assert home[1].custom_data["mining_storage"]["chest"] == [5, 71, 5]


def test_no_staging_slot_can_fall_back_to_banking_before_any_click():
    bot = Menu()
    for i in range(36, 45):
        bot.slots[i] = piece(i, 10)
    gear.consolidate_carried(bot, state(), HOME, 36)
    assert not bot.clicks
