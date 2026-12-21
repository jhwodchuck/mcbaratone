"""Integrated shallow stair repair with the pending return and real corridor gates."""

import pytest

from baritone_client.common import tunnel_floor as floor, tunnel_miner
from tests.test_rearm_gap import ROUTE, exhausted, recovery, world  # noqa: F401


@pytest.mark.parametrize("fault", ["none", "deep", "fluid", "changed", "unsafe", "reserve", "false_ack", "unloaded"])
def test_guarded_patch(exhausted, monkeypatch, fault):
    w = exhausted.client
    holes = [(x, y - 1, z) for x, y, z in (ROUTE[7], ROUTE[5])]
    for x, y, z in holes:
        w.blocks.pop((x, y, z), None)
        w.blocks[x, y-1, z] = "minecraft:stone"
    if fault == "deep":
        w.blocks.pop((7, 61, 0))
    if fault == "fluid":
        w.blocks[holes[0]] = "minecraft:water"
    calls = []

    def read_block(client, cell):
        if fault == "unloaded":
            raise ValueError
        return w.blocks.get(cell, "minecraft:air")

    def select(*args, **kwargs):
        if fault == "changed":
            w.blocks[holes[0]] = "minecraft:chest"
        return True

    def place(client, cmd, x, y, z, block, expected_item, support_face):
        assert cmd == "place_block" and expected_item == block == floor.COBBLE and support_face == "up"
        calls.append((x, y, z))
        if fault != "false_ack":
            w.blocks[x, y, z] = block
        return {}

    monkeypatch.setattr(floor.pearl_shelter, "_block", read_block)
    monkeypatch.setattr(floor.pearl_shelter, "_safe", lambda *args: fault != "unsafe")
    monkeypatch.setattr(floor.inventory, "select_item", select)
    monkeypatch.setattr(tunnel_miner.TunnelMiner, "_default_count", lambda *args: 32 if fault == "reserve" else 64)
    monkeypatch.setattr(floor, "_read", place)
    assert exhausted.go() == (fault == "none")
    assert calls == (holes if fault == "none" else holes[:1] if fault == "false_ack" else [])
    assert w.pos == (ROUTE[0] if fault == "none" else ROUTE[8])
