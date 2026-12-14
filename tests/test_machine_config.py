"""Home automation activation and scheduler integration, without a live client."""

import json
from types import SimpleNamespace as NS

import pytest

from baritone_client.automator import home_works, machine_config as config
from baritone_client.automator.adaptive_scheduler import GameSignals
from baritone_client.automator.local_opportunity import JOB_COOLDOWNS, OpportunityKind
from baritone_client.automator.work_progress import verified_opportunity_delta


@pytest.fixture
def site(tmp_path):
    return NS(checkpoint_dir=tmp_path, custom_data={
        "base_location": [0, 65, 0],
        "structures": {"starter_house": {"origin": [0, 65, 0]}},
        "xp_farm": {"enabled": True, "pending": {"count": 4}},
    })


def activate(site, **values):
    raw = {"world_signature": "test-world", **values}
    (site.checkpoint_dir / "home_machines.json").write_text(json.dumps(raw), encoding="utf-8")
    config.configure_machines(site, NS(stable_hash="test-world", strength="strong"))


@pytest.mark.parametrize("values", [
    {"world_signature": "other"},
    {"xp_farm": {"enabled": 1}},
    {"xp_farm": {"enabled": True, "target_level": 34}},
    {"iron_farm_work": {"enabled": True}},
    {"cane_machine": {"enabled": True, "origin": [True, 3, 4]}},
    {"crafter_machine": {"enabled": True, "origin": [4, 64, 0], "recipe": "unknown"}},
    {"cane_machine": {"enabled": True, "origin": [16, 65, 0], "placed": 10}},
    {"cane_machine": {"enabled": True, "origin": [16, 65, 0]},
     "crafter_machine": {"enabled": True, "origin": [16, 65, 3], "recipe": "hay_block"}},
])
def test_bad_settings_never_authorize_partial_work(site, values):
    activate(site, **{"xp_farm": {"enabled": True}, **values})
    assert not any(site.custom_data.get(k, {}).get("enabled") for k in config.KEYS)
    assert site.custom_data["xp_farm"]["pending"] == {"count": 4}


def test_missing_duplicate_or_unbound_settings_disable_work(site):
    config.configure_machines(site, None)
    assert not site.custom_data["xp_farm"]["enabled"]
    activate(site, xp_farm={"enabled": True})
    assert site.custom_data["xp_farm"]["enabled"]
    config.configure_machines(site, NS(stable_hash="test-world", strength="scope_only"))
    assert not site.custom_data["xp_farm"]["enabled"]
    (site.checkpoint_dir / "home_machines.json").write_text(
        '{"world_signature":"test-world","xp_farm":{},"xp_farm":{"enabled":true}}')
    config.configure_machines(site, NS(stable_hash="test-world", strength="strong"))
    assert not site.custom_data["xp_farm"]["enabled"]


def test_checkpoint_is_never_authority_to_build_or_move(site):
    activate(site, cane_machine={"enabled": True, "origin": [16, 65, 0]})
    saved = config.checkpoint_data(site.custom_data)
    assert site.custom_data["cane_machine"]["enabled"] and not saved["cane_machine"]["enabled"]
    activate(site, cane_machine={"enabled": True, "origin": [17, 65, 0]})
    assert site.custom_data["cane_machine"] == saved["cane_machine"]
    assert list(config.reserved_sites(site, "farm_plot")) == [(14, -2, 18, 3)]


def test_scheduler_selection_and_credit(site):
    site.custom_data["xp_farm"].pop("pending")
    activate(site, cane_machine={"enabled": True, "origin": [16, 65, 0]},
             crafter_machine={"enabled": True, "origin": [-15, 65, 0], "recipe": "gold_ingot"},
             xp_farm={"enabled": True, "target_level": 21})
    signals = GameSignals(observed=True, entities_observed=True, dimension="minecraft:overworld",
                          position=(0, 65, 0), health=20, food=20, free_pack_slots=14,
                          inventory={"minecraft:bread": 40, "minecraft:gold_nugget": 10})
    picks = home_works.select(site, signals, lambda kind, now: kind.value in config.KEYS)
    assert {p.kind.value for p in picks} == {"cane_machine", "crafter_machine", "xp_farm"}
    for key in config.KEYS:
        kind = OpportunityKind(key)
        assert kind in home_works.WORKS and JOB_COOLDOWNS[kind] >= 90
        assert callable(home_works._function(kind, 1))
        result = NS(opportunity=NS(kind=kind), success=False, before=0, after=3)
        assert verified_opportunity_delta(result) == 0
        result.success = True
        assert verified_opportunity_delta(result) == 3
    assert not home_works.select(site, signals, lambda kind, now: False)


def test_job_history_distinguishes_stock_and_production(tmp_path, monkeypatch):
    from baritone_client import observability as obs

    monkeypatch.setattr(obs, "_OUTPUT_DIR", tmp_path)
    obs.emit_diagnostic("iron_farm_visit", observed_iron=55, replenished_iron=None, iron_collected=30)
    obs.emit_diagnostic("xp_farm", xp_before=42, xp_after=44, gain=2)
    obs.emit_diagnostic("cane_machine", placed=0, output=16, gain=3)
    obs.emit_diagnostic("crafter_machine", recipe="hay_block", success=False, pending="pulse")
    obs.emit_diagnostic("machine_materials", outcome="blocked", reason="insufficient_space")
    history = tmp_path / "telemetry" / "job_history.jsonl"
    iron, xp, cane, crafter, parts = map(json.loads, history.read_text().splitlines())
    assert iron["replenished_iron"] is None and iron["iron_collected"] == 30
    assert xp["gain"] == 2 and cane["gain"] == 3 and cane["output"] == 16
    assert not crafter["success"] and crafter["pending"] == "pulse"
    assert parts["reason"] == "insufficient_space"
