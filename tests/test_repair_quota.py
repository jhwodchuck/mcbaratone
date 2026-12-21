"""A repair load still requires a real positive collection and return."""

from types import SimpleNamespace

import pytest

from baritone_client.automator import iron_stockpile, mining_gates, pearl_armor_kit


@pytest.mark.parametrize("active,raw,stock,missing,normal,expected", [
    (True, 0, 3, 7, 48, 4),
    (True, 1, 3, 7, 48, 3),
    (True, 1, 3, 7, 2, 2),
    (True, 0, 7, 7, 48, 48),
    (True, 0, 2, None, 48, 48),
    (False, 0, 2, 7, 48, 48),
])
def test_quota(monkeypatch, active, raw, stock, missing, normal, expected):
    state = SimpleNamespace(custom_data={"pearl_gear_resupply": active})
    monkeypatch.setattr(iron_stockpile, "_count", lambda *_: stock)
    monkeypatch.setattr(pearl_armor_kit, "gaps", lambda _: {"minecraft:iron_leggings": missing} if missing else None)
    assert mining_gates.repair_quota(None, state, raw, normal) == expected
