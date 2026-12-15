from types import SimpleNamespace

import pytest

from baritone_client.actions.crafting import CraftingAction
from baritone_client.common import furnace_processing, utility_production
from baritone_client.common.crafting_stations import run_station


def test_explicit_job_dispatch_preserves_guard_and_driver_evidence(monkeypatch):
    calls = []
    client = SimpleNamespace(transport=SimpleNamespace(dispatch=lambda route, _params: calls.append(route)))
    job = {"family": "composter", "action": "process"}
    evidence = {"verified": True}

    def safety_check():
        calls.append("safety_check")

    def verify(actual_client, actual_job, *, guard):
        assert actual_job is job and guard is safety_check
        actual_client.transport.dispatch("get_screen", {})
        actual_client.transport.dispatch("interact_block", {})
        return evidence

    monkeypatch.setattr(utility_production, "run_production", verify)
    assert run_station(client, "minecraft:composter", action="process", job=job, guard=safety_check) is evidence
    assert calls == ["safety_check", "get_screen", "safety_check", "interact_block"]


@pytest.mark.parametrize("station,action,job", [
    ("stonecutter", "craft", {"family": "anvil", "action": "craft"}),
    ("furnace", "craft", {"family": "furnace", "action": "craft"}),
    ("enchanting_table", "visit", SimpleNamespace(target_item="fire_resistance")),
])
def test_inconsistent_station_jobs_fail_before_using_the_client(station, action, job):
    with pytest.raises(ValueError, match="match|Unsupported"):
        run_station(object(), station, action=action, job=job)


@pytest.mark.parametrize("verified", [False, True])
def test_crafting_action_smelt_reports_driver_result(monkeypatch, verified):
    position = (0, 70, 0)
    action = CraftingAction()
    monkeypatch.setattr(action.movement, "find_nearby_block", lambda *_a, **_k: position)

    def read(route, params):
        assert route == "get_block"
        assert tuple(params[axis] for axis in "xyz") == position
        return {"loaded": True, "id": "minecraft:furnace"}

    client = SimpleNamespace(transport=SimpleNamespace(dispatch=read))
    calls = []

    def smelt(actual_client, **kwargs):
        assert actual_client is client
        calls.append(kwargs)
        return verified

    monkeypatch.setattr(furnace_processing, "smelt_in_furnace", smelt)
    assert action.smelt(SimpleNamespace(client=client), "deepslate_iron_ore", 3) is verified
    assert calls == [dict(furnace_pos=position, input_id="minecraft:deepslate_iron_ore",
                          fuel_id="minecraft:coal", output_id="minecraft:iron_ingot",
                          output_count=3, wait_per_item=10.5)]


def test_crafting_action_requires_observed_furnace(monkeypatch):
    action = CraftingAction()
    monkeypatch.setattr(action.movement, "find_nearby_block", lambda *_a, **_k: (0, 70, 0))

    def read(route, _params):
        assert route == "get_block"
        return {"loaded": True, "id": "minecraft:air"}

    client = SimpleNamespace(transport=SimpleNamespace(dispatch=read))
    assert not action.smelt(SimpleNamespace(client=client), "minecraft:raw_iron")
