"""Reserve and rejection telemetry must not add bridge observations."""

from types import SimpleNamespace

import pytest

from baritone_client import observability
from baritone_client.automator import food_opportunity as food
from baritone_client.automator.common.crop_opportunity import run_crop_opportunity
from baritone_client.common import farming, food_supply, livestock_food, wheat_recovery
from baritone_client.common.farm_plot_evidence import verified_crop_plot_plane


ORIGIN = (0, 64, 0)
WATER = {"id": "minecraft:water", "state": {"level": "0"}}
SOIL = {"id": "minecraft:farmland"}
WHEAT = {"id": "minecraft:wheat", "state": {"age": "7"}}


@pytest.fixture
def events(monkeypatch):
    records = []
    monkeypatch.setattr(observability, "emit_event",
                        lambda event, **fields: records.append(dict(event=event, **fields)))
    return records


def _client(blocks):
    calls = []

    def dispatch(route, payload):
        assert route == "get_block"
        position = tuple(payload[axis] for axis in "xyz")
        calls.append(position)
        return blocks.get(position, {"id": "minecraft:air"})

    return SimpleNamespace(transport=SimpleNamespace(dispatch=dispatch)), calls


@pytest.mark.parametrize("blocks,reason,counts", [
    ({ORIGIN: WATER}, "no_farmland", (1, 0, 0, 0, 50)),
    ({(1, 64, 0): SOIL, (1, 65, 0): WHEAT}, "no_source_water", (0, 1, 1, 0, 50)),
    ({ORIGIN: WATER, (1, 64, 0): SOIL}, "no_supported_crop", (1, 1, 0, 0, 50)),
    ({(-2, 64, -2): {"error": "unavailable"}}, "unreadable_block", (0, 0, 0, 1, 2)),
    ({ORIGIN: WATER, (1, 64, 0): SOIL, (1, 65, 0): WHEAT},
     "requested_crop_not_ripe", (1, 1, 1, 0, 50)),
])
def test_one_rejection_line_and_event_without_rescan(monkeypatch, capsys, events, blocks, reason, counts):
    client, calls = _client(blocks)
    monkeypatch.setattr(farming, "goto", lambda *_a, **_kw: True)
    assert not farming.harvest_wheat_farm(client, *ORIGIN, ripe_crop="minecraft:carrots")
    [line] = capsys.readouterr().out.splitlines()
    [event] = events
    assert event["event"] == "farm_plot_rejected"
    assert event["origin"] == list(ORIGIN)
    assert event["reason"] == reason and reason in line
    assert len(calls) == len(set(calls)) == counts[-1]
    for name, value in zip(("water", "farmland", "crops", "unread", "reads"), counts):
        assert event[name] == value and f"{name}={value}" in line


def test_saved_plot_preflight_reports_loss_but_success_is_quiet(events):
    client, _ = _client({ORIGIN: WATER, (1, 64, 0): SOIL, (1, 65, 0): WHEAT})
    assert verified_crop_plot_plane(client, ORIGIN)
    assert not events
    client, _ = _client({ORIGIN: WATER})
    wheat_recovery.ripe_plots(client, SimpleNamespace(custom_data={}), {}, [ORIGIN], 1)
    assert events[0]["check"] == "reserve_scan"
    assert events[0]["reason"] == "no_farmland"


def test_crop_delta_preserves_zero_grain_and_actual_meal_gain(events, capsys):
    calls = []
    reads = iter([{"minecraft:carrot": 9}, {"minecraft:carrot": 12}])
    client = SimpleNamespace(transport=SimpleNamespace(dispatch=lambda route, data: calls.append(route)))
    result = run_crop_opportunity(client, SimpleNamespace(location=ORIGIN), 1,
                                  inventory_reader=lambda _: next(reads),
                                  traveler=lambda *_a, **_kw: True, sleeper=lambda _: None)
    assert result == (True, "crop produce increased", 9, 12)
    assert calls == ["farm", "cancel"]
    [event] = events
    assert event["event"] == "food_cycle_observed" and event["source"] == "crop_farm"
    assert event["wheat_harvested"] == 0 and event["carrots_harvested"] == 3
    assert (event["reserve_before"], event["reserve_after"], event["reserve_target"]) == (5, 7, 32)
    assert "reserve=5->7/32 wheat_harvested=0" in capsys.readouterr().out


def test_baking_does_not_mask_harvest_or_misreport_lost_inventory(monkeypatch, events):
    readings = iter([{}, {}, {"minecraft:bread": 2}, {}, {}, None])

    def read(_client):
        result = next(readings)
        if result is None:
            raise RuntimeError("unavailable")
        return result

    monkeypatch.setattr(food, "get_inventory", read)
    monkeypatch.setattr(food, "_top_up_carrots", lambda *_: False)
    monkeypatch.setattr(livestock_food, "run_livestock_food_cycle",
                        lambda *_a, **_kw: SimpleNamespace(detail="no meat"))
    monkeypatch.setattr(food_supply, "run_food_cycle", lambda *_a, **_kw:
                        food_supply.FoodCycleResult(True, "baked", wheat_harvested=6, bread_crafted=2))
    assert food.run_balanced_food_production(None, None)[0]
    assert not food.run_balanced_food_production(None, None)[0]
    first, second = events
    assert first["wheat_before"] == first["wheat_after"] == 0
    assert first["wheat_harvested"] == 6 and first["bread_crafted"] == first["reserve_after"] == 2
    assert second["wheat_harvested"] == 6 and second["reserve_after"] is None


def test_sink_failure_cannot_change_refusal_or_stocked_result(monkeypatch):
    def fail(*_args, **_kwargs):
        raise OSError("telemetry unavailable")

    monkeypatch.setattr(observability, "emit_event", fail)
    client, _ = _client({ORIGIN: WATER})
    assert not verified_crop_plot_plane(client, ORIGIN)
    monkeypatch.setattr(food, "get_inventory", lambda _: {"minecraft:bread": 32})
    assert food.run_balanced_food_production(None, None) == (
        False, "expedition food reserve already met", 32, 32,
    )
