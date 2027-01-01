"""Offline player grid simulation with observed SWAP and QUICK_MOVE effects."""

from copy import deepcopy
from types import SimpleNamespace as NS

import pytest

from baritone_client.automator import gear_recycling as gear

HELMET = "minecraft:iron_helmet"
PICK = "minecraft:stone_pickaxe"
HOME = (0, 70, 0)


def empty(i):
    return dict(slot=i, id=gear.AIR, count=0)


def piece(i, damage, item=HELMET):
    return dict(slot=i, id=item, name=item, display_name=item[10:].replace("_", " ").title(),
                count=1, max_count=1, damage=damage, max_damage=gear.DURABILITY[item],
                components={}, enchantments=[], stored_enchantments=[], plain_for_repair=True)


class Menu:
    def __init__(self):
        self.transport = self
        self.slots = [empty(i) for i in range(46)]
        self.slots[5] = piece(5, 6)
        self.slots[10] = piece(10, 120)
        self.slots[11] = piece(11, 125)
        self.clicks = []
        self.mode = None
        self.chest = None

    def dispatch(self, command, payload):
        if command == "get_inventory":
            return dict(selected_slot=0)
        if command == "get_state":
            return dict(is_dead=False, dimension=gear.OVERWORLD, health=20, food_level=19,
                        is_on_ground=True, is_pathing=False, block_position=dict(zip("xyz", HOME)))
        if command == "get_screen":
            if self.chest is not None:
                pack = [dict(s, slot=i) for i, s in enumerate(self.slots[9:45], 27)]
                return dict(type="ChestMenu", sync_id=6, cursor_empty=True,
                            slots=deepcopy(self.chest + pack), total_slots=63)
            return dict(type="InventoryMenu", sync_id=0, cursor_empty=self.mode != "cursor",
                        slots=deepcopy(self.slots), total_slots=46)
        if command == "close_screen":
            self.chest = None
            return {}
        assert command == "inventory_click"
        self.clicks.append(payload)
        i = payload["slot"]
        if self.chest is not None:
            assert payload["sync_id"] == 6 and payload["type"] == "QUICK_MOVE"
            self.slots[10+i] = dict(self.chest[i], slot=10+i)
            self.chest[i] = empty(i)
            return {"clicked": True}
        assert payload["sync_id"] == 0
        if self.mode == "timeout":
            raise TimeoutError
        if self.mode == "noop":
            return {"clicked": True}
        if payload["type"] == "SWAP":
            hot = 36 + payload["button"]
            assert hot != 36
            s = self.slots
            s[hot], s[i] = dict(s[i], slot=hot), dict(s[hot], slot=i)
            if s[1]["count"] and s[2]["count"] and self.mode != "missing_preview":
                s[0] = piece(0, 30 if self.mode != "bad_output" else 130, s[1]["id"])
            else:
                s[0] = empty(0)
            return {"clicked": True}
        assert i == 0 and payload["type"] == "QUICK_MOVE"
        if self.mode != "no_result":
            self.slots[12] = dict(self.slots[0], slot=12)
        self.slots[:3] = [empty(i) for i in range(3)]
        return {"clicked": True}


@pytest.fixture
def case(monkeypatch):
    monkeypatch.setattr(gear, "emit_diagnostic", lambda *_a, **_k: None)
    monkeypatch.setattr(gear.time, "sleep", lambda *_: None)
    return Menu(), NS(custom_data={"base_location": HOME})


def test_carried_pair_full_hotbar_keeps_equipped_and_restores_hotbar(case):
    bot, state = case
    for i in range(36, 45):
        bot.slots[i] = dict(slot=i, id="minecraft:cobblestone", count=20, max_count=64)
    old = deepcopy(bot.slots)
    signals = NS(safe_for_local_work=True, dimension=gear.OVERWORLD, position=HOME, inventory={HELMET: 2})
    assert not gear.select_gear_recycling(bot, state, signals, False)
    assert gear.select_gear_recycling(bot, state, signals, True).score == 165
    ok, _, before, after = gear.run_gear_recycling(bot, state)
    assert ok and (before, after) == (0, 1)
    assert bot.slots[12] == piece(12, 30)
    assert bot.slots[5:9] == old[5:9] and bot.slots[36:] == old[36:]


def test_retired_picks_need_usable_replacement(case):
    bot, state = case
    bot.slots[10], bot.slots[11] = piece(10, 125, PICK), piece(11, 120, PICK)
    assert not gear.run_gear_recycling(bot, state)[0] and not bot.clicks
    bot.slots[36] = piece(36, 4, "minecraft:iron_pickaxe")
    assert gear.run_gear_recycling(bot, state)[0]
    assert bot.slots[36]["damage"] == 4


@pytest.mark.parametrize("changes", [
    {"enchantments": ["fortune"]}, {"stored_enchantments": ["binding"]}, {"components": {"x": 1}},
    {"plain_for_repair": False}, {"plain_for_repair": None}, {"damage": 0}, {"damage": 80},
    {"display_name": "Keepsake"}, {"max_damage": 300}, {"damage": 164.5},
])
def test_keep_usable_special_and_uncertain_items(case, changes):
    bot, state = case
    bot.slots[10].update(changes)
    assert not gear.run_gear_recycling(bot, state)[0]
    assert not bot.clicks


@pytest.mark.parametrize("mode,clicks", [("cursor", 0), ("timeout", 1), ("noop", 1),
                                          ("no_result", 5)])
def test_unverified_state_no_retry_or_success(case, mode, clicks):
    bot, state = case
    bot.mode = mode
    assert not gear.run_gear_recycling(bot, state)[0]
    assert len(bot.clicks) == clicks


@pytest.mark.parametrize("mode", ["missing_preview", "bad_output"])
@pytest.mark.parametrize("full", [True, False])
def test_confirmed_invalid_preview_restores_both_items(case, mode, full):
    bot, state = case
    bot.mode = mode
    if full:
        for i in range(36, 45):
            bot.slots[i] = dict(slot=i, id="minecraft:torch", count=5, max_count=64)
    original = deepcopy(bot.slots)
    assert not gear.run_gear_recycling(bot, state)[0]
    assert bot.slots == original
    assert len(bot.clicks) == (12 if full else 8)
    assert all(click["type"] == "SWAP" for click in bot.clicks)


def test_staging_preflight_prevents_partial_grid(case):
    bot, state = case
    for i in range(36, 45):
        bot.slots[i] = piece(i, 10)
    pair = [piece(37, 110), bot.slots[10]]
    bot.slots[37] = pair[0]
    with pytest.raises(ValueError, match="no_staging_slot"):
        gear._combine(bot, bot.slots, 36, pair)
    assert not bot.clicks


@pytest.mark.parametrize("protected", [True, False])
def test_chest_inputs_verified_and_possible_player_half_excluded(case, monkeypatch, protected):
    bot, state = case
    state.checkpoint_dir = "fixture"
    bot.slots[10], bot.slots[11] = empty(10), empty(11)
    record = dict(x=2, y=70, z=1, container_type="minecraft:chest", dimension=gear.OVERWORLD,
                  purpose="general_storage", capacity_slots=27, occupied_slots=2)
    rows = [record]
    if protected:
        rows.append(dict(record, x=3, metadata_json={"player_owned": True}))
    catalog = NS(list_containers=lambda: rows, container_inventory=lambda *_a, **_k: {HELMET: 2})
    monkeypatch.setattr(gear, "catalog_for", lambda *_: catalog)
    observations = []

    def opened(client, pos, **kwargs):
        assert not protected
        client.chest = [piece(0, 120), piece(1, 130)] + [empty(i) for i in range(2, 27)]
        return client.dispatch("get_screen", {})

    monkeypatch.setattr(gear, "open_verified_container", opened)
    monkeypatch.setattr(gear, "observe_open_container", lambda c, p, s, **kw: observations.append(s))
    assert gear.run_gear_recycling(bot, state)[0] == (not protected)
    if protected:
        assert not bot.clicks
    else:
        assert bot.slots[12] == piece(12, 30)
        assert len(observations) == 1 and observations[0]["slots"][:2] == [empty(0), empty(1)]


@pytest.mark.parametrize("carried", [True, False])
def test_departure_space_only_combines_carried_pairs(case, monkeypatch, carried):
    bot, state = case
    state.checkpoint_dir = "fixture"
    state.custom_data["pearl_return_for_space"] = True
    if not carried:
        bot.slots[10], bot.slots[11] = empty(10), empty(11)
    signals = NS(safe_for_local_work=True, dimension=gear.OVERWORLD, position=HOME, inventory={})
    monkeypatch.setattr(gear, "_stores", lambda *_: pytest.fail("storage lookup"))
    monkeypatch.setattr(gear, "_withdraw", lambda *_: pytest.fail("storage withdrawal"))
    assert bool(gear.select_gear_recycling(bot, state, signals, True)) is carried
    assert gear.run_gear_recycling(bot, state)[0] is carried


@pytest.mark.parametrize("case_name", ["pair", "equipped_missing", "enchanted", "usable", "unknown"])
def test_recycle_worn_copper_backups_only_beside_worn_piece(case, case_name):
    bot, state = case
    item = "minecraft:copper_boots"
    bot.slots[8] = piece(8, 110, item)
    for i in (10, 11):
        bot.slots[i] = piece(i, 115, item)
    if case_name == "equipped_missing":
        bot.slots[8] = empty(8)
    elif case_name == "enchanted":
        bot.slots[10]["enchantments"] = ["protection"]
    elif case_name == "usable":
        bot.slots[10]["damage"] = 50
    elif case_name == "unknown":
        del bot.slots[10]["plain_for_repair"]
    old = deepcopy(bot.slots)
    if case_name != "pair":
        assert not gear._candidate(bot.slots, 36, state)
        return
    assert not gear._candidate(bot.slots, 10, state)
    assert gear.run_gear_recycling(bot, state)[0]
    assert bot.slots[5:9] == old[5:9]
    assert bot.slots[12] == piece(12, 30, item)


@pytest.mark.parametrize("best,damage,plain,moved", [
    (96, 64, True, True), (96, 99, True, False), (95, 64, True, False),
    (95, 35, True, True), (96, 64, False, False),
])
def test_stored_escape_pick_requires_durable_pair(case, monkeypatch, best, damage, plain, moved):
    from baritone_client.common import escape_kit as kit, storage_reconcile

    bot, state = case
    state.checkpoint_dir = "fixture"
    bot.slots[10], bot.slots[11] = empty(10), empty(11)
    monkeypatch.setattr(storage_reconcile, "home_sources", lambda *_, **kw: [(2, 70, 1)])
    monkeypatch.setattr(kit, "_home", lambda *_: True)
    monkeypatch.setattr(kit, "emit_diagnostic", lambda *a, **kw: None)
    monkeypatch.setattr(kit, "_snapshot", lambda c: {"picks": 1 + len(c.clicks)})
    monkeypatch.setattr(gear, "observe_open_container", lambda *a, **kw: None)

    def opened(client, pos, **kwargs):
        client.chest = [piece(0, 100, PICK), dict(piece(1, damage, PICK), plain_for_repair=plain)]
        client.chest.extend(empty(i) for i in range(2, 27))
        return client.dispatch("get_screen", {})

    monkeypatch.setattr(gear, "open_verified_container", opened)
    pack = kit._stored_pick(bot, state, HOME, {"picks": 1, "best_pick_uses": best})
    assert pack["picks"] == 1 + int(moved)
    assert bot.chest is None and len(bot.clicks) == int(moved)
    if moved:
        assert bot.slots[11]["damage"] == damage
