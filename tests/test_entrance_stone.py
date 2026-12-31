"""Bounded resupply of a damaged mine kit on a saved route."""

from types import SimpleNamespace

import pytest

from baritone_client.common import entrance_stone as side
from baritone_client.common import escape_kit as kit
from tests.test_escape_kit import Client, LOG, PLANK, stack


@pytest.mark.parametrize("returned,delta,ready", [(True, 4, True), (False, 4, False), (True, 3, False)])
def test_wood_and_table_before_stone_and_verify_return(monkeypatch, returned, delta, ready):
    client = Client()
    client.slots.pop()
    client.slots[4]["count"] = 28
    monkeypatch.setattr(kit, "_home", lambda *_: True)

    def fetch(c, state, anchor, items, count):
        if LOG in items:
            assert count == 1
            c.slots.append(stack(LOG))
        return True

    def boards(c, item):
        assert item == PLANK
        c.slots.pop()
        c.slots[3]["count"] += 4
        return True

    def table(c):
        c.slots.append(stack(kit.TABLE))
        c.slots[3]["count"] -= 4
        return True

    def stone(c, state, anchor):
        assert kit._snapshot(c)[kit.TABLE] == 1
        c.slots[4]["count"] += delta
        return returned

    monkeypatch.setattr(kit, "_fetch", fetch)
    monkeypatch.setattr(kit.crafting_grid, "craft_planks", boards)
    monkeypatch.setattr(kit.crafting_grid, "craft_table", table)
    monkeypatch.setattr(side, "replenish", stone)
    assert kit.prepare(client, None) is ready


def test_entrance_depth_cap_and_protected_floor(monkeypatch):
    saved = [[n, 64-n, 0] for n in range(12)]
    state = SimpleNamespace(custom_data={"iron_stockpile": {"entrance": saved[0], "spine": saved}})
    def block(p):
        return side.STONE if p[1] < 64 - p[0] else "minecraft:air"
    route, protected = side._route(state, (0, 64, 10), block)
    assert len(route) == 8 and (11, 0) in protected
    assert not side._route(state, (0, 64, 99), block)[0]


@pytest.mark.parametrize("other", ["minecraft:water", "minecraft:gravel", "minecraft:air",
                                    "minecraft:stone_bricks", "minecraft:lava", None])
def test_unsafe_face_never_dug(other):
    def block(p):
        return other if p == (2, 2, 0) else side.STONE
    assert not side._sealed(block, (0, 2, 0), (1, 2, 0), set())


def test_take_four_from_sealed_sides_only(monkeypatch):
    client = Client()
    client.slots[4]["count"] = 28
    route = [(0, 65, 0), (1, 64, 0)]
    dug = []

    def dig(target, *, origin):
        assert target[2] != 0
        dug.append(target)
        client.slots[4]["count"] += 1

    miner = SimpleNamespace(client=client, dig=dig, check=lambda: True, _hop=lambda *a, **kw: None, cell=lambda: route[1])
    monkeypatch.setattr(side.pearl_shelter, "_safe", lambda *_: True)
    monkeypatch.setattr(side, "time", SimpleNamespace(sleep=lambda *_: None))
    side._collect(miner, route, {(x, 0) for x in range(-1, 3)}, lambda _: side.STONE)
    assert len(dug) == 4 and kit.ready(client)


def test_overshoot_uses_next_verified_stand(monkeypatch):
    route = [(n, 64, 0) for n in range(4)]
    hops = []
    def hop(cells, *, lookahead, timeout):
        hops.append((cells[0], lookahead))
    miner = SimpleNamespace(_hop=hop, cell=lambda: route[2] if len(hops) == 1 else route[3])
    side._collect(miner, route, set(), lambda _: "minecraft:air")
    assert hops == [(route[1], route[2]), (route[3], None)]


def test_failed_approach_marks_only_proven_route_displacement():
    route = [(n, 64, 0) for n in range(3)]
    rec = {"spine": route}
    state = SimpleNamespace(custom_data={"iron_stockpile": rec})
    for p in [route[0], (20, 60, 0), route[2]]:
        side._mark_displaced(state, SimpleNamespace(cell=lambda: p), route)
        assert bool(rec.get("return_pending")) == (p == route[2])
    assert rec["return_best_index"] == 3 and rec["return_attempts"] == 0
