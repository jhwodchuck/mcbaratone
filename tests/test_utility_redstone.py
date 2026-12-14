from unittest.mock import Mock

import pytest

from baritone_client.common import utility_redstone as redstone


def capable(client):
    client.transport.dispatch.return_value = {"capabilities": {"utility_blocks_v1": True}}


@pytest.mark.parametrize(
    "func,block,initial,arg,expected",
    [
        (redstone.toggle_lever, "minecraft:lever", {"powered": "false"}, {}, "true"),
        (redstone.pulse_button, "minecraft:stone_button", {"powered": "false"}, {}, "true"),
        (redstone.set_repeater_delay, "minecraft:repeater", {"delay": "1"}, {"delay": 2}, "2"),
        (
            redstone.set_comparator_mode,
            "minecraft:comparator",
            {"mode": "compare"},
            {"mode": "subtract"},
            "subtract",
        ),
        (
            redstone.set_daylight_mode,
            "minecraft:daylight_detector",
            {"inverted": "false"},
            {"inverted": True},
            "true",
        ),
        (redstone.step_note_pitch, "minecraft:note_block", {"note": "24"}, {}, "0"),
    ],
)
def test_controls_guard_and_verify_one_change(monkeypatch, func, block, initial, arg, expected):
    client = Mock()
    capable(client)
    observations = [
        dict(id=block, state=initial),
        dict(id=block, state=initial),
        dict(id=block, state={**initial, next(iter(initial)): expected}),
    ]
    monkeypatch.setattr(redstone, "inspect_block", Mock(side_effect=observations))
    calls = []
    monkeypatch.setattr(redstone, "_interact", lambda *a: calls.append(a) or True)
    result = func(client, 1, 2, 3, **arg)
    assert result["verified"] is True
    assert len(calls) == 1


def test_capability_missing_means_no_interaction(monkeypatch):
    client = Mock()
    client.transport.dispatch.return_value = {"capabilities": {}}
    interact = Mock()
    monkeypatch.setattr(redstone, "_interact", interact)
    assert redstone.toggle_lever(client, 1, 2, 3) is None
    interact.assert_not_called()


def test_control_rejects_state_race_and_does_not_retry(monkeypatch):
    client = Mock()
    capable(client)
    monkeypatch.setattr(
        redstone,
        "inspect_block",
        Mock(return_value={"id": "minecraft:lever", "state": {"powered": "true"}}),
    )
    interact = Mock()
    monkeypatch.setattr(redstone, "_interact", interact)
    assert redstone.toggle_lever(client, 1, 2, 3, powered=True) is None
    interact.assert_not_called()


def test_repeater_reaches_target_in_verified_steps(monkeypatch):
    client = Mock()
    capable(client)
    states = ["1", "1", "2", "2", "3"]
    monkeypatch.setattr(
        redstone,
        "inspect_block",
        Mock(side_effect=[{"id": "minecraft:repeater", "state": {"delay": s}} for s in states]),
    )
    calls = []
    monkeypatch.setattr(redstone, "_interact", lambda *a: calls.append(a) or True)
    result = redstone.set_repeater_delay(client, 1, 2, 3, 3)
    assert result["delay"] == 3 and len(result["steps"]) == 2
    assert len(calls) == 2


def test_repeater_stops_after_uncertain_step(monkeypatch):
    client = Mock()
    capable(client)
    monkeypatch.setattr(
        redstone,
        "inspect_block",
        Mock(return_value={"id": "minecraft:repeater", "state": {"delay": "1"}}),
    )
    calls = []
    monkeypatch.setattr(redstone, "_interact", lambda *a: calls.append(a) or True)
    monkeypatch.setattr(redstone.time, "sleep", lambda _: None)
    assert redstone.set_repeater_delay(client, 1, 2, 3, 3) is None
    assert len(calls) == 1


def test_sample_signal_records_transitions(monkeypatch):
    client = Mock()
    capable(client)
    monkeypatch.setattr(
        redstone,
        "inspect_block",
        Mock(
            side_effect=[
                {"id": "minecraft:detector_rail", "redstone_signal": 0},
                {"id": "minecraft:detector_rail", "redstone_signal": 7},
            ]
        ),
    )
    monkeypatch.setattr(redstone.time, "sleep", lambda _: None)
    result = redstone.sample_signal(client, 1, 2, 3, samples=2, interval=0.1)
    assert result["samples"] == [0, 7]
    assert result["transition_observed"]


def test_sample_signal_rejects_invalid_sample_and_unavailable_signal():
    client = Mock()
    capable(client)
    assert redstone.sample_signal(client, 1, 2, 3, samples=1) is None


@pytest.mark.parametrize(
    "output", [None, {"count": 4, "trigger_observed": False}, {"count": 3, "trigger_observed": True}]
)
def test_crafter_requires_trigger_and_output_gain(monkeypatch, output):
    client = Mock()
    capable(client)

    def inspect(_client, x, y, z):
        if (x, y, z) == (1, 2, 3):
            return {
                "id": "minecraft:crafter",
                "state": {"triggered": "true" if len(interact.mock_calls) else "false"},
            }
        return {
            "id": "minecraft:lever",
            "state": {"powered": "false" if len(interact.mock_calls) == 0 else "true"},
        }

    monkeypatch.setattr(redstone, "inspect_block", inspect)
    interact = Mock(return_value=True)
    monkeypatch.setattr(redstone, "_interact", interact)
    observe = Mock(side_effect=[{"count": 3, "trigger_observed": False}, output])
    ticks = iter(range(100))
    monkeypatch.setattr(redstone.time, "monotonic", lambda: next(ticks) * 0.1)
    monkeypatch.setattr(redstone.time, "sleep", lambda _: None)
    assert redstone.trigger_crafter(client, 1, 2, 3, 2, 2, 3, observe_output=observe) is None
    assert interact.call_count == 1
    observe.assert_called()


def test_crafter_succeeds_only_on_measured_output_gain(monkeypatch):
    client = Mock()
    capable(client)

    def inspect(_client, x, y, z):
        if (x, y, z) == (1, 2, 3):
            return {
                "id": "minecraft:crafter",
                "state": {"triggered": "true" if len(interact.mock_calls) else "false"},
            }
        return {
            "id": "minecraft:lever",
            "state": {"powered": "false" if len(interact.mock_calls) == 0 else "true"},
        }

    monkeypatch.setattr(redstone, "_interact", lambda *a: True)
    interact = Mock()
    monkeypatch.setattr(redstone, "_interact", interact)
    monkeypatch.setattr(redstone, "inspect_block", inspect)
    observe = Mock(
        side_effect=[{"count": 3, "trigger_observed": False}, {"count": 4, "trigger_observed": True}]
    )
    result = redstone.trigger_crafter(client, 1, 2, 3, 2, 2, 3, observe_output=observe)
    assert result["output_count_after"] > result["output_count_before"]
    assert result["verified"]


def test_crafter_requires_output_callback_and_neighbor_switch():
    client = Mock()
    capable(client)
    assert redstone.trigger_crafter(client, 1, 2, 3, 5, 5, 5, observe_output=lambda: True) is None
