"""Offline checks for fetching the cane machine's starter stalk."""
from types import SimpleNamespace as NS

import pytest

from baritone_client.automator import starter_cane as sc

HOME = (0, 64, 0)


def cane(x, y, z):
    return {"x": x, "y": y, "z": z}


def test_upper_stalks_first_and_wild_patches_only():
    found = [cane(5, 64, 0), cane(5, 65, 0),            # two tall, near
             cane(3, 64, 0),                             # single root, nearest
             cane(10, 64, 0), cane(10, 65, 0), cane(10, 66, 0),
             cane(1, 64, 1), cane(1, 65, 1),             # inside the machine
             cane(60, 64, 0), cane(60, 65, 0),           # too far from home
             cane(4, 80, 4), cane(4, 81, 4),             # too high above home
             {"x": "bad"}]
    picks = sc.candidates(found, HOME, HOME, keep_out=[(0, 0, 2, 2)])
    assert picks[0] == ((5, 65, 0), (5, 64, 0))
    assert picks[1] == ((10, 66, 0), (10, 64, 0))
    assert picks[2] == ((10, 65, 0), (10, 64, 0))
    assert picks[3] == ((3, 64, 0), (3, 64, 0))  # roots only after every upper stalk
    cells = {cell for cell, _ in picks}
    assert not cells & {(1, 65, 1), (60, 65, 0), (4, 81, 4)}


class World:
    def __init__(self, blocks, *, drops=True, breaks=True):
        self.blocks, self.drops, self.breaks = dict(blocks), drops, breaks
        self.carried, self.sent = 0, []

    def dispatch(self, command, params):
        self.sent.append((command, params))
        if command == "get_state":
            return {"block_position": {"x": 0, "y": 64, "z": 0}, "dimension": "minecraft:overworld",
                    "is_dead": False, "health": 20}
        if command == "find_blocks":
            return {"found": [cane(*c) for c, b in self.blocks.items() if b == sc.CANE]}
        if command == "get_block":
            return {"id": self.blocks.get(tuple(params[k] for k in "xyz"), "minecraft:air")}
        if command == "break_block":
            cell = tuple(params[k] for k in "xyz")
            if self.breaks:
                self.blocks[cell] = "minecraft:air"
                self.carried += self.drops
        return {}


@pytest.fixture
def patched(monkeypatch):
    monkeypatch.setattr(sc, "scan_for_threats", lambda *a, **k: [])
    monkeypatch.setattr(sc, "free_inventory_slots", lambda c: 3)
    monkeypatch.setattr(sc, "count_item", lambda c, item: c.transport.carried)
    monkeypatch.setattr(sc, "goto", lambda c, *a, **k: True)
    monkeypatch.setattr(sc.time, "sleep", lambda _: None)
    monkeypatch.setattr(sc, "emit_diagnostic", lambda *a, **k: None)


def client_for(world):
    return NS(transport=world)


def test_fetch_breaks_one_upper_stalk_and_verifies_the_gain(patched):
    world = World({(5, 64, 0): sc.CANE, (5, 65, 0): sc.CANE})
    assert sc.fetch(client_for(world), HOME) == (True, "gathered starter cane")
    assert world.blocks[(5, 64, 0)] == sc.CANE  # the root stays to regrow
    assert [p for c, p in world.sent if c == "break_block"] == [{"x": 5, "y": 65, "z": 0}]


def test_fetch_reports_why_it_failed(patched, monkeypatch):
    clock = iter(range(0, 10000, 5))
    monkeypatch.setattr(sc.time, "monotonic", lambda: next(clock))
    assert sc.fetch(client_for(World({})), HOME) == (False, "no wild cane near home")
    lost = World({(5, 64, 0): sc.CANE, (5, 65, 0): sc.CANE}, drops=False)
    ok, reason = sc.fetch(client_for(lost), HOME)
    assert not ok and reason.startswith("could not take cane")
    stuck = World({(5, 64, 0): sc.CANE, (5, 65, 0): sc.CANE}, breaks=False)
    assert not sc.fetch(client_for(stuck), HOME)[0]
    assert ("cancel", {}) in stuck.sent
    monkeypatch.setattr(sc, "scan_for_threats", lambda *a, **k: [{"type": "zombie"}])
    assert sc.fetch(client_for(World({(5, 64, 0): sc.CANE})), HOME) == (False, "hostile nearby")
