"""Bounded, supply-aware fallback when regular home storage stalls."""

from types import SimpleNamespace

import pytest

from baritone_client import observability
from baritone_client.automator import goal_reservations, mining_compaction, mining_storage, pack_upkeep, spent_gear
from baritone_client.automator.state_manager import Phase
from baritone_client.common import food_workstation
from tests.test_pack_pressure import pack
from tests.test_pack_upkeep import HOME, _state


@pytest.fixture
def tidy(monkeypatch):
    raw = pack(9)
    raw["inventory"][9].update(id="minecraft:tuff", count=2)
    raw["inventory"][10].update(id="minecraft:birch_planks", count=12, plain_for_feed=True)
    state = _state()
    goal_reservations.set_goal(state, Phase.NETHER_AND_BLAZE)
    client = SimpleNamespace(transport=SimpleNamespace(dispatch=lambda *_: raw))
    events = []
    monkeypatch.setattr(observability, "emit_diagnostic", lambda _, **fields: events.append(fields))
    monkeypatch.setattr(food_workstation, "_fresh_safe_position", lambda *a, **kw: HOME)
    monkeypatch.setattr(mining_storage, "bank_home_excess", lambda *_: False)
    monkeypatch.setattr(mining_storage, "bank_mining_overflow", lambda *_: pytest.fail("unexpected overflow"))
    monkeypatch.setattr(spent_gear, "bank_spent_gear_at_home", lambda *_: 0)
    monkeypatch.setattr(mining_compaction, "compact_home_stacks", lambda *_: 0)
    return raw, state, events, lambda: pack_upkeep.make_pack_space(client, state, now=100)


@pytest.mark.parametrize("supply", ["chest", "birch_planks"])
@pytest.mark.parametrize("freed", [True, False, None])
def test_one_guarded_overflow_pass_requires_observed_slot_gain(tidy, monkeypatch, supply, freed):
    raw, state, events, run = tidy
    if supply == "chest":
        raw["inventory"][10].update(id="minecraft:chest", count=1)
    calls = []

    def overflow(client, active_state, anchor, required, items, retains):
        assert active_state is state and anchor == HOME and required == 10
        assert "minecraft:tuff" in items and "minecraft:birch_planks" not in items
        assert retains["minecraft:cobblestone"] == 64 and retains["minecraft:torch"] == 32
        calls.append(anchor)
        if freed is None:
            raw.clear()
        elif freed:
            raw.update(pack(10))
        return not freed  # Never trust the helper in place of the fresh slot count.

    monkeypatch.setattr(mining_storage, "bank_mining_overflow", overflow)
    ok, detail, *_ = run()
    assert ok is bool(freed) and calls == [HOME]
    assert events[-1]["free_after"] == (10 if freed else 9 if freed is False else None)
    if freed is False:
        assert "overflow_reported_ready" in detail


@pytest.mark.parametrize("case", ["ready", "expanded", "custom", "short", "reserved", "away"])
def test_no_repeat_or_unfunded_expansion(tidy, monkeypatch, case):
    raw, state, events, run = tidy

    if case == "away":
        positions = iter((HOME, None, None))
        monkeypatch.setattr(food_workstation, "_fresh_safe_position", lambda *a, **kw: next(positions))

    def bank(*_):
        if case == "expanded":
            state.custom_data["mining_storage"] = {"chest": [100, 65, 101]}
        return case == "ready"

    monkeypatch.setattr(mining_storage, "bank_home_excess", bank)
    if case == "custom":
        raw["inventory"][10]["plain_for_feed"] = False
    elif case == "short":
        raw["inventory"][10]["count"] = 11
    elif case == "reserved":
        for row in raw["inventory"][9:]:
            row.update(id="minecraft:iron_ingot", count=1)
    assert not run()[0]
    assert events[-1]["outcome"].startswith("cleanup_stalled_")


@pytest.fixture
def stuck(tidy, monkeypatch):
    """Every slot taken, full home chests, and planks that cannot be crafted."""
    raw, state, events, run = tidy
    raw.update(pack(0))
    for row in raw["inventory"]:
        row["plain_for_feed"] = True
    raw["inventory"][3].update(id="minecraft:netherrack", count=64)
    raw["inventory"][4].update(id="minecraft:cobblestone", count=53)
    raw["inventory"][5].update(id="minecraft:cobblestone", count=14)
    raw["inventory"][6].update(id="minecraft:oak_planks", count=64)
    raw["inventory"][7].update(id="minecraft:oak_door", count=17)
    thrown = []

    def drop(_client, items, max_stacks=None, retain_counts=None):
        assert retain_counts == {"minecraft:cobblestone": 64}
        rows = [row for row in raw["inventory"] if row["id"] in items and row["id"] != "minecraft:cobblestone"]
        for row in rows[:max_stacks]:
            thrown.append(row["id"])
            row.update(id="minecraft:air", count=0)
        return len(rows[:max_stacks])

    monkeypatch.setattr("baritone_client.common.inventory.drop_items", drop)
    monkeypatch.setattr(mining_storage, "return_to_anchor", lambda *_: True)
    monkeypatch.setattr(mining_storage, "craft_overflow_chest", lambda *_: thrown.append("then crafted"))
    return raw, events, run, thrown


def test_a_full_pack_throws_one_spoil_stack_to_craft_its_chest(stuck, monkeypatch):
    raw, events, run, thrown = stuck

    def overflow(_client, _state, _anchor, _required, items, _retains):
        assert sum(row["count"] == 0 for row in raw["inventory"]) == 1
        assert "minecraft:oak_door" in items and "minecraft:oak_planks" not in items
        raw.update(pack(10))
        return True

    monkeypatch.setattr(mining_storage, "bank_mining_overflow", overflow)
    assert run()[0] and thrown == ["minecraft:netherrack", "then crafted"]
    assert "crafting_room_made" in [e["outcome"] for e in events]


@pytest.mark.parametrize("case", ["none", "named", "throw_failed"])
def test_a_full_pack_without_a_verified_free_slot_stays_put(stuck, monkeypatch, case):
    raw, events, run, thrown = stuck
    if case == "none":
        raw["inventory"][3].update(id="minecraft:iron_ingot")
    elif case == "named":
        raw["inventory"][3]["plain_for_feed"] = False
    else:
        monkeypatch.setattr("baritone_client.common.inventory.drop_items", lambda *a, **k: 1)
    ok, detail, *_ = run()
    assert not ok and "no_crafting_room" in detail and not thrown


def test_more_room_is_made_when_the_wood_must_be_fetched_too(stuck, monkeypatch):
    raw, events, run, thrown = stuck
    raw["inventory"][6]["count"] = 4
    for slot, item in enumerate(("tuff", "diorite", "granite"), start=8):
        raw["inventory"][slot].update(id=f"minecraft:{item}", count=5)
    from baritone_client.automator import pack_supplies

    monkeypatch.setattr(pack_supplies, "supply_capacity",
                        lambda *_: sum(row["count"] == 0 for row in raw["inventory"]) == 3 and False)
    ok, detail, *_ = run()
    assert ok and len(thrown) == 3 and "no_spare_chest_materials" not in detail
    assert thrown[:2] == ["minecraft:netherrack", "minecraft:tuff"]  # wall stone goes last


@pytest.fixture
def short_of_planks(tidy, stuck, monkeypatch):
    """Live A1 2026-12-30: one slot free, 11 planks, ten logs, one spoil stack.

    Uses the real ``supply_capacity``; only the crafts are modelled.
    """
    from baritone_client.automator import machine_materials, pack_supplies

    raw, events, run, thrown = stuck
    monkeypatch.setattr(tidy[1], "checkpoint_dir", "saved", raising=False)
    # A set directory also enables the wall shelf, which is not under test.
    monkeypatch.setattr("baritone_client.automator.home_capacity.expand_if_needed", lambda *_: False)
    rows = raw["inventory"]
    rows[6].update(id="minecraft:oak_planks", count=11)
    rows[8].update(id="minecraft:birch_log", count=10)
    rows[9].update(id="minecraft:air", count=0)
    rows[5].update(id="minecraft:iron_ingot", count=1)  # one cobblestone stack, under its floor

    def craft(_client, item, count):
        assert item == "minecraft:birch_planks" and count == 4
        free = [row for row in rows if not row["count"]]
        assert len(free) >= 2, "the planks would take the chest's slot"
        free[0].update(id=item, count=count)
        rows[8]["count"] -= 1
        return True

    monkeypatch.setattr(pack_supplies, "craft", craft)
    monkeypatch.setattr(pack_supplies, "_near", lambda *_: True)
    monkeypatch.setattr(machine_materials, "_sources", lambda *a, **k: {})
    return raw, events, run, thrown


def test_one_free_slot_and_logs_makes_the_second_slot_the_chest_needs(short_of_planks, monkeypatch):
    raw, events, run, thrown = short_of_planks

    def overflow(*_):
        assert sum(row["count"] == 0 for row in raw["inventory"]) == 1
        raw.update(pack(10))
        return True

    monkeypatch.setattr(mining_storage, "bank_mining_overflow", overflow)
    assert run()[0] and thrown == ["minecraft:netherrack", "then crafted"]


def test_nothing_is_thrown_when_it_could_not_make_enough_room(short_of_planks):
    raw, events, run, thrown = short_of_planks
    raw["inventory"][9].update(id="minecraft:iron_ingot", count=1)
    ok, detail, *_ = run()
    assert not ok and "no_crafting_room" in detail and not thrown


def test_nothing_is_thrown_away_from_the_anchor(short_of_planks, monkeypatch):
    raw, events, run, thrown = short_of_planks
    monkeypatch.setattr(mining_storage, "return_to_anchor", lambda *_: False)
    assert not run()[0] and not thrown


@pytest.mark.parametrize("carried, slots", [
    ({"oak_planks": 12}, (1, 1)),
    ({"oak_planks": 11, "birch_log": 1}, (2, 2)),
    ({"oak_planks": 3, "oak_log": 1, "birch_log": 2}, (2, 2)),
    ({"oak_planks": 3, "oak_log": 1, "birch_log": 1}, (3, 2)),
    ({}, (3, 2)),
])
def test_slots_needed_follow_the_wood_carried(carried, slots):
    from collections import Counter

    plain = Counter({f"minecraft:{item}": count for item, count in carried.items()})
    assert pack_upkeep._crafting_slots_needed(plain) == slots


def test_feathers_are_never_thrown(short_of_planks):
    raw, events, run, thrown = short_of_planks
    raw["inventory"][3].update(id="minecraft:feather", count=7)
    ok, detail, *_ = run()
    assert not ok and "no_spare_chest_materials" in detail and not thrown


@pytest.mark.parametrize("home", [True, False])
def test_the_chest_is_crafted_at_home_only(monkeypatch, home):
    from baritone_client.common import inventory

    made = []
    carried = [0]
    monkeypatch.setattr(mining_storage, "bind_home_surface", lambda *_: None)
    monkeypatch.setattr(mining_storage, "_at_home", lambda *_: home)
    monkeypatch.setattr(inventory, "craft", lambda _client, item, count: made.append((item, count)))
    monkeypatch.setattr(inventory, "count_item", lambda _client, item: carried[0] + len(made))
    assert mining_storage.craft_overflow_chest(SimpleNamespace(), _state(), HOME) is home
    assert made == ([("minecraft:chest", 1)] if home else [])
    made.clear()
    carried[0] = 1  # fetched from storage: no second chest
    assert mining_storage.craft_overflow_chest(SimpleNamespace(), _state(), HOME) and not made
