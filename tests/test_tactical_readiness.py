from types import SimpleNamespace

import pytest

from baritone_client.automator import armor_upkeep
from baritone_client.common import combat_loadout


def item(name, slot, *, count=1, uses=None):
    result = {"id": f"minecraft:{name}", "slot": slot, "count": count}
    if uses is not None:
        result.update(max_damage=400, damage=400 - uses)
    return result


class KitTransport:
    def __init__(self, items, offhand=()):
        self.inventory = {"inventory": list(items), "offhand": list(offhand), "selected_slot": 0}
        self.calls = []

    def dispatch(self, command, params):
        self.calls.append((command, params))
        if command == "get_state":
            return {"health": 17.5, "food_level": 18}
        if command == "get_inventory":
            return {"data": self.inventory}
        if command == "select_slot":
            self.inventory["selected_slot"] = params["slot"]
        return {}


def test_readiness_uses_current_health_reserves_bow_and_ammunition():
    worn_sword = item("diamond_sword", 0, uses=9)
    durable_sword = item("stone_sword", 1, uses=100)
    bow = item("bow", 3, uses=54)
    transport = KitTransport(
        [worn_sword, durable_sword, item("bow", 2, uses=7), bow, item("spectral_arrow", 4, count=8)],
        [item("shield", 40, uses=120)],
    )
    readiness = combat_loadout.observe_combat_readiness(SimpleNamespace(transport=transport))

    assert (readiness.health, readiness.food_level, readiness.arrows) == (17.5, 18, 8)
    assert readiness.inventory_known
    assert readiness.shield_available and readiness.shield_equipped
    assert readiness.melee_weapon == durable_sword
    assert readiness.durable_melee_weapon == durable_sword
    assert readiness.bow == bow
    assert [command for command, _ in transport.calls] == ["get_state", "get_inventory"]


@pytest.mark.parametrize("sword_uses, spare, expected", [(9, True, 1), (9, False, 0), (90, True, 0), (None, True, 1), (None, False, 0)])
def test_weapon_selection_prefers_reserve_when_best_weapon_is_about_to_break(sword_uses, spare, expected):
    entries = [item("diamond_sword", 0, uses=sword_uses)]
    if spare:
        entries.append(item("stone_sword", 1, uses=100))
    transport = KitTransport(entries)
    assert combat_loadout.equip_best_weapon(SimpleNamespace(transport=transport))
    assert transport.inventory["selected_slot"] == expected


def test_readiness_distinguishes_unknown_inventory_from_current_empty_inventory():
    def dispatch(command, params):
        return {"success": False, "data": {"inventory": []}}

    client = SimpleNamespace(transport=SimpleNamespace(dispatch=dispatch))
    readiness = combat_loadout.observe_combat_readiness(client, {"health": 12, "food_level": 15})
    assert (readiness.health, readiness.food_level) == (12, 15)
    assert not readiness.inventory_known


@pytest.mark.parametrize("verified", [True, False])
def test_safe_armor_upkeep_restocks_shield_only_with_observed_result(monkeypatch, verified):
    transport = KitTransport([item("iron_ingot", 0), item("oak_planks", 1, count=6)])
    client = SimpleNamespace(transport=transport)
    monkeypatch.setattr(armor_upkeep, "equipped_pieces", lambda _client: 4)
    monkeypatch.setattr(armor_upkeep, "needs_freeze_boots", lambda _client: False)
    monkeypatch.setattr(armor_upkeep, "worn_out_pieces", lambda _client: [])
    monkeypatch.setattr("baritone_client.automator.weapon_upkeep.kit_gaps", lambda _client: [])
    monkeypatch.setattr("baritone_client.automator.weapon_upkeep.sword_upgrade_target", lambda _client: None)
    calls = []

    def craft(_client, recipe, count):
        calls.append((recipe, count))
        if verified:
            transport.inventory["inventory"].append(item("shield", 2, uses=336))
        return True

    monkeypatch.setattr(armor_upkeep, "craft", craft)
    safe = SimpleNamespace(health=20, safe_for_local_work=True)
    job = armor_upkeep.select_armor_opportunity(client, safe, True)
    assert job.target_item == combat_loadout.SHIELD
    assert armor_upkeep.run_opportunity(client, None, job)[0] is verified
    assert calls == [(combat_loadout.SHIELD, 1)]
    if verified:
        assert armor_upkeep.run_opportunity(client, None, job)[0] is False
        assert calls == [(combat_loadout.SHIELD, 1)]
    assert all(command == "get_inventory" for command, _ in transport.calls)


@pytest.mark.parametrize("invalid", [
    {"snapshot_valid": False}, {"status": "error"}, {"success": False}, {"complete": False},
])
def test_weapon_selection_rejects_advertised_stale_inventory(invalid):
    client = SimpleNamespace(transport=KitTransport([item("iron_sword", 0, uses=100)]))
    client.transport.inventory.update(invalid)

    assert not combat_loadout.equip_best_weapon(client)
    assert not combat_loadout.observe_combat_readiness(client).inventory_known
    assert all(route in {"get_inventory", "get_state"} for route, _ in client.transport.calls)
