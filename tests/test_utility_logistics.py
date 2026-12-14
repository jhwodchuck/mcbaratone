from types import SimpleNamespace
import pytest
from baritone_client.common import utility_logistics as logistics


def _screen(kind="ChestMenu", sync=4):
    total = {"ChestMenu": 63, "HopperMenu": 41}[kind]
    slots = [
        dict(slot=i, id="minecraft:air", count=0, components={}, max_count=64) for i in range(total)
    ]
    return {
        "type": kind,
        "sync_id": sync,
        "workstation_token": f"t{sync}",
        "total_slots": total,
        "cursor_empty": True,
        "slots": slots,
    }


def test_rejects_unbounded_or_implicit_jobs():
    c = SimpleNamespace(
        transport=SimpleNamespace(dispatch=lambda *_: pytest.fail("no dispatch expected"))
    )
    with pytest.raises(ValueError):
        logistics.run_logistics(c, {"action": "route"}, guard=lambda: None)
    with pytest.raises(ValueError):
        logistics.run_logistics(
            c, {"action": "sort", "position": [1, 2, 3], "rules": []}, guard=lambda: None
        )


def test_hopper_observation_is_read_only_and_does_not_claim_transfer(monkeypatch):
    s = _screen("HopperMenu")
    monkeypatch.setattr(logistics, "_open_checked", lambda *_: s)
    monkeypatch.setattr(logistics, "_close", lambda *_: None)
    c = SimpleNamespace(transport=SimpleNamespace(dispatch=lambda *_: {"id": "minecraft:hopper"}))
    result = logistics.run_logistics(
        c, {"action": "observe_hopper", "position": [1, 2, 3]}, guard=lambda: None
    )
    assert result["verified"] and result["transfer_verified"] is False
    assert len(result["evidence"]["slots"]) == 5


def test_sort_preflights_all_destinations_before_any_transfer(monkeypatch):
    source = _screen()
    source["slots"][0].update(id="minecraft:iron_ingot", count=3)
    bad = _screen()
    for slot in bad["slots"][:27]:
        slot.update(id="minecraft:dirt", count=64)
    seen = []

    def op(_client, pos, _family):
        seen.append(tuple(pos))
        return source if tuple(pos) == (1, 2, 3) else bad

    monkeypatch.setattr(logistics, "_open_checked", op)
    monkeypatch.setattr(logistics, "_close", lambda *_: None)
    monkeypatch.setattr(
        logistics, "_move", lambda *_: pytest.fail("mutation before complete preflight")
    )
    c = SimpleNamespace(transport=SimpleNamespace(dispatch=lambda *_: {"id": "minecraft:chest"}))
    job = {
        "action": "sort",
        "family": "chest",
        "position": [1, 2, 3],
        "rules": [
            {
                "item_id": "minecraft:iron_ingot",
                "quantity": 2,
                "destination_position": [4, 5, 6],
                "destination_family": "chest",
            }
        ],
    }
    with pytest.raises(ValueError, match="compatible storage slot"):
        logistics.run_logistics(c, job, guard=lambda: None)


def test_guard_runs_before_actions():
    s = _screen("HopperMenu")
    calls = []
    monkeypatch = pytest.MonkeyPatch()
    monkeypatch.setattr(logistics, "_open_checked", lambda *_: s)
    monkeypatch.setattr(logistics, "_close", lambda *_: None)
    client = SimpleNamespace(transport=SimpleNamespace(dispatch=lambda *_: {"id": "minecraft:hopper"}))
    logistics.run_logistics(
        client, {"action": "observe_hopper", "position": [0, 0, 0]}, guard=lambda: calls.append(1)
    )
    assert calls == [1]
    monkeypatch.undo()
