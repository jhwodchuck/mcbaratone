"""Surface mining preparation must respect shared home workstation decisions."""

from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from baritone_client.automator.phases import iron_age, iron_age_provisioning
from baritone_client.common import inventory


def _client(y):
    live = {"dimension": "minecraft:overworld", "block_position": {"x": 2, "y": y, "z": 1}}
    return SimpleNamespace(
        _automation_state=SimpleNamespace(custom_data={"base_location": [0, 65, 0]}),
        transport=SimpleNamespace(dispatch=lambda route, _: live if route == "get_state" else {}),
    )


@pytest.mark.parametrize("opened", [True, False])
def test_home_mining_never_falls_back_to_untracked_table(monkeypatch, opened):
    client = _client(65)
    handler = iron_age.FoodAndIronHandler()
    monkeypatch.setattr(handler, "_reserve_inventory_space", lambda *_a, **_k: True)
    shared = Mock(return_value=opened)
    close = Mock()
    monkeypatch.setattr(inventory, "_open_manual_crafting_table", shared)
    monkeypatch.setattr(iron_age, "_safe_close_screen", close)
    monkeypatch.setattr(
        iron_age_provisioning, "mining_workstation_targets",
        lambda *_: pytest.fail("home must never use mine-only table placement"),
    )

    assert handler._ensure_mining_workstation(client) is opened
    shared.assert_called_once_with(client)
    assert close.call_count == int(opened)


def test_deep_mine_still_uses_local_table(monkeypatch):
    client = _client(-34)
    handler = iron_age.FoodAndIronHandler()
    monkeypatch.setattr(handler, "_reserve_inventory_space", lambda *_a, **_k: True)
    monkeypatch.setattr(
        inventory, "_open_manual_crafting_table",
        lambda *_: pytest.fail("deep mining must not navigate home"),
    )
    nearby = (1, -34, 2)
    monkeypatch.setattr(
        iron_age_provisioning, "mining_workstation_targets",
        lambda *_: (nearby, None),
    )
    local = Mock(return_value=True)
    monkeypatch.setattr(iron_age.harness_ops, "ensure_crafting_table_open", local)
    monkeypatch.setattr(iron_age, "_safe_close_screen", Mock())

    assert handler._ensure_mining_workstation(client)
    local.assert_called_once_with(client, table_pos=nearby)
