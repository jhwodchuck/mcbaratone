import json
from types import SimpleNamespace

from baritone_client import observability as obs
from baritone_client.automator import production_status
from baritone_client.common import inventory, space_reclaim
from baritone_client.production_report import history, report


def test_status_read_only_and_bounded(monkeypatch, tmp_path):
    monkeypatch.setattr(obs, "_OUTPUT_DIR", tmp_path)
    monkeypatch.setattr(production_status, "_last", None)
    state = SimpleNamespace(custom_data={"xp_farm": {"enabled": True, "target_level": 30},
                                         "crafter_machine": {"enabled": True, "origin": [1, 2, 3],
                                                             "recipe": "gold_ingot"}})
    signals = SimpleNamespace(observed=True, count=lambda _: 3, experience_level=31)
    for t in (10, 11):
        production_status.observe(state, signals, {"farm_plot": 42}, t)
    rows = list(history(tmp_path / "telemetry", 0))
    assert len(rows) == 9
    jobs = report(rows)["jobs"]
    assert jobs["crafter_machine"]["snapshot"]["target"] == 9
    assert jobs["crafter_machine"]["snapshot"]["observed"] == 3
    assert jobs["farm_plot"]["snapshot"]["not_before"] == 42
    assert jobs["xp_farm"]["snapshot"]["status"] == "target_met"
    assert jobs["iron_farm_work"]["snapshot"]["status"] == "disabled"
    assert len(state.custom_data) == 2


def test_rotated_confirmed_output_and_blockers(monkeypatch, tmp_path):
    monkeypatch.setattr(obs, "_OUTPUT_DIR", tmp_path)
    directory = tmp_path / "telemetry"
    obs.emit_event("production_yield", source="furnace_bank", items={"minecraft:iron_ingot": 3})
    (directory / "job_history.jsonl").rename(directory / "job_history.jsonl.1")
    obs.emit_event("job_outcome", kind="animal_pen", outcome="verified", after=92)
    obs.emit_event("machine_materials", attempt_id="a", shortages={"minecraft:redstone": 3},
                   suppliers={"minecraft:redstone": "incidental_mining", "junk": "wrong"})
    obs.emit_event("job_outcome", attempt_id="a", kind="cane_machine", outcome="deferred")
    obs.emit_event("cane_machine", output=99, gain=0)
    obs.emit_event("storage_transfer", outcome="confirmed", items={"minecraft:carrot": 30})
    obs.emit_event("mining_trip", kind="gold", returned=False, raw_before=0, raw_after=4)
    obs.emit_event("mining_trip", kind="gold", returned=True, raw_before=1, raw_after=3)
    obs.emit_event("crafter_machine", success=True, recipe="gold_ingot")
    obs.emit_event("food_cycle_observed", source="crop_farm", carrots_harvested=5)
    obs.emit_event("blueprint_site_search", rejected={"protected": 4}, selected=False)
    with (directory / "job_history.jsonl").open("ab") as f:
        f.write(b'{"event":')
    rows = list(history(directory, 0))
    assert rows[-1]["rejected"] == {"protected": 4}
    jobs = json.loads(json.dumps(report(rows)))["jobs"]
    assert jobs["furnace_bank"]["output"] == {"minecraft:iron_ingot": 3}
    assert jobs["animal_pen"]["output"] == {}
    assert jobs["cane_machine"]["deferred_streak"] == 1
    assert jobs["cane_machine"]["materials"]["suppliers"] == {"minecraft:redstone": "incidental_mining"}
    assert jobs["cane_machine"]["output"] == {}
    assert jobs["gold_trip"]["output"] == {"minecraft:raw_gold": 2}
    assert jobs["crafter_machine"]["output"] == {"minecraft:gold_ingot": 1}
    assert jobs["crop_farm"]["output"] == {"minecraft:carrot": 5}


def test_keep_machine_inputs_when_dropping(monkeypatch):
    monkeypatch.setattr(space_reclaim, "carried_items", lambda _: {"minecraft:redstone": 5})
    monkeypatch.setattr(inventory, "free_inventory_slots", lambda _: 0)
    monkeypatch.setattr(inventory, "drop_items", lambda *a, **kw: 1 / 0)
    assert not space_reclaim.reclaim_drop_tier(object(), 1)


def test_craft_outcomes_track_success_loss_surplus_and_phase_blockers(monkeypatch, tmp_path):
    monkeypatch.setattr(obs, "_OUTPUT_DIR", tmp_path)
    obs._CURRENT_PHASE.set("smelt")
    obs.emit_diagnostic("craft_outcome", item="minecraft:iron_ingot", requested=2,
                        produced=3, success=True, reason="", consumed=None, source="forge")
    obs._CURRENT_PHASE.set("assemble")
    obs.emit_diagnostic("craft_outcome", item="minecraft:iron_ingot", requested=2,
                        produced=None, success=False, reason="missing_parts",
                        consumed={"minecraft:iron_ore": 2}, source="forge")
    obs._CURRENT_PHASE.set("unknown")
    obs.emit_diagnostic("craft_outcome", item="minecraft:iron_ingot", requested=1,
                        produced=None, success=False, reason="no_station",
                        consumed=None, source="forge")
    result = report(list(history(tmp_path / "telemetry", 0)))
    craft = result["jobs"]["forge"]["crafting"]["minecraft:iron_ingot"]
    assert craft["success_rate"] == 1 / 3
    assert craft["surplus"] == 1
    assert craft["observed_input_loss"] == {"minecraft:iron_ore": 2}
    assert craft["unknown_input_loss"] == 1
    assert craft["phases"] == {"assemble": {"missing_parts": 1}, "unknown": {"no_station": 1}}
