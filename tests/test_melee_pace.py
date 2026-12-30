"""Melee pace: swing at a mob in reach instead of hiding behind a shield."""

import time
from types import SimpleNamespace

import pytest

from baritone_client.common import combat, combat_melee
from baritone_client.common.stationary_defense import fight_without_pursuit

SHIELD = {"id": "minecraft:shield", "count": 1}
READY = 0.625  # a stone sword's full recharge


class Duel:
    """One mob at arm's length on a simulated clock; each bridge call takes 0.1 s."""

    def __init__(self, monkeypatch, kind, health, distance=1.5, hit=1.625):
        self.now, self.swung, self.hit_at = 1000.0, -9.0, 1000.5
        self.health, self.mob_health, self.hit = health, 20.0, hit
        self.kind, self.distance, self.shield_until, self.routes = kind, distance, 0.0, []
        self.transport = SimpleNamespace(dispatch=self.dispatch)
        self.client = SimpleNamespace(transport=self.transport)
        monkeypatch.setattr(time, "sleep", self.advance)
        for clock in ("time", "monotonic"):
            monkeypatch.setattr(time, clock, lambda: self.now)
        monkeypatch.setattr(combat, "_get_combat_snapshot", self.snapshot)
        monkeypatch.setattr(combat, "escape_water_if_submerged", lambda *_a: False)
        monkeypatch.setattr(combat, "equip_best_weapon",
                            lambda *_a: self.transport.dispatch("get_inventory", {}) is not None)

    def advance(self, seconds):
        self.now += seconds
        while self.now >= self.hit_at:
            if self.mob_health > 0 and self.distance < 3 and self.hit_at > self.shield_until:
                self.health = max(0.0, self.health - self.hit)
            self.hit_at += 1.0

    def snapshot(self, *_args, **_kwargs):
        self.advance(0.1)
        player = {"health": self.health, "food_level": 20, "armor_count": 4, "is_pathing": False,
                  "attack_cooldown": min(1.0, (self.now - self.swung) / READY),
                  "block_position": {"x": 0, "y": 64, "z": 0}}
        mob = {"id": 7, "type": f"minecraft:{self.kind}", "health": self.mob_health,
               "distance": self.distance, "position": {"x": self.distance, "y": 64, "z": 0}}
        return {"player": player, "entities": [mob]}

    def dispatch(self, route, payload):
        self.advance(0.1)
        self.routes.append(route)
        if route == "get_inventory":
            return {"inventory": [], "offhand": [SHIELD]}
        if route == "use_item":
            self.shield_until = self.now + payload["duration_ms"] / 1000
            return {"holding": True, "hand": "OFF_HAND", "active_hand": "OFF_HAND",
                    "held_item": "minecraft:shield", "is_using_item": True}
        if route == "attack_entity":
            self.swung = self.now
            self.mob_health = max(0.0, self.mob_health - 5.0)
            return {"attacked": True, "reason": None}
        if route == "get_state":
            return {"health": self.health, "food_level": 20}
        return {}

    def fight(self):
        return fight_without_pursuit(self.client, combat.safe_combat, 7, no_retreat=True,
                                     abort_on_other_hostiles=False, max_duration=12)


def test_a_wounded_bot_beats_the_zombie_that_killed_it(monkeypatch):
    # Live A1 2026-12-30 00:40: 9.6 health, one zombie in reach, a shield and a
    # stone sword. Three swings and four shield pulses in twelve seconds, while
    # hits of 1.625 took it down to 1.5.
    duel = Duel(monkeypatch, "zombie", health=9.6)
    assert duel.fight()
    assert duel.health > 0 and duel.now - 1000 < 5
    assert "use_item" not in duel.routes


@pytest.mark.parametrize("kind", ["zombie", "spider", "skeleton", "pillager"])
def test_a_mob_in_reach_is_struck_as_fast_as_the_sword_allows(monkeypatch, kind):
    duel = Duel(monkeypatch, kind, health=20.0, hit=0.0)
    assert duel.fight()
    assert duel.routes.count("attack_entity") == 4 and "use_item" not in duel.routes
    assert duel.now - 1000 < 5


def test_a_blaze_still_meets_a_raised_shield(monkeypatch):
    duel = Duel(monkeypatch, "blaze", health=20.0, hit=0.0)
    assert duel.fight()
    assert duel.routes.index("use_item") < duel.routes.index("attack_entity")


@pytest.mark.parametrize("kind,distance,failures,raised", [
    ("skeleton", 12.0, 0, True), ("skeleton", 8.0, 0, True), ("skeleton", 6.0, 0, False),
    ("skeleton", 6.0, 1, True), ("pillager", 2.0, 2, False), ("zombie", 12.0, 2, False),
    ("drowned", 9.0, 0, True), ("drowned", 6.0, 1, True), ("drowned", 2.0, 0, False),
    ("zombie", 2.0, 0, False), ("cow", 2.0, 0, False), ("blaze", 2.0, 0, True),
    ("creeper", 2.0, 0, True), ("wither", 20.0, 0, True),
])
def test_when_a_shield_is_worth_its_time(kind, distance, failures, raised):
    target = {"id": 7, "type": f"minecraft:{kind}", "distance": distance}
    assert combat_melee.shield_worthwhile(target, distance, failures) is raised


def test_a_shooter_that_cannot_be_reached_meets_a_shield(monkeypatch):
    duel = Duel(monkeypatch, "skeleton", health=20.0, distance=6.0, hit=0.0)
    walks = []

    def walk(*_args, **_kwargs):
        walks.append("use_item" in duel.routes)
        duel.advance(2.0)
        return False

    monkeypatch.setattr(combat, "goto", walk)
    assert not duel.fight()
    assert walks[:2] == [False, True]  # close in once; behind the shield after that
