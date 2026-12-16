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
