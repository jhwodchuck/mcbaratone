"""Only observed, verified escape progress may cancel a recovery hold."""
from dataclasses import replace

from tests.test_unlock_recovery import world, fail, scheduler


def test_zero_height():
    assert scheduler._position({"block_position": {"x": 5, "y": 0, "z": 9}}) == (5, 0, 9)


def test_credit_new_departure_only(world):
    data = world.state.custom_data
    data["pearl_ascent_pending"] = True
    world.signals = replace(world.signals, position=(5, 0, 9))
    assert world.decide().objective is world.obj
    fail(world)
    assert world.decide().role_hold
    world.signals = replace(world.signals, position=(5, 0, 14))
    assert world.decide().role_hold
    data["pearl_departure_receipt"] = [5, 0, 14]
    assert world.decide().objective is world.obj
    assert "pearl_departure_receipt" not in data
    fail(world)
    for z, observed in [(14, 14), (9, 9), (18, 17)]:
        data["pearl_departure_receipt"] = [5, 0, z]
        world.signals = replace(world.signals, position=(5, 0, observed))
        assert world.decide().role_hold
