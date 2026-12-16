from types import SimpleNamespace

import pytest

from baritone_client.automator.phases import nether_prep
from baritone_client.automator.phases.nether_prep import NetherAndBlazeHandler
from baritone_client.common.combat_loadout import SHIELD, equip_expedition_shield
from baritone_client.common.tasks import PlayerDeathDetected, SurvivalRecoveryRequired


def shield(slot, damage):
    return {"id": SHIELD, "slot": slot, "count": 1, "max_damage": 336, "damage": damage}


class ShieldTransport:
    def __init__(self, carried, offhand, *, swap=True, failure=None):
        self.carried = carried
        self.offhand = offhand
        self.swap = swap
        self.failure = failure
        self.clicks = []

    def dispatch(self, command, params):
        if command == "get_inventory":
            return {"data": {"inventory": self.carried, "offhand": self.offhand}}
        assert command == "inventory_click"
        self.clicks.append(params)
        if self.swap:
            self.offhand = [shield(40, 0)]
        if self.failure:
            raise self.failure
        return {"success": self.swap}


@pytest.mark.parametrize("swap", [True, False])
@pytest.mark.parametrize("failure", [None, TimeoutError("No acknowledgement")])
def test_expedition_shield_selects_exact_fresh_spare_and_verifies_offhand(swap, failure):
    transport = ShieldTransport(
        [shield(0, 335), shield(8, 0)], [shield(40, 335)], swap=swap, failure=failure
    )
    assert equip_expedition_shield(SimpleNamespace(transport=transport)) is swap
    assert transport.clicks == [{"slot": 44, "type": "SWAP", "button": 40, "sync_id": 0}]


@pytest.mark.parametrize("observed", [True, False])
def test_expedition_provisions_one_replacement_for_worn_offhand(monkeypatch, observed):
    transport = ShieldTransport([], [shield(40, 335)])
    client = SimpleNamespace(transport=transport)
    handler = NetherAndBlazeHandler()
    calls = []

    def provision(_client, _state, item, iron, *, force_replacement):
        calls.append((item, iron, force_replacement))
        if observed:
            transport.carried.append(shield(12, 0))
        return True

    monkeypatch.setattr(handler, "_provision_iron_gear", provision)
    assert handler._ensure_expedition_shield(client, None) is observed
    assert calls == [(SHIELD, 1, True)]


def test_expedition_shield_defers_mutation_on_missing_durability(monkeypatch):
    unknown = shield(40, 0)
    del unknown["damage"]
    transport = ShieldTransport([], [unknown])
    client = SimpleNamespace(transport=transport)
    handler = NetherAndBlazeHandler()

    def unexpected(*args, **kwargs):
        pytest.fail("shield provisioning requires fresh inventory evidence")

    monkeypatch.setattr(handler, "_provision_iron_gear", unexpected)
    assert not handler._ensure_expedition_shield(client, None)
    assert not transport.clicks


def test_expedition_shield_keeps_durable_offhand():
    transport = ShieldTransport([], [shield(40, 0)])
    assert equip_expedition_shield(SimpleNamespace(transport=transport))
    assert not transport.clicks


@pytest.mark.parametrize("interruption", [PlayerDeathDetected, SurvivalRecoveryRequired])
def test_expedition_shield_propagates_survival_interruption(interruption):
    transport = ShieldTransport([], [shield(40, 335)], swap=False, failure=interruption("stop"))
    transport.carried.append(shield(12, 0))
    with pytest.raises(interruption):
        equip_expedition_shield(SimpleNamespace(transport=transport))


def test_expedition_loadout_checks_food_before_mutating_shield(monkeypatch):
    transport = ShieldTransport([shield(12, 0)], [])
    client = SimpleNamespace(transport=transport)
    snapshot = {"health": 20, "food_level": 20}

    monkeypatch.setattr(nether_prep, "has_full_armor", lambda *_a, **_k: True)
    monkeypatch.setattr(nether_prep, "has_durable_full_armor", lambda *_a, **_k: True)
    monkeypatch.setattr(nether_prep, "_emergency_food_count", lambda *_a: 5)
    monkeypatch.setattr(nether_prep, "equip_best_weapon", lambda *_a: True)
    assert not NetherAndBlazeHandler._nether_loadout_ready(client, snapshot)
    assert not transport.clicks
