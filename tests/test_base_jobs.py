"""Exercise scheduling, execution and compact history across upkeep jobs."""
import json
from types import SimpleNamespace

import pytest

from baritone_client import observability
from baritone_client.automator import adaptive_scheduler as scheduler
from baritone_client.automator.local_opportunity import LocalOpportunity, OpportunityKind
from tests.test_adaptive_scheduler import _post_food_planner, _signals, _state


def test_wall_and_recycling_do_not_share_house_cooldown(monkeypatch):
    state = _state()
    bot = scheduler.AdaptiveScheduler(SimpleNamespace(), SimpleNamespace(), state)
    monkeypatch.setattr(scheduler, "time", SimpleNamespace(time=lambda: 5000))
    monkeypatch.setattr(scheduler.armor_upkeep, "select_armor_opportunity", lambda *_: None)
    wall = OpportunityKind.BASE_WALL
    gear = OpportunityKind.GEAR_RECYCLING
    monkeypatch.setattr(scheduler.house_upkeep, "select_wall_opportunity",
                        lambda st, signals, ready: LocalOpportunity(wall, 180, "wall") if ready else None)
    monkeypatch.setattr(scheduler.gear_recycling, "select_gear_recycling",
                        lambda c, st, signals, ready: LocalOpportunity(gear, 165, "gear") if ready else None)
    monkeypatch.setattr(scheduler.house_upkeep, "run_wall_upkeep", lambda *_: (True, "placed", 2, 5))
    monkeypatch.setattr(scheduler.gear_recycling, "run_gear_recycling", lambda *_: (True, "combined", 0, 1))
    bot._runtime()["opportunities"] = {"house_upkeep": {"last_attempt": 4999}}
    for kind, delta in [(wall, 3), (gear, 1)]:
        job = bot.select_local_opportunity(_signals(inventory={"minecraft:bread": 64}),
                                           _post_food_planner().completed_phases(), now=5000)
        assert job.kind is kind
        assert bot.run_local_opportunity(job).success
        assert bot._runtime()["opportunities"][kind.value]["verified_delta_total"] == delta
        assert not bot._cooldown_ready(kind, 5299) and bot._cooldown_ready(kind, 5300)


def test_lighting_offer_dispatches_lighting_only(monkeypatch):
    def light(client, state, *, lighting=False):
        assert lighting
        return True, "placed", 0, 1

    bot = scheduler.AdaptiveScheduler(SimpleNamespace(), SimpleNamespace(), _state())
    monkeypatch.setattr(scheduler.house_upkeep, "run_house_upkeep", light)
    job = LocalOpportunity(OpportunityKind.HOUSE_UPKEEP, 150, "light", target_item="minecraft:torch")
    assert bot.run_local_opportunity(job).success


@pytest.mark.parametrize("event,fields", [
    ("base_wall_pass", {"gates": "done/unchecked", "gaps": 3, "finished": False}),
    ("gear_recycling", {"item": "minecraft:iron_boots", "outcome": "verified"}),
    ("base_light_audit", {"measured": 5, "inferred": 2, "entrance_light": 0}),
    ("path_light_check", {"block_light": 0, "outbound": True}),
])
def test_upkeep_history(monkeypatch, tmp_path, event, fields):
    monkeypatch.setattr(observability, "_OUTPUT_DIR", tmp_path)
    observability.emit_event(event, **fields)
    row = json.loads((tmp_path / "telemetry/job_history.jsonl").read_text())
    assert fields.items() <= row.items()
