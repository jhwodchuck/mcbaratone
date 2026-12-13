"""Travel may continue only across a positively observed solid barrier."""

from copy import deepcopy
from types import SimpleNamespace

import pytest

from baritone_client.common import combat
from baritone_client.common.buried_creeper import check_buried_creeper
from baritone_client.common.defense import DefenseDecision, DefenseMode, assess_threats
from tests.test_airborne_threat_confirmation import snapshot


@pytest.fixture
def sample(monkeypatch):
    frame = snapshot(creeper_changes={
        "position": dict(x=2.0, y=67.0, z=0.0), "distance": 13.55,
    })
    frame["player"].update(is_pathing=True, eyes_in_water=False, on_fire=False)
    frame["player"]["velocity"]["y"] = -0.35
    fresh = deepcopy(frame)
    fresh["tick"] += 3
    view = {"voxels": [
        dict(x=x, y=y, z=z, id="minecraft:stone")
        for x in range(-1, 3) for z in range(-1, 2) for y in (77, 78)
        if y == 77 or z == 0
    ]}
    calls = []

    def dispatch(route, payload):
        if route == "get_block":
            return {"id": "minecraft:air"}
        calls.append(route)
        if route == "get_view":
            return view
        assert route == "get_combat_snapshot"
        return fresh

    client = SimpleNamespace(transport=SimpleNamespace(dispatch=dispatch))
    monkeypatch.setattr(combat, "_get_combat_snapshot", lambda *_: frame)
    monkeypatch.setattr(combat, "_stop_for_defense", lambda *_: pytest.fail("unexpected cancel"))
    monkeypatch.setattr(combat.combat_telemetry, "record_defense_decision", lambda *_: None)
    return client, frame, fresh, view, calls


def test_descending_over_hidden_stationary_mob_does_not_cancel(sample):
    client, frame, fresh, view, calls = sample
    assert combat.defend_or_flee(client) is False
    assert client._mcbaratone_defense_runtime.mode is DefenseMode.ALERT
    assert "solid layers" in client._mcbaratone_defense_runtime.last_reason
    assert calls == ["get_view", "get_combat_snapshot"]


@pytest.mark.parametrize("case", [
    "stale", "skipped", "other", "visible", "target", "moving", "fall",
    "gap", "partial", "error", "near", "missing", "hurt", "changed", "unknown",
])
def test_ambiguous_or_unsafe_observations_preserve_evasion(sample, case):
    client, frame, fresh, view, _ = sample
    threats = assess_threats(frame["entities"], frame["player"])
    decision = DefenseDecision(DefenseMode.EVADE, "test", threats[0])
    mob = fresh["entities"][0]
    if case == "stale":
        fresh["tick"] = frame["tick"]
    elif case == "skipped":
        fresh["skipped_count"] = 1
    elif case == "other":
        fresh["entities"].append(dict(mob, id=7, distance=3, is_aggressive=True))
        fresh["count"] += 1
    elif case == "visible":
        mob["can_see_player"] = True
    elif case == "target":
        mob["target_id"] = 99
    elif case == "moving":
        mob["velocity"]["x"] = 0.2
    elif case == "fall":
        fresh["player"]["fall_distance"] = 4
    elif case == "gap":
        view["voxels"] = [v for v in view["voxels"] if (v["x"], v["z"]) != (2, 0)]
    elif case == "partial":
        view["voxels"][0]["id"] = "minecraft:stone_slab"
    elif case == "error":
        def unavailable(*_):
            raise TimeoutError
        client.transport.dispatch = unavailable
    elif case == "near":
        mob.update(position=dict(x=0, y=75, z=0), distance=5.4)
    elif case == "missing":
        del mob["is_aggressive"]
    elif case == "hurt":
        fresh["player"]["health"] = 18
    elif case == "changed":
        mob["id"] += 1
    elif case == "unknown":
        frame["player"].pop("is_pathing")
    assert check_buried_creeper(client, decision, frame, threats) is decision
