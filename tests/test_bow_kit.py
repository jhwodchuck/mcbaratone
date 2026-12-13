"""A fully armoured bot crafts a bow and arrows from home storage."""

from types import SimpleNamespace

import pytest

from baritone_client.automator import armor_upkeep, bow_kit, iron_stockpile
from baritone_client.automator.local_opportunity import OpportunityKind

HOME = (10, 64, 20)


class _Bot:
    def __init__(self, items):
        self.items = [dict(i) for i in items]
        self.transport = SimpleNamespace(dispatch=self.dispatch)

    def dispatch(self, route, _payload):
        if route == "get_inventory":
            return {"inventory": [dict(i, slot=n) for n, i in enumerate(self.items)]}
        return {}

    def count(self, item_id):
        return sum(i["count"] for i in self.items if i["id"] == item_id)

    def add(self, item_id, count, **extra):
        self.items.append(dict({"id": item_id, "count": count}, **extra))

    def take(self, item_id, count):
        for item in self.items:
            if item["id"] == item_id and count:
                used = min(item["count"], count)
                item["count"] -= used
                count -= used
        self.items = [i for i in self.items if i["count"] > 0]


def _bow(uses):
    return {"id": "minecraft:bow", "count": 1, "damage": 384 - uses, "max_damage": 384}


ARROWS = {"id": "minecraft:arrow", "count": 16}
STICKS = {"id": "minecraft:stick", "count": 6}


@pytest.fixture
def home(monkeypatch):
    """Home storage holding A1's 2026-12-13 materials."""
    stored = {"minecraft:string": 20, "minecraft:feather": 4, "minecraft:flint": 18}
    monkeypatch.setattr(bow_kit, "banked", lambda _c, _s, item: stored.get(item, 0))
    monkeypatch.setattr("baritone_client.automator.armor_recovery._home", lambda _s: HOME)
    monkeypatch.setattr(armor_upkeep, "equipped_pieces", lambda _c: 4)
    return stored


SIGNALS = SimpleNamespace(safe_for_local_work=True)


def test_live_a1_kit_wants_a_bow_but_not_arrows(home):
    bot = _Bot([ARROWS, STICKS])
    assert bow_kit.kit_needs(bot, None) == (True, False)
    offer = bow_kit.select_bow_kit(bot, None, SIGNALS, True)
    assert offer.kind is OpportunityKind.BOW_KIT and offer.reason == "craft a bow from home storage"


@pytest.mark.parametrize("items,stored,needs", [
    ([_bow(100), ARROWS], {}, (False, False)),
    ([_bow(bow_kit.BOW_MIN_USES), ARROWS], {"minecraft:string": 3}, (True, False)),
    ([_bow(bow_kit.BOW_MIN_USES + 1), ARROWS], {"minecraft:string": 3}, (False, False)),
    ([], {"minecraft:string": 2}, (False, False)),
    ([{"id": "minecraft:string", "count": 1}], {"minecraft:string": 2}, (True, False)),
    ([_bow(100), dict(ARROWS, count=15)], {"minecraft:feather": 1, "minecraft:flint": 1}, (False, True)),
    ([_bow(100), dict(ARROWS, count=15)], {"minecraft:feather": 1}, (False, False)),
])
def test_needs_follow_bow_wear_arrow_count_and_materials(monkeypatch, items, stored, needs):
    monkeypatch.setattr(bow_kit, "banked", lambda _c, _s, item: stored.get(item, 0))
    assert bow_kit.kit_needs(_Bot(items), None) == needs


@pytest.mark.parametrize("worn,safe,ready", [(3, True, True), (4, False, True), (4, True, False)])
def test_never_offered_unarmoured_unsafe_or_on_cooldown(home, monkeypatch, worn, safe, ready):
    monkeypatch.setattr(armor_upkeep, "equipped_pieces", lambda _c: worn)
    assert bow_kit.select_bow_kit(_Bot([STICKS]), None, SimpleNamespace(safe_for_local_work=safe), ready) is None


@pytest.fixture
def crafting(home, monkeypatch):
    bot = _Bot([dict(ARROWS, count=4), dict(STICKS, count=2), {"id": "minecraft:oak_planks", "count": 8}])
    log = []

    def withdraw(_c, _s, item, wanted, **_kw):
        moved = min(home.get(item, 0), wanted - bot.count(item))
        if moved > 0:
            home[item] -= moved
            bot.add(item, moved)
            log.append(("withdraw", item, moved))

    def craft(_c, item, count):
        log.append(("craft", item, count))
        if item == "minecraft:stick":
            bot.take("minecraft:oak_planks", 2); bot.add(item, 4)
        elif item == "minecraft:bow":
            bot.take("minecraft:stick", 3); bot.take("minecraft:string", 3); bot.add(item, 1, damage=0, max_damage=384)
        elif item == "minecraft:arrow":
            for part in ("minecraft:stick", "minecraft:feather", "minecraft:flint"):
                bot.take(part, 1)
            bot.add(item, 4)
        return True

    monkeypatch.setattr("baritone_client.common.home_respawn.withdraw_from_home_containers", withdraw)
    monkeypatch.setattr("baritone_client.common.inventory.craft", craft)
    monkeypatch.setattr(iron_stockpile, "_near", lambda *_a: True)
    return bot, log


def test_run_crafts_a_bow_and_arrows_from_storage(crafting):
    bot, log = crafting
    ok, detail, before, after = bow_kit.run_bow_kit(bot, None)
    assert ok and (before, after) == (4, 100 + 20)
    assert detail == "bow kit: now carrying bow, 20 arrows"
    assert ("withdraw", "minecraft:string", 3) in log
    assert [e for e in log if e[:2] == ("craft", "minecraft:arrow")] == [("craft", "minecraft:arrow", 4)] * 4
    assert bot.count("minecraft:feather") == 0


def test_run_reports_no_progress_when_crafting_fails(crafting, monkeypatch):
    bot, _log = crafting
    monkeypatch.setattr("baritone_client.common.inventory.craft", lambda *_a: False)
    ok, detail, before, after = bow_kit.run_bow_kit(bot, None)
    assert not ok and before == after == 4
    assert detail == "bow kit: crafting did not improve the bow or arrows"


def test_run_needs_to_reach_home_first(crafting, monkeypatch):
    bot, log = crafting
    monkeypatch.setattr(iron_stockpile, "_near", lambda *_a: False)
    monkeypatch.setattr(iron_stockpile, "_walk_home", lambda *_a: False)
    assert bow_kit.run_bow_kit(bot, None)[:2] == (False, "bow kit: could not get home")
    assert log == []
