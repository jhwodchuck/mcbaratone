"""Bed use requires positive observations, independent of command receipts."""

from types import SimpleNamespace

import pytest

from baritone_client.automator import bed_action, storm_rest

BED = (8, 63, 5)


class Bridge:
    def __init__(self, samples, **changes):
        self.state = dict(block_position=dict(zip("xyz", BED)), dimension="minecraft:overworld",
                          health=20, is_dead=False, is_sleeping=False)
        self.state.update(changes)
        self.samples = iter(samples)
        self.calls = []
        self.block = "minecraft:blue_bed"
        self.transport = SimpleNamespace(dispatch=self.dispatch)
        self.used = False

    def dispatch(self, route, args):
        self.calls.append((route, args))
        if route == "get_state" and self.used:
            sample = next(self.samples)
            if isinstance(sample, Exception):
                raise sample
            return {**self.state, **(sample if isinstance(sample, dict) else {"is_sleeping": sample})}
        if route == "get_state":
            return self.state
        if route == "get_block":
            return {"id": self.block}
        if route == "interact_block":
            self.used = True
        return {}


@pytest.fixture(autouse=True)
def clear(monkeypatch):
    monkeypatch.setattr(storm_rest, "_ground_threat", lambda client: False)


def run(client):
    return bed_action.lie_down(client, BED, lambda _: None)


def test_observed_sleep_and_natural_wake(monkeypatch):
    client = Bridge([False, True, True, True, False])
    events = []
    monkeypatch.setattr(bed_action, "emit_diagnostic", lambda name, **kw: events.append((name, kw)))
    assert run(client) == ""
    assert ("interact_block", dict(x=8, y=63, z=5, expected_dimension="minecraft:overworld",
                                   expected_block=client.block)) in client.calls
    assert events == [("bed_entered", {"evidence": "is_sleeping"}),
                      ("bed_exited", {"sleeping_samples": 3, "wake_requested": False})]
    assert ("wake_up", {}) not in client.calls


@pytest.mark.parametrize("change", [
    {"dimension": "minecraft:the_nether"}, {"dimension": "custom:overworld"},
    {"is_dead": True}, {"is_sleeping": True}, {"is_sleeping": "false"},
    {"on_fire": True}, {"eyes_in_water": True}, {"health": 1}, {"can_sleep_here": False},
    {"block_position": {"x": 8, "y": 71, "z": 5}}, {"screen": "InventoryScreen"},
])
def test_fail_closed_before_interaction(change):
    client = Bridge([], **change)
    assert run(client)
    assert not client.used


def test_recheck_bed_and_threat_before_use(monkeypatch):
    missing = Bridge([])
    missing.block = "minecraft:air"
    assert run(missing) == "bed missing"
    assert not missing.used
    monkeypatch.setattr(storm_rest, "_ground_threat", lambda client: True)
    unsafe = Bridge([])
    assert run(unsafe) and not unsafe.used


@pytest.mark.parametrize("samples", [
    [False] * 8, [True, False], [True, True, None], [True, True, {"is_dead": True}],
    [True, True, {"dimension": "minecraft:the_end"}], [TimeoutError()],
])
def test_no_credit_without_sustained_sleep_then_wake(samples):
    client = Bridge(samples)
    assert run(client)
    assert sum(route == "interact_block" for route, _ in client.calls) == 1


@pytest.mark.parametrize("woke", [True, False])
def test_wake_request_requires_observed_exit(woke):
    client = Bridge([True] * 8 + [not woke] * 4)
    assert (run(client) == "") is woke
    assert client.calls.count(("wake_up", {})) == 1


@pytest.mark.parametrize("woke", [True, False])
def test_legacy_gui_must_prove_entry_and_exit(woke):
    client = Bridge([{"screen": "InBedChatScreen"}] * 7 +
                    [{"screen": "none" if woke else "InBedChatScreen"}], screen="none")
    del client.state["is_sleeping"]
    assert (run(client) == "") is woke
    assert ("wake_up", {}) not in client.calls
    assert ("close_screen", {}) not in client.calls

def test_uncertain_interaction_observed_not_repeated():
    client = Bridge([True, TimeoutError(), True, True, False])

    def dispatch(route, args):
        result = client.dispatch(route, args)
        if route == "interact_block":
            raise TimeoutError()
        return result

    client.transport.dispatch = dispatch
    assert run(client) == ""
    assert sum(route == "interact_block" for route, _ in client.calls) == 1
