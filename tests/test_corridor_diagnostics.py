"""Corridor diagnostics use only the observations already needed by travel."""

from types import SimpleNamespace

import pytest

from baritone_client import observability
from baritone_client.common import combat, navigation, tunnel_miner
from baritone_client.common.tasks import PlayerDeathDetected, SurvivalRecoveryRequired
from baritone_client.common.tunnel_travel_defense import CorridorStepDefense


def _vector(x, y, z):
    return dict(x=x, y=y, z=z)


def _player(z=0):
    return dict(position=_vector(0.5, 60, z + 0.5), block_position=_vector(0, 60, z),
                velocity=_vector(0, 0, 0), health=20, is_dead=False, is_on_ground=True,
                dimension="minecraft:overworld", fall_distance=0, armor_count=4, is_pathing=False)


@pytest.fixture
def step(monkeypatch):
    events = []
    calls = []
    frame = dict(player=_player(), snapshot_version=1, entities=[], count=0, skipped_count=0, tick=1)

    def dispatch(route, payload):
        calls.append(route)
        if route == "settings":
            return {"value": "false"}
        if route == "get_combat_snapshot":
            return frame
        if route == "get_block":
            return {"id": "minecraft:stone" if payload["y"] < 60 else "minecraft:air"}
        if route == "get_state":
            return _player()
        pytest.fail(f"unexpected read {route}")

    client = SimpleNamespace(transport=SimpleNamespace(dispatch=dispatch))
    callback = CorridorStepDefense(client, (0, 60, 0), (1, 60, 0),
                                   lambda pos: "minecraft:stone" if pos[1] < 60 else "minecraft:air")
    monkeypatch.setattr(observability, "emit_event",
                        lambda name, **fields: events.append((name, fields)))
    return callback, frame, events, calls


@pytest.mark.parametrize("fields, reason", [
    ({"player": _player(18)}, "off route"),
    ({"player": dict(_player(), velocity=_vector(0.9, 0, 0))}, "horizontal speed"),
    ({"player": dict(_player(), velocity=_vector(0, -1, 0))}, "vertical velocity"),
    ({"player": dict(_player(), fall_distance=2.0)}, "fall distance"),
    ({"entities": None}, "missing entities"),
    ({"skipped_count": 2}, "skipped entities"),
    ({"count": 2}, "count mismatch"),
    ({"entities": [None], "count": 1}, "invalid entity row"),
])
def test_refusal_immediately_identifies_check_and_position(step, capsys, fields, reason):
    callback, frame, events, calls = step
    frame.update(fields)
    assert callback() is True
    assert callback.abort_reason == "tunnel corridor combat observation is incomplete or unsafe"
    assert reason in capsys.readouterr().out
    [(name, details)] = events
    assert name == "tunnel_corridor_refused" and reason in details["reason"]
    assert details["origin"] == callback.origin and details["target"] == callback.target
    assert details["position"] == tuple(frame["player"]["position"].values())
    assert details["deviation_m"] == (18 if reason == "off route" else 0)
    assert calls == ["settings", "get_combat_snapshot"]


def test_no_clear_tick_spam_or_synthetic_encounters(step, monkeypatch):
    callback, _, events, _ = step
    monkeypatch.setattr(combat, "defend_or_flee", lambda *a, **k: False)
    assert callback() is False
    callback.finish(_player())
    assert not events


@pytest.mark.parametrize("refused", [False, True])
def test_defense_logged_before_fight_and_paired_with_hop_end(step, monkeypatch, refused):
    callback, frame, events, calls = step
    frame.update(count=1, entities=[dict(type="minecraft:zombie", id=22, distance=4.5,
                                       position=_vector(5, 60, 0.5), velocity=_vector(0, 0, 0))])
    client = callback.client
    miner = tunnel_miner.TunnelMiner(client, surface_y=60, deadline=float("inf"))
    monkeypatch.setattr(miner, "check", lambda **kw: None)
    monkeypatch.setattr(combat, "escape_water_if_submerged", lambda *_: False)
    monkeypatch.setattr(combat, "_stop_for_defense", lambda *_: None)
    monkeypatch.setattr(combat.combat_telemetry, "record_defense_decision", lambda *_: None)
    monkeypatch.setattr(combat, "_choose_supervised_defense", lambda c, threats, **kw: (
        combat.DefenseDecision(combat.DefenseMode.ENGAGE, "test", threats[0]), False))

    def fight(*args, **kwargs):
        assert events[0][0] == "tunnel_defense_start"
        if refused:
            raise RuntimeError("private detail")
        return True

    def goto(c, *args, on_defense, **kwargs):
        assert on_defense()
        c._last_navigation_cancel = {"stop_state": _player(22)}
        return False

    monkeypatch.setattr(navigation, "goto", goto)
    monkeypatch.setattr(combat, "_fight_defensive_target", fight)
    monkeypatch.setattr(miner, "_rejoin", lambda *a: (_ for _ in ()).throw(tunnel_miner.MineAbort("stop")))
    states = iter([dict(_player(), cell=callback.origin), dict(_player(22), cell=(0, 60, 22))])
    monkeypatch.setattr(miner, "state", lambda: next(states))
    with pytest.raises(tunnel_miner.MineAbort):
        miner._hop([callback.target])
    start, end = events[0], events[-1]
    assert start[0] == "tunnel_defense_start" and end[0] == "tunnel_defense_end"
    assert start[1]["defense_id"] == end[1]["defense_id"]
    assert start[1]["action"] == "engage" and start[1]["entity_type"] == "minecraft:zombie"
    assert start[1]["distance_m"] == 4.5 and end[1]["deviation_m"] == 22
    assert bool(end[1]["abort_reason"]) is refused
    assert "private detail" not in str(events)
    assert calls.count("get_state") == 1


@pytest.mark.parametrize("signal", [PlayerDeathDetected, SurvivalRecoveryRequired])
def test_survival_exceptions_escape_the_callback(step, monkeypatch, signal):
    callback, *_ = step

    def interrupted(*args, **kwargs):
        raise signal()

    monkeypatch.setattr(combat, "defend_or_flee", interrupted)
    with pytest.raises(signal):
        callback()
