"""Offline mob tactic ordering; action-specific authorization remains separate."""

import pytest

from baritone_client.common.mob_tactics import preferred_evade_alternatives


@pytest.mark.parametrize("mob", ["skeleton", "minecraft:witch", "blaze", "ghast", "phantom"])
def test_ranged_mobs_prefer_ranged_or_cover(mob):
    assert preferred_evade_alternatives(mob) == ("ranged", "cover", "shield_guard")


@pytest.mark.parametrize("mob", ["arrow", "minecraft:spectral_arrow", "trident"])
def test_blockable_projectiles_prefer_guard(mob):
    assert preferred_evade_alternatives(mob) == ("shield_guard",)


@pytest.mark.parametrize("mob", ["fireball", "dragon_fireball", "wither_skull", "wind_charge"])
def test_explosive_projectiles_never_prefer_shield(mob):
    assert preferred_evade_alternatives(mob) == ()


def test_creeper_never_prefers_close_approach():
    assert preferred_evade_alternatives("minecraft:creeper") == ("ranged",)


@pytest.mark.parametrize("mob", ["zombie", "husk", "minecraft:spider", "drowned"])
def test_existing_melee_enemy_ranged_options_preserved(mob):
    assert preferred_evade_alternatives(mob) == ("ranged", "shield_guard")


@pytest.mark.parametrize("mob", ["warden", "ender_dragon", "wither", "hoglin", "piglin_brute", "enderman", "custom:unknown", None])
def test_high_risk_or_unknown_mobs_retain_escape_policy(mob):
    assert preferred_evade_alternatives(mob) == ()
