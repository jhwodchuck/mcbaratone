"""A covered watch is shared with ambient defense but never disables escape."""
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

import pytest

from baritone_client.common import combat, combat_melee, enderman_hunt
from baritone_client.common.pearl_watch_guard import guard_watch, incidental
from baritone_client.common.tasks import PlayerDeathDetected
from tests.test_stationary_defense import combat_fixture

CENTER = (0, 64, 0)


@pytest.fixture
def watch(monkeypatch):
    client, target, calls = combat_fixture(monkeypatch, 7.1)
    frame = combat._get_combat_snapshot(client)
    frame.update(snapshot_version=1, tick=12, radius=16, count=1, skipped_count=0)
    frame["player"].update(position=dict(x=0, y=64, z=0), velocity=dict(x=0, y=0, z=0),
                           dimension="minecraft:overworld", on_fire=False, eyes_in_water=False,
                           is_dead=False, is_on_ground=True, armor_count=4)
    target.update(is_aggressive=False, can_see_player=True, velocity=dict(x=0, y=0, z=0))
    monkeypatch.setattr(combat, "_get_combat_snapshot", lambda *_a, **_k: frame)
    monkeypatch.setattr(combat, "escape_water_if_submerged", lambda *_: False)
    monkeypatch.setattr(combat, "run_away", lambda *_: calls.append(("escape", {})) or True)
    monkeypatch.setattr("baritone_client.common.ranged_defense.shoot_instead_of_evading", lambda *_: False)
    return SimpleNamespace(client=client, target=target, frame=frame, player=frame["player"],
                           actions=lambda: [route for route, _ in calls])


@pytest.mark.parametrize("distance", [5, 7.1])
def test_background_and_foreground_hold_only_on_same_session_under_cover(watch, distance):
    watch.target.update(distance=distance, position=dict(x=distance, y=64, z=0))
    wrapper = SimpleNamespace(transport=watch.client.transport)
    other = SimpleNamespace(transport=SimpleNamespace())
    with ThreadPoolExecutor(max_workers=1) as pool:
        with guard_watch(watch.client, CENTER, lambda c, p: c is watch.client and p == CENTER):
            assert not pool.submit(combat.defend_or_flee, wrapper).result()
            assert not combat.defend_or_flee(watch.client)
            assert not incidental(other, watch.frame)
            assert not incidental(wrapper, watch.frame, target=dict(watch.target, id=43))
            assert combat._defense_runtime(watch.client).mode is combat.DefenseMode.ALERT
            assert "approach" not in watch.actions() and "escape" not in watch.actions()
    assert combat.defend_or_flee(watch.client)
    assert "approach" in watch.actions()


@pytest.mark.parametrize("danger", ["critical", "creeper", "ranged", "multiple"])
def test_emergency_escape_remains_active(watch, danger):
    if danger == "critical":
        watch.player["health"] = 8
    elif danger == "multiple":
        watch.frame["entities"].append(dict(watch.target, id=71))
        watch.frame["count"] = 2
    else:
        watch.target["type"] = "minecraft:skeleton" if danger == "ranged" else "minecraft:creeper"
    with guard_watch(watch.client, CENTER, lambda *_: True):
        assert combat.defend_or_flee(watch.client)
        assert "escape" in watch.actions()


@pytest.mark.parametrize("danger", ["approaching", "targeted", "aggressive", "unknown", "missing", "inconsistent",
                                    "off_center", "fire", "moved", "invalid", "partial", "cover_lost"])
def test_uncertain_or_dangerous_state_never_downgrades_defense(watch, danger):
    if danger == "approaching":
        watch.target["velocity"]["x"] = -.25
    elif danger == "targeted":
        watch.target["target_id"] = 3
    elif danger == "aggressive":
        watch.target["is_aggressive"] = True
    elif danger == "unknown":
        del watch.target["is_aggressive"]
    elif danger == "missing":
        del watch.target["velocity"]
    elif danger == "inconsistent":
        watch.target["position"]["x"] = 3
    elif danger == "off_center":
        watch.player["block_position"]["x"] = 1
    elif danger == "fire":
        watch.player["on_fire"] = True
    elif danger == "moved":
        watch.player["is_pathing"] = True
    elif danger == "invalid":
        watch.frame["count"] = 2
    elif danger == "partial":
        watch.frame["skipped_count"] = 1
    with guard_watch(watch.client, CENTER, lambda *_: danger != "cover_lost"):
        assert not incidental(watch.client, watch.frame)


def test_melee_in_reach_still_attacks_and_never_chases_knockback(monkeypatch, watch):
    watch.target.update(distance=2, position=dict(x=2, y=64, z=0))
    strikes = []

    def strike(*_):
        strikes.append(True)
        watch.target.update(distance=6, position=dict(x=6, y=64, z=0))
        return {"attacked": True}

    monkeypatch.setattr(combat_melee, "execute_melee_strike", strike)
    with guard_watch(watch.client, CENTER, lambda *_: True):
        assert not combat.defend_or_flee(watch.client)
        assert strikes == [True] and "approach" not in watch.actions() and "escape" not in watch.actions()


def test_watch_publishes_after_verified_arrival_and_clears_on_interrupt(monkeypatch, watch):
    monkeypatch.setattr(enderman_hunt, "_live", lambda *_: watch.player)
    monkeypatch.setattr(enderman_hunt, "_world_difficulty", lambda *_: "normal")
    monkeypatch.setattr(enderman_hunt, "count_item", lambda *_: 1)
    monkeypatch.setattr(enderman_hunt, "_enderman_safety_tick", lambda *_: True)
    monkeypatch.setattr(enderman_hunt.pearl_shelter, "covered", lambda *_: True)

    def prepare(*_, **kwargs):
        assert not incidental(watch.client, watch.frame)
        return CENTER, "ready"

    def observe(*_, **__):
        assert incidental(watch.client, watch.frame)
        raise PlayerDeathDetected("interrupted watch")

    monkeypatch.setattr(enderman_hunt, "_refuge", prepare)
    monkeypatch.setattr(enderman_hunt, "_watch", observe)
    with pytest.raises(PlayerDeathDetected):
        enderman_hunt.hunt_endermen(watch.client)
    assert not incidental(watch.client, watch.frame)
