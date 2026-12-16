from types import SimpleNamespace

import pytest

from baritone_client.automator import blaze_resupply
from baritone_client.automator.phases import nether_prep
from baritone_client.automator.state_manager import Phase
from baritone_client.common.tasks import PlayerDeathDetected


@pytest.fixture
def expedition(monkeypatch):
    state = SimpleNamespace(custom_data={}, payloads={Phase.NETHER_AND_BLAZE: {"blaze_rods": 6}})
    state.record_phase_payload = lambda phase, data: state.payloads.update({phase: data})
    bot = SimpleNamespace(dimension="minecraft:overworld", health=20, inventory={}, calls=[])

    def dispatch(route, params):
        assert route == "get_state"
        return {"dimension": bot.dimension, "health": bot.health}

    bot.transport = SimpleNamespace(dispatch=dispatch)
    monkeypatch.setattr(blaze_resupply, "get_inventory", lambda client: dict(client.inventory))

    def enter(*_):
        bot.calls.append("ward and entry")
        bot.dimension = "minecraft:the_nether"
        return True

    def leave(*_):
        bot.calls.append("return")
        bot.dimension = "minecraft:overworld"
        return True

    def hunt(_client, target_count, *, state):
        bot.calls.append(("hunt", target_count))
        bot.inventory["minecraft:blaze_rod"] = target_count
        return target_count

    handler = nether_prep.NetherAndBlazeHandler
    monkeypatch.setattr(handler, "_ensure_nether_readiness", lambda *_: bot.calls.append("kit") or True)
    monkeypatch.setattr(handler, "_prepare_portal", lambda *_: bot.calls.append("portal") or True)
    monkeypatch.setattr(handler, "_enter_nether", enter)
    monkeypatch.setattr(handler, "_locate_fortress", lambda *_: bot.calls.append("fortress") or True)
    monkeypatch.setattr(handler, "_return_to_overworld", leave)
    monkeypatch.setattr(nether_prep, "hunt_blazes", hunt)
    return bot, state


def test_resupply_recomputes_total_and_preserves_phase_history(expedition):
    bot, state = expedition
    blaze_resupply.request_resupply(state, 6)
    bot.inventory.update({"minecraft:ender_eye": 5, "minecraft:blaze_powder": 2,
                          "minecraft:blaze_rod": 1})
    assert not bot.calls
    assert blaze_resupply.service_resupply(bot, state) is None
    actions = [call for call in bot.calls if not (isinstance(call, tuple) and call[0] == "action_run")]
    assert actions == ["kit", "portal", "ward and entry", "fortress", ("hunt", 3), "return"]
    assert bot.inventory["minecraft:blaze_rod"] == 3
    assert bot.dimension == "minecraft:overworld"
    assert not blaze_resupply.pending(state)
    assert state.payloads == {Phase.NETHER_AND_BLAZE: {"blaze_rods": 6}}


@pytest.mark.parametrize("inventory", [
    {"minecraft:ender_eye": 12},
    {"minecraft:blaze_powder": 12},
    {"minecraft:blaze_rod": 6},
])
def test_no_departure_when_fresh_inventory_satisfies_request(expedition, inventory):
    bot, state = expedition
    blaze_resupply.request_resupply(state, 6)
    bot.inventory.update(inventory)
    assert blaze_resupply.service_resupply(bot, state) is None
    assert not blaze_resupply.pending(state)
    assert not bot.calls


def test_end_clears_pending_without_requesting_inventory(expedition, monkeypatch):
    bot, state = expedition
    blaze_resupply.request_resupply(state, 6)
    bot.dimension = "minecraft:the_end"
    monkeypatch.setattr(blaze_resupply, "get_inventory", lambda _: pytest.fail("inventory read"))
    assert blaze_resupply.service_resupply(bot, state) is None
    assert not blaze_resupply.pending(state)
    assert not bot.calls


def test_unknown_dimension_and_death_block_mutation(expedition):
    bot, state = expedition
    blaze_resupply.request_resupply(state, 6)
    bot.dimension = ""
    assert not blaze_resupply.service_resupply(bot, state).success
    bot.dimension = "minecraft:the_nether"
    bot.health = 0
    with pytest.raises(PlayerDeathDetected):
        blaze_resupply.service_resupply(bot, state)
    assert not bot.calls
    assert blaze_resupply.pending(state)


def test_partial_hunt_returns_and_uses_normal_failure_budget(expedition, monkeypatch):
    bot, state = expedition
    blaze_resupply.request_resupply(state, 6)

    def hunt(*_args, **_kwargs):
        bot.inventory["minecraft:blaze_rod"] = 2
        return 2

    monkeypatch.setattr(nether_prep, "hunt_blazes", hunt)
    assert not blaze_resupply.service_resupply(bot, state).success
    assert bot.calls[-1] == "return"
    assert bot.dimension == "minecraft:overworld"
    assert blaze_resupply.pending(state)


def test_return_requires_fresh_dimension_even_if_portal_reports_success(expedition, monkeypatch):
    bot, state = expedition
    blaze_resupply.request_resupply(state, 6)
    bot.dimension = "minecraft:the_nether"
    bot.inventory["minecraft:blaze_rod"] = 6
    handler = nether_prep.NetherAndBlazeHandler
    with monkeypatch.context() as portal:
        portal.setattr(handler, "_return_to_overworld", lambda *_: True)
        assert not blaze_resupply.service_resupply(bot, state).success
        assert blaze_resupply.pending(state)
    assert blaze_resupply.service_resupply(bot, state) is None
    assert bot.calls[-1] == "return"
    assert not blaze_resupply.pending(state)


def test_readiness_failure_does_not_run_portal_or_hunt(expedition, monkeypatch):
    bot, state = expedition
    blaze_resupply.request_resupply(state, 6)
    monkeypatch.setattr(nether_prep.NetherAndBlazeHandler, "_ensure_nether_readiness", lambda *_: False)
    assert not blaze_resupply.service_resupply(bot, state).success
    assert bot.calls == [("action_run", "Verify Nether expedition loadout")]
    assert blaze_resupply.pending(state)
