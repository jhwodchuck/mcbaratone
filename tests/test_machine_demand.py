"""A machine shortfall must drive safe mining, never a partial build."""

from collections import Counter
from types import SimpleNamespace

import pytest

from baritone_client.automator import machine_materials as m
from baritone_client.common import incidental_ores as ores, material_needs as needs
from tests.test_machine_materials import CANE, CRAFTER, items

DUST = "minecraft:redstone"


def configured():
    return SimpleNamespace(custom_data={
        "cane_machine": {"enabled": True, "origin": [1, 70, 1]},
        "crafter_machine": {"enabled": True, "origin": [7, 70, 1], "recipe": "gold_ingot"},
    })


def test_mining_demand_tracks_remaining_construction():
    state = configured()
    assert needs.build_costs(state) == {"redstone": 7, "iron": 10}
    assert needs.iron_goal(state) == m.LOW_STOCK + 10
    state.custom_data["crafter_machine"]["enabled"] = False
    assert needs.iron_goal(state) == m.LOW_STOCK + 6
    state.custom_data["cane_machine"]["placed"] = 6
    assert needs.build_costs(state) == {"redstone": 1, "iron": 5}
    state.custom_data["cane_machine"]["placed"] = 10
    assert not needs.iron_goal(state)
    assert not needs.build_costs(state)["redstone"]


def test_dust_only_with_a_machine_an_iron_pick_and_a_deficit(monkeypatch):
    state = configured()
    monkeypatch.setattr("baritone_client.common.inventory.count_item", lambda *_: 3)
    supply = {DUST: 3}
    monkeypatch.setattr("baritone_client.common.piglin_ward._banked_near_home", lambda *_: 999)
    monkeypatch.setattr(m, "_base_anchor", lambda *_: (1, 70, 1))
    monkeypatch.setattr(m, "_sources", lambda *_: {DUST: (supply[DUST], (2, 70, 2))})
    blocks = {"minecraft:redstone_ore", "minecraft:deepslate_redstone_ore"}
    assert all(ores.needs_iron_tier(block) for block in blocks)
    assert not ores.wanted_ores(None, state, iron_tier=False) & blocks
    assert blocks <= ores.wanted_ores(None, state, iron_tier=True)
    supply[DUST] += 1
    assert not ores.wanted_ores(None, state, iron_tier=True) & blocks


@pytest.mark.parametrize("bill,iron,dust", [(CANE, 6, 4), (CRAFTER, 10, 3)])
def test_shortages_are_complete_and_subtract_stock_before_missing(bill, iron, dust):
    missing = Counter()
    with pytest.raises(ValueError, match="missing_"):
        m._plan(items(iron_ingot=2), bill, {DUST: (1, None)}, shortages=missing)
    assert missing[DUST] == dust - 1
    assert missing[m.IRON] == m.LOW_STOCK + iron - 2
    assert needs.supplier(DUST) == "incidental_mining"
    assert needs.supplier("minecraft:sugar_cane") == "starter_cane"


def test_missing_ingredients_reported_without_withdrawing_or_crafting(monkeypatch):
    diagnostics = []
    monkeypatch.setattr(m.bench, "available_pack", lambda _: [])
    monkeypatch.setattr(m, "_base_anchor", lambda _: (1, 70, 1))
    monkeypatch.setattr(m.jobs, "safe", lambda *_: None)
    monkeypatch.setattr(m, "_sources", lambda *_: {})
    monkeypatch.setattr(m, "emit_diagnostic", lambda _, **kw: diagnostics.append(kw))
    monkeypatch.setattr(m, "_craft", lambda *_: pytest.fail("partial craft"))
    monkeypatch.setattr(m, "withdraw_bounded_items", lambda *_: pytest.fail("partial withdrawal"))
    assert not m.supply(None, configured(), CANE)
    event, = diagnostics
    assert event["consumer"] == "cane_machine"
    assert event["shortages"][DUST] == 4
    assert event["suppliers"][m.IRON] == "iron_refill"


def test_feed_stock_and_starter_cane_require_approved_storage(tmp_path, monkeypatch):
    from baritone_client.common.storage_catalog import catalog_for
    from tests.test_station_jobs import HOME, stack

    monkeypatch.delenv("MC_SHARED_STORAGE_CATALOG", raising=False)
    state = SimpleNamespace(custom_data={"base_location": HOME}, checkpoint_dir=tmp_path,
                            bound_world_identity=SimpleNamespace(stable_hash="machine-test"))
    catalog = catalog_for(None, state)
    pos = (3, 65, 4)
    catalog.observe_inventory(pos, [stack("gold_nugget", 14, slot=0), stack("sugar_cane", 3, slot=1)],
                              dimension=m.MC + "overworld", capacity_slots=27, purpose="general_storage")
    assert m.feed_source(state, m.MC + "gold_nugget", 9) == pos
    assert m.feed_source(state, m.MC + "gold_nugget", 10) is None
    assert m._sources(state, HOME)[m.MC + "sugar_cane"] == (3, pos)
    catalog.register_container((4, 65, 4), dimension=m.MC + "overworld", metadata={"player_owned": True})
    assert m.feed_source(state, m.MC + "gold_nugget", 9) is None
    assert not m._sources(state, HOME)


def test_dust_counts_only_the_largest_eligible_chest(tmp_path, monkeypatch):
    from baritone_client.common.storage_catalog import catalog_for
    from tests.test_station_jobs import HOME, stack

    monkeypatch.delenv("MC_SHARED_STORAGE_CATALOG", raising=False)
    state = SimpleNamespace(custom_data={"base_location": HOME}, checkpoint_dir=tmp_path,
                            bound_world_identity=SimpleNamespace(stable_hash="dust-test"))
    catalog = catalog_for(None, state)
    for x, n in ((3, 2), (6, 3), (9, 60)):
        catalog.observe_inventory((x, 65, 4), [stack("redstone", n, slot=0)],
                                  dimension=m.MC + "overworld", capacity_slots=27, purpose="general_storage")
    catalog.register_container((9, 65, 4), dimension=m.MC + "overworld", metadata={"player_owned": True})
    assert m.managed_count(state, DUST) == 3
    monkeypatch.setattr(m, "unavailable", lambda _: {(6, 65, 4)})
    assert m.managed_count(state, DUST) == 2
