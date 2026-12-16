from copy import deepcopy
from types import SimpleNamespace

import pytest

from baritone_client.common import tactical_positioning
from baritone_client.common.defense import DefenseDecision, DefenseMode, assess_threats
from baritone_client.common.tasks import PlayerDeathDetected


def _point(x, y, z):
    return dict(x=x, y=y, z=z)


class _Terrain:
    def __init__(self, fault):
        self.fault = fault
        self.tick = 20
        self.moves = []
        self.cancels = 0
        self.changed = False
        self.settings = dict(
            allowBreak="true", allowPlace="true", allowSprint="true", allowParkour="true",
            maxFallHeightNoWater="3",
        )
        self.original_settings = dict(self.settings)
        self.player = {
            "block_position": _point(0, 64, 0), "position": _point(0.5, 64, 0.5),
            "dimension": "minecraft:overworld", "entity_uuid": "player",
            "world_identity": {"scope": "singleplayer", "version": 1, "seed": 1,
                               "dimension_context": "minecraft:overworld"},
            "health": 20, "is_on_ground": True, "is_pathing": False,
            "on_fire": False, "eyes_in_water": False,
        }
        self.target = {"id": 3, "uuid": "target", "type": "minecraft:skeleton", "health": 20,
                       "position": _point(0.5, 64, 8.5), "can_see_player": True}
        if fault == "empty_world":
            self.player["world_identity"] = {}

    def snap(self):
        return deepcopy({"snapshot_version": 1, "count": 1, "tick": self.tick,
                         "skipped_count": 0, "player": self.player,
                         "entities": [self.target]})

    def dispatch(self, command, args, **kwargs):
        if command == "get_combat_snapshot":
            response = self.snap()
            if self.fault == "partial":
                response["skipped_count"] = 1
            if self.fault == "bad_count":
                response["count"] = 2
            if self.fault == "other_player":
                response["player"]["entity_uuid"] = "other"
            if self.fault == "bad_version":
                response["snapshot_version"] = 2
            if self.fault == "secondary" and self.changed:
                response["entities"].append({"id": 7, "uuid": "other", "type": "minecraft:creeper",
                                              "position": _point(2.5, 64, 1.5), "health": 20})
                response["count"] += 1
            if self.fault == "death" and self.changed:
                response["player"]["health"] = 0
            if self.fault == "damage" and self.changed:
                response["player"]["health"] = 19
            if self.fault == "fire" and self.changed:
                response["player"]["on_fire"] = True
            if self.fault == "water" and self.changed:
                response["player"]["eyes_in_water"] = True
            return response
        if command == "get_state":
            return deepcopy(self.player)
        if command == "settings":
            if "set" in args:
                self.settings[args["set"]] = args["value"]
                return {"status": "requested"}
            return {"key": args["get"], "value": self.settings[args["get"]]}
        if command == "goto":
            return self.goto(args["x"], args["y"], args["z"])
        if command == "cancel":
            self.cancels += 1
            return {"cancelled": self.fault != "unverified_stop"}
        assert command == "get_block"
        point = (args["x"], args["y"], args["z"])
        if self.fault == "query_error":
            raise ConnectionError("synthetic read error")
        block = "stone" if args["y"] == 63 else "air"
        if point == (1, 65, 2):
            block = "stone" if self.fault != "glass" else "glass"
        if point == (1, 63, 0) and self.fault == "unsafe":
            block = "powder_snow"
        if point == (1, 64, 0) and self.fault == "blocked":
            block = "stone"
        tick = self.tick - 1 if self.fault == "stale" else self.tick
        return {"id": f"minecraft:{block}", "loaded": True, "observed_tick": tick}

    def goto(self, x, y, z):
        assert self.settings == tactical_positioning._SETTINGS
        self.moves.append((x, y, z))
        self.changed = True
        if self.fault != "same_position":
            self.player["position"] = _point(x + 0.5, y, z + 0.5)
            self.player["block_position"] = _point(x, y, z)
        self.target["can_see_player"] = self.fault == "still_visible"
        if self.fault != "same_tick":
            self.tick += 1
        if self.fault == "ambiguous_goal":
            raise TimeoutError("goal response lost after dispatch")
        return {"applied": True}


def _run(terrain, monkeypatch):
    monkeypatch.setattr(tactical_positioning, "sleep", lambda delay: None)
    client = SimpleNamespace(transport=terrain)
    if terrain.fault == "home_floor":
        client._protected_home_anchor = (0, 68, 0)
    frame = terrain.snap()
    assessments = assess_threats(frame["entities"], frame["player"])
    decision = DefenseDecision(DefenseMode.EVADE, "synthetic archer", assessments[0])
    return tactical_positioning.cover(client, decision, assessments, frame["player"], frame)


def test_moves_one_supported_block_and_verifies_new_cover(monkeypatch):
    terrain = _Terrain(None)
    assert _run(terrain, monkeypatch) is True
    assert terrain.moves == [(1, 64, 0)]
    assert terrain.cancels == 1
    assert terrain.settings == terrain.original_settings


@pytest.mark.parametrize("fault", [
    "blocked", "glass", "unsafe", "stale", "partial", "query_error", "home_floor",
    "bad_count", "other_player", "bad_version", "empty_world",
])
def test_unsafe_or_unknown_route_does_not_move(fault, monkeypatch):
    terrain = _Terrain(fault)
    assert _run(terrain, monkeypatch) is False
    assert not terrain.moves
    assert terrain.settings == terrain.original_settings


@pytest.mark.parametrize("fault", [
    "same_position", "same_tick", "still_visible", "secondary", "damage", "fire", "water", "ambiguous_goal",
])
def test_motion_ack_does_not_prove_safe_cover(fault, monkeypatch):
    terrain = _Terrain(fault)
    assert _run(terrain, monkeypatch) is None
    assert terrain.moves == [(1, 64, 0)]
    assert terrain.cancels == 1
    assert terrain.settings == terrain.original_settings


def test_death_propagates_after_motion_and_settings_restore(monkeypatch):
    terrain = _Terrain("death")
    with pytest.raises(PlayerDeathDetected):
        _run(terrain, monkeypatch)
    assert terrain.settings == terrain.original_settings


def test_unconfirmed_stop_keeps_conservative_settings(monkeypatch):
    terrain = _Terrain("unverified_stop")
    assert _run(terrain, monkeypatch) is None
    assert terrain.cancels == 1
    assert terrain.settings == tactical_positioning._SETTINGS
