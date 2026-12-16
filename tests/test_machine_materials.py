"""One bounded crafting pass through simulated home and table menus."""

from collections import Counter
from types import SimpleNamespace

import pytest

from baritone_client.automator import machine_materials as m
from tests.test_station_provision import Home
from tests.test_station_jobs import HOME, MC, stack

STATE = SimpleNamespace(custom_data={"base_location": HOME})


def items(**counts):
    return Counter({MC + name: n for name, n in counts.items()})


CANE = items(chest=1, hopper=1, observer=1, piston=1, redstone=1, cobblestone=4, sugar_cane=1)
CRAFTER = items(crafter=1, barrel=1, hopper=1, stone_button=1)


class MachineHome(Home):
    issue = None

    def dispatch(self, route, params, **kw):
        if route == "place_recipe":
            self.actions.append(params["expected_output"])
            if self.issue == "locked":
                return {"crafted": False}
            if self.issue != "false_success":
                for row in params["placements"]:
                    slot = next(s for s in self.pack if s["id"] == row["selector"])
                    slot["count"] -= 1
                    if not slot["count"]:
                        slot.update(stack())
                self.add(params["expected_output"], params["expected_count"])
            return {"crafted": True, "crafts_completed": 1}
        data = super().dispatch(route, params, **kw)
        if route == "get_screen" and self.sync:
            data["slots"] = [dict(row, slot=i) for i, row in enumerate(data["slots"])]
        return data

    def add(self, item, amount):
        slot = next((s for s in self.pack if s["id"] == item), None)
        if not slot:
            slot = next(s for s in self.pack if not s["count"])
        slot.update(id=item, count=slot["count"] + amount)


@pytest.fixture
def home(monkeypatch):
    monkeypatch.setattr(m.jobs, "approach_container", lambda *_: True)
    monkeypatch.setattr(m.jobs, "get_nearby_entities", lambda *a, **kw: [])
    monkeypatch.setattr(m, "open_container", lambda c, *a, **kw: setattr(c, "sync", 4) or True)
    return MachineHome("enchanting")


@pytest.mark.parametrize("needed,raw", [
    (CANE, items(quartz=1, redstone=4, cobblestone=14, sugar_cane=1, iron_ingot=38, oak_planks=19)),
    (CRAFTER, items(redstone=3, cobblestone=7, stone=1, iron_ingot=42, spruce_log=6)),
])
def test_whole_bill_and_exact_reserve(home, needed, raw):
    for item, n in raw.items():
        home.add(item, n)
    assert m.supply(home, STATE, needed)
    assert m._counts(home.pack)[m.IRON] == m.LOW_STOCK
    assert m._counts(home.pack) >= needed
    assert not home.sync
    actions = list(home.actions)
    assert m.supply(home, STATE, needed)
    assert home.actions == actions


def test_barrel_uses_mixed_planks_and_crafts_a_matching_slab_batch(home):
    initial = m._counts(home.pack)
    for item, count in items(oak_planks=3, birch_planks=2, spruce_planks=2, jungle_planks=2).items():
        home.add(item, count)
    assert m.supply(home, STATE, items(barrel=1))
    assert home.actions == [MC + "oak_slab", MC + "barrel"]
    assert m._counts(home.pack) == initial + items(oak_slab=4, barrel=1)


@pytest.mark.parametrize("issue", ["locked", "false_success"])
def test_stop_after_one_uncertain_recipe(home, issue):
    home.add(MC + "oak_planks", 8)
    home.issue = issue
    assert not m.supply(home, STATE, items(chest=1))
    assert home.actions == [MC + "chest"] and not home.sync


def test_do_not_spend_reserve_or_craft_partial_bill(home):
    home.add(m.IRON, m.LOW_STOCK + 4)
    home.add(MC + "oak_planks", 8)
    assert not m.supply(home, STATE, items(hopper=1))
    assert not home.actions
    assert not m.supply(home, STATE, items(chest=2))
    assert not home.actions


@pytest.mark.parametrize("moved", [False, True])
def test_check_real_withdrawal(home, monkeypatch, moved):
    monkeypatch.setattr(m, "_sources", lambda *_: {MC + "hopper": (1, HOME)})

    def pull(client, pos, ids, **kwargs):
        assert kwargs["target_total"] == 1 and not kwargs["allow_recovery_access"]
        if moved:
            home.add(ids[0], 1)
        return 1

    monkeypatch.setattr(m, "withdraw_bounded_items", pull)
    assert m.supply(home, STATE, items(hopper=1)) is moved
    assert not home.actions


@pytest.mark.parametrize("reason", ["owned", "adjacent", "category", "different_world"])
def test_catalog_excludes_player_or_unrelated_stock(tmp_path, monkeypatch, reason):
    from baritone_client.common.storage_catalog import catalog_for

    monkeypatch.delenv("MC_SHARED_STORAGE_CATALOG", raising=False)
    state = SimpleNamespace(custom_data={"base_location": HOME}, checkpoint_dir=tmp_path,
                            bound_world_identity=SimpleNamespace(stable_hash="machine-test"))
    catalog = catalog_for(None, state)
    pos = (3, 65, 4)
    catalog.observe_inventory(pos, [stack("hopper", 1, slot=0), stack("apple", 1, slot=1)],
                              dimension=MC + "overworld", capacity_slots=27, purpose="general_storage")
    assert m._sources(state, HOME) == {MC + "hopper": (1, pos)}
    if reason == "different_world":
        state.bound_world_identity.stable_hash = "another"
    else:
        catalog.register_container((4, 65, 4) if reason == "adjacent" else pos, dimension=MC + "overworld",
                                   metadata={"category": "food"} if reason == "category" else {"player_owned": True})
    assert not m._sources(state, HOME)


@pytest.mark.parametrize("opened", [True, False])
def test_remember_table_access_after_verified_screen(home, monkeypatch, opened):
    home.add(MC + "oak_planks", 8)
    recorded = []
    if not opened:
        monkeypatch.setattr(m, "open_container", lambda *_a, **_kw: False)
    monkeypatch.setattr(m.container_reads, "remember_access", lambda c, t, ok: recorded.append(ok))
    assert m.supply(home, STATE, items(chest=1)) is opened
    assert recorded == [opened]


@pytest.mark.parametrize("issue", [None, "locked"])
def test_records_consumption_only_after_verified_machine_craft(home, monkeypatch, issue):
    diagnostics = []
    monkeypatch.setattr(m, "emit_diagnostic", lambda event, **fields: diagnostics.append((event, fields)))
    home.add(MC + "oak_planks", 8)
    home.issue = issue

    assert m.supply(home, STATE, items(chest=1)) is (issue is None)
    outcome, = [fields for event, fields in diagnostics if event == "craft_outcome"]
    assert outcome["source"] == "machine"
    assert outcome["item"] == MC + "chest"
    assert outcome["requested"] == 1
    assert outcome["success"] is (issue is None)
    assert outcome["produced"] == (1 if issue is None else None)
    assert outcome["consumed"] == ({MC + "oak_planks": 8} if issue is None else None)


@pytest.mark.parametrize("outcome", ["arrived", "stalled", "timeout"])
def test_in_reach_approach_can_finish_the_slab_and_composter_plan(home, monkeypatch, outcome):
    home.add(MC + "oak_planks", 6)
    walks = []
    events = []
    table = (1, 65, 2)

    def walk(client, stand, distance):
        walks.append(stand)
        client._last_navigation_evidence = {}
        client._last_navigation_outcome = outcome
        return outcome == "arrived"

    monkeypatch.setattr(m.jobs, "approach_container", m.container_reads.approach_container)
    monkeypatch.setattr(m.container_reads, "_walk_to_stand", walk)
    monkeypatch.setattr(m, "emit_diagnostic", lambda event, **fields: events.append((event, fields)))
    assert m.supply(home, STATE, items(composter=1))
    assert 1 <= len(walks) <= 2
    assert home.actions == [MC + "oak_slab", MC + "oak_slab", MC + "composter"]
    assert home._container_access[table] == (HOME, True)
    assert ("workstation_access", dict(station=table, access_stand=HOME, verified=True)) in events


@pytest.mark.parametrize("case", ["stale", "abort", "survival", "storage", "distant", "unsafe", "blocked",
                                   "moving", "missing_floor", "wrong_table"])
def test_alternate_stand_never_bypasses_safety_or_replays_a_failed_open(home, monkeypatch, case):
    home.add(MC + "oak_planks", 6)
    home._last_navigation_evidence = {}
    home._last_navigation_outcome = "arrived"
    opened = []

    def approach(client, table):
        if case != "stale":
            client._last_navigation_evidence = {}
        if case == "abort":
            client._last_navigation_outcome = "defense_abort"
        client._last_navigation_survival_abort = case == "survival"
        client._storage_survival_abort = case == "storage"
        return False

    dispatch = home.dispatch

    def read(route, params, **kwargs):
        data = dispatch(route, params, **kwargs)
        if route == "get_state":
            if case == "distant":
                data["block_position"]["x"] += 6
            if case == "moving":
                data["is_pathing"] = True
            if case == "unsafe":
                data["health"] = 10
        if route == "get_block" and ((case == "missing_floor" and params["y"] == HOME[1] - 1)
                                     or (case == "wrong_table" and params["x"] == 1)):
            return {"id": MC + "air"}
        return data

    monkeypatch.setattr(home, "dispatch", read)
    monkeypatch.setattr(m.jobs, "approach_container", approach)
    monkeypatch.setattr(m, "open_container", lambda c, pos, **kw: opened.append(kw) or False)
    assert not m.supply(home, STATE, items(composter=1))
    assert not home.actions
    assert opened == ([dict(attempts=1, allow_reposition=False)] if case == "blocked" else [])
