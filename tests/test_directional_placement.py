"""Contract checks for one observed directional placement, offline only."""

from types import SimpleNamespace

import pytest

from baritone_client.common import directional_placement as dp


POS = (3, 65, 8)


class Bridge:
    def __init__(self, item="minecraft:piston", facing="east", state=None):
        self.item, self.facing = item, facing
        self.placed_state = state or {"facing": facing}
        self.target = dict(id="minecraft:air", loaded=True, state={})
        self.support = dict(id="minecraft:stone", loaded=True, state={})
        self.calls = []
        self.cap = True
        self.live = dict(is_pathing=False, path_calculating=False, dimension="minecraft:overworld",
                         game_mode="survival", is_dead=False, is_on_ground=True, health=20,
                         on_fire=False, eyes_in_water=False)
        self.receipt = dict(placed=True, postcondition_verified=True, expected_block=item,
                            observed_block=item, facing=facing, x=3, y=65, z=8)
        self.screen = dict(cursor_empty=True, sync_id=0)
        self.inventory = dict(snapshot_valid=True, selected_slot=0, inventory=[
            dict(slot=i, count=int(i == 0), id=item if i == 0 else "minecraft:air") for i in range(36)
        ])
        self.transport = SimpleNamespace(dispatch=self.dispatch)

    def dispatch(self, route, payload):
        self.calls.append((route, payload))
        if route == "get_version":
            return {"data": {"capabilities": {"directional_placement_v1": self.cap}}}
        if route == "get_state":
            return self.live
        if route == "get_block":
            return self.target if tuple(payload[k] for k in "xyz") == POS else self.support
        if route == "get_inventory":
            return self.inventory
        if route == "get_screen":
            return self.screen
        if route == "select_slot":
            return {}
        if route == "place_block":
            self.target = dict(id=self.item, loaded=True, state=self.placed_state)
            if self.receipt is None:
                raise TimeoutError("lost acknowledgement")
            return self.receipt
        pytest.fail(route)

    def build(self, **kwargs):
        return dp.place_directional(self, POS, self.item, self.facing, **kwargs)

    def mutations(self):
        return [p for r, p in self.calls if r == "place_block"]


@pytest.mark.parametrize("item,direction,face,anchor,state", [
    ("piston", "north", "up", (3, 64, 8), {"facing": "north"}),
    ("sticky_piston", "south", "up", (3, 64, 8), {"facing": "south"}),
    ("observer", "east", "up", (3, 64, 8), {"facing": "east"}),
    ("crafter", "east", "up", (3, 64, 8), {"orientation": "east_up"}),
    ("hopper", "north", "south", (3, 65, 7), {"facing": "north"}),
    ("hopper", "west", "east", (2, 65, 8), {"facing": "west"}),
    ("hopper", "down", "up", (3, 64, 8), {"facing": "down"}),
    ("stone_button", "north", "north", (3, 65, 9), {"face": "wall", "facing": "north"}),
])
def test_exact_single_attempt_and_idempotent_resume(item, direction, face, anchor, state):
    name = "minecraft:" + item
    bridge = Bridge(name, direction, state)
    assert bridge.build()
    assert bridge.build()
    assert not dp.place_directional(bridge, POS, name, direction, require_air=True)
    assert dp.matches_directional(bridge, POS, name, direction)
    assert bridge.mutations() == [dict(x=3, y=65, z=8, block=name, expected_item=name,
                                       expected_placed_block=name, support_face=face, facing=direction)]
    assert ("get_block", dict(zip("xyz", anchor))) in bridge.calls
    assert not any(r == "select_slot" for r, _ in bridge.calls)


@pytest.mark.parametrize("change", [
    lambda b: setattr(b, "cap", False), lambda b: setattr(b, "cap", "true"),
    lambda b: b.live.update(is_pathing=True), lambda b: b.live.update(game_mode="creative"),
    lambda b: b.live.pop("is_on_ground"), lambda b: b.target.update(loaded=False),
    lambda b: b.target.update(id="minecraft:void_air"), lambda b: b.target.update(success=False),
    lambda b: b.target.update(id=b.item, state={"facing": "south"}),
    lambda b: b.target.update(id="minecraft:chest"), lambda b: b.support.update(id="minecraft:water"),
    lambda b: b.support.pop("state"), lambda b: b.inventory.update(snapshot_valid=False),
    lambda b: b.screen.update(cursor_empty=False), lambda b: b.screen.update(sync_id=3),
    lambda b: b.inventory.update(selected_slot=2),
])
def test_uncertain_state_never_places(change):
    bridge = Bridge()
    change(bridge)
    assert not bridge.build()
    assert not bridge.mutations()


@pytest.mark.parametrize("change", [
    lambda b: b.receipt.update(x=1), lambda b: b.receipt.update(success=False),
    lambda b: b.receipt.update(placed=False), lambda b: b.receipt.update(facing="west"),
    lambda b: b.receipt.pop("postcondition_verified"), lambda b: setattr(b, "receipt", None),
    lambda b: b.placed_state.update(facing="west"), lambda b: b.placed_state.clear(),
])
def test_missing_or_inconsistent_confirmation_never_repeats_click(monkeypatch, change):
    monkeypatch.setattr(dp.time, "sleep", lambda *_: None)
    bridge = Bridge()
    change(bridge)
    assert not bridge.build()
    assert len(bridge.mutations()) == 1


def test_conflicts_and_unsupported_requests_rejected_before_selection():
    bridge = Bridge()
    assert not bridge.build(properties={"facing": "west"})
    assert not dp.place_directional(bridge, POS, "minecraft:piston", "down")
    assert not dp.place_directional(bridge, POS, "minecraft:stone", "east")
    assert not dp.place_directional(bridge, (True, 65, 8), "minecraft:piston", "east")
    assert not bridge.calls


def test_properties_and_survival_signals(monkeypatch):
    monkeypatch.setattr(dp.time, "sleep", lambda *_: None)
    bridge = Bridge()
    assert not bridge.build(properties={"extended": "false"})
    assert not dp.matches_directional(bridge, POS, bridge.item, "east", properties={"extended": "false"})
    bridge.live["is_dead"] = True
    with pytest.raises(dp.PlayerDeathDetected):
        bridge.build()


def test_selects_once_then_checks_changed_support_before_placing():
    bridge = Bridge()
    bridge.inventory["selected_slot"] = 2

    def dispatch(route, payload):
        if route == "select_slot":
            bridge.inventory["selected_slot"] = payload["slot"]
            bridge.support = dict(bridge.support, state={"powered": "true"})
        return bridge.dispatch(route, payload)

    bridge.transport.dispatch = dispatch
    assert not bridge.build()
    assert [r for r, _ in bridge.calls if r == "select_slot"] == ["select_slot"]
    assert not bridge.mutations()
