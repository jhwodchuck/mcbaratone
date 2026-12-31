"""Home-only expedition protection can proceed while food is still short."""

from collections import Counter
from types import SimpleNamespace

import pytest

from baritone_client.automator import armor_upkeep as upkeep, pearl_armor_kit as kit
from baritone_client.automator.adaptive_scheduler import GameSignals
from baritone_client.common import escape_kit
from baritone_client.common.tasks import PlayerDeathDetected


HOME = (0, 64, 0)
LOG = "minecraft:birch_log"
BOOTS = "minecraft:iron_boots"


@pytest.fixture
def home(monkeypatch):
    state = SimpleNamespace(custom_data={"base_location": HOME, kit.KEY: True})
    pack = Counter({kit.IRON: 1, "planks": 4, "free": 10})
    missing = {BOOTS: 4, kit.SHIELD: 1}
    client = SimpleNamespace()
    signals = GameSignals(observed=True, inventory_observed=True, entities_observed=True,
                          dimension="minecraft:overworld", health=20, food=20, position=HOME,
                          inventory={kit.IRON: 1}, free_pack_slots=10)
    calls = []

    def fetch(c, s, anchor, items, target):
        if LOG in items:
            assert target == 3
            pack.update({LOG: 3, "logs": 3})
        return True

    def boards(c, item):
        assert item == "minecraft:birch_planks"
        pack.subtract({LOG: 1, "logs": 1})
        pack["planks"] += 4
        return True

    def craft(c, item):
        calls.append(item)
        if item == kit.SHIELD:
            assert pack["planks"] >= 14
            pack["planks"] -= 6
        pack[kit.IRON] -= missing[item]
        return True

    catalog = SimpleNamespace(find_item=lambda item: [
        dict(dimension="minecraft:overworld", x=1, y=64, z=0, count=3)] if item == LOG else [])
    monkeypatch.setattr("baritone_client.automator.station_supplies._Stock", lambda _: catalog)
    monkeypatch.setattr(kit, "gaps", lambda _: dict(missing))
    monkeypatch.setattr(escape_kit, "_home", lambda *_: True)
    monkeypatch.setattr(escape_kit, "_fetch", fetch)
    monkeypatch.setattr(escape_kit, "_snapshot", lambda _: pack.copy())
    monkeypatch.setattr(kit.crafting_grid, "craft_planks", boards)
    monkeypatch.setattr(kit, "_craft", craft)
    monkeypatch.setattr(kit, "equip_expedition_shield", lambda c: missing.pop(kit.SHIELD))
    monkeypatch.setattr(kit.inventory, "equip_best_armor", lambda c: None)
    monkeypatch.setattr(upkeep, "equipped_pieces", lambda _: 1)
    monkeypatch.setattr(upkeep, "needs_freeze_boots", lambda _: False)
    monkeypatch.setattr("baritone_client.automator.copper_supply.restock_opportunity", lambda *_: None)
    return SimpleNamespace(client=client, state=state, signals=signals, calls=calls, pack=pack,
                           missing=missing, catalog=catalog)


def test_shield_from_managed_logs_during_food_hold(home):
    h = home
    job = upkeep.select_armor_opportunity(h.client, h.signals, True, h.state)
    assert job.target_item == "pearl_protection"
    assert upkeep.run_opportunity(h.client, h.state, job)[0]
    assert h.calls == [kit.SHIELD] and h.pack["planks"] >= 8
    assert h.state.custom_data[kit.KEY] is True


@pytest.mark.parametrize("failure", ["unsafe", "stock", "transfer", "delta", "equip", "unknown"])
def test_no_credit_from_unverified_shield(home, monkeypatch, failure):
    h = home
    if failure == "unsafe":
        monkeypatch.setattr(escape_kit, "_home", lambda *_: False)
    elif failure == "stock":
        monkeypatch.setattr(h.catalog, "find_item", lambda _: [])
    elif failure == "transfer":
        monkeypatch.setattr(escape_kit, "_fetch", lambda *_: True)
    elif failure == "delta":
        monkeypatch.setattr(kit.crafting_grid, "craft_planks", lambda *_: True)
    elif failure == "equip":
        monkeypatch.setattr(kit, "equip_expedition_shield", lambda _: True)
    else:
        monkeypatch.setattr(kit, "gaps", lambda _: None)
    assert not kit.local_repair(h.client, h.state)[0]
    assert h.calls == ([kit.SHIELD] if failure == "equip" else [])
    assert h.state.custom_data[kit.KEY] is True


def test_upgrade_one_piece_without_waiting_for_entire_set(home, monkeypatch):
    h = home
    h.pack[kit.IRON] = 4
    h.missing.pop(kit.SHIELD)
    h.missing["minecraft:iron_chestplate"] = 8
    monkeypatch.setattr(kit.inventory, "equip_best_armor",
                        lambda _: h.missing.pop(BOOTS) if h.calls else None)
    assert kit.local_repair(h.client, h.state)[0]
    assert h.calls == [BOOTS]
    assert h.state.custom_data[kit.KEY] is True


def test_available_iron_not_blocked_by_missing_furnace(home, monkeypatch):
    h = home
    h.pack[kit.IRON] = 4
    h.missing.pop(kit.SHIELD)
    h.missing["minecraft:iron_chestplate"] = 8
    monkeypatch.setattr(kit.inventory, "count_item", lambda c, i: h.pack[i])
    monkeypatch.setattr(kit, "_smelt", lambda *_: pytest.fail("already funded"))
    kit._replenish(h.client, h.state, HOME, h.missing)
    assert h.calls == [BOOTS]


def test_death_interrupts_repair(home, monkeypatch):
    def died(*_):
        raise PlayerDeathDetected("death")

    monkeypatch.setattr(escape_kit, "_home", died)
    with pytest.raises(PlayerDeathDetected):
        kit.local_repair(home.client, home.state)


def test_stored_wood_hint_cannot_displace_funded_armor(home):
    home.pack[kit.IRON] = 4
    assert kit._repair_target(home.client, home.state, HOME) == BOOTS
    home.pack["planks"] = 14
    assert kit._repair_target(home.client, home.state, HOME) == kit.SHIELD
