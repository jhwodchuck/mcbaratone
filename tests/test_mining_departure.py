"""Exercise the final preflight and the reserve during actual digging."""

import pytest

from baritone_client.automator import mining_departure, mining_gates, pack_upkeep
from baritone_client.common import mining_reserve, tunnel_miner
from tests.test_escape_kit import Client, stack, IRON


@pytest.mark.parametrize("case, expected", [
    ("ready", ""), ("late", "unsafe after"), ("kit", "kit changed"),
    ("full", "space"), ("no_tool", "kit incomplete"), ("packing_failed", "space"),
    ("early_gold", "gold pickaxe changed"),
])
def test_reserve_rechecked_after_preparation(monkeypatch, case, expected):
    client = Client()
    if case == "no_tool":
        client.slots.pop(0)
        monkeypatch.setattr("baritone_client.common.escape_kit._restock", lambda *_: False)

    def pack(*_):
        if case == "kit":
            client.slots.pop(2)
        if case == "full":
            client.slots.extend([stack("minecraft:dirt")] * 21)
        return case != "packing_failed"

    monkeypatch.setattr(pack_upkeep, "prepare_departure", pack, raising=False)
    monkeypatch.setattr(mining_gates, "departure_stock",
                        lambda *_: (None, "night") if case == "late" else (1, ""))
    reason = mining_departure.prepare_reserve(client, None, "gold", case == "early_gold")
    assert expected in reason if expected else not reason


@pytest.mark.parametrize("uses,spare,allowed", [(97, 33, True), (96, 33, False), (87, 96, True)])
def test_dig_preserves_one_full_ascent(monkeypatch, uses, spare, allowed):
    client = Client()
    client.slots[:2] = [stack(IRON, uses=uses), stack(IRON, uses=spare)]
    raw = dict(client.dispatch("get_inventory", {}), selected_slot=0)
    monkeypatch.setattr(client, "dispatch", lambda *_: raw)
    monkeypatch.setattr("baritone_client.common.inventory.select_item", lambda *a, **kw: True)
    miner = tunnel_miner.TunnelMiner(client, surface_y=80, deadline=1)
    miner.reserve_escape_pick = True
    if allowed:
        miner.equip()
    else:
        with pytest.raises(tunnel_miner.MineAbort, match="escape pickaxe reserve"):
            miner.equip()
    raw["inventory"].pop()
    with pytest.raises(tunnel_miner.MineAbort):
        mining_reserve.check_after_use(raw, 0)


@pytest.mark.parametrize("remaining", [33, 95])
def test_spend_weaker_pick_when_best_is_exactly_the_reserve(monkeypatch, remaining):
    client = Client()
    client.slots[:2] = [stack(IRON, uses=96), stack(IRON, uses=remaining)]
    raw = dict(client.dispatch("get_inventory", {}), selected_slot=0)

    def select(_client, item, *, slot, allow_swap):
        raw["selected_slot"] = slot
        return True

    monkeypatch.setattr(client, "dispatch", lambda *_: raw)
    monkeypatch.setattr("baritone_client.common.inventory.select_item", select)
    miner = tunnel_miner.TunnelMiner(client, surface_y=80, deadline=1)
    miner.reserve_escape_pick = True
    miner.equip()
    assert raw["selected_slot"] == 1


def test_gold_working_pick_and_emergency_pick_must_be_different(monkeypatch):
    from baritone_client.common import escape_kit
    client = Client()
    client.slots[0] = stack(IRON, uses=96)
    client.slots[1] = stack(escape_kit.STONE, uses=95)
    assert escape_kit.ready(client) and not escape_kit.ready(client, gold=True)
    client.slots[2]["count"] += 2
    client.slots[4]["count"] += 3
    monkeypatch.setattr(escape_kit, "_home", lambda *_: True)

    def make_spare(c):
        c.slots[2]["count"] -= 2
        c.slots[4]["count"] -= 3
        c.slots.append(stack(escape_kit.STONE, uses=131))
        return True

    monkeypatch.setattr(escape_kit, "_pick", make_spare)
    assert escape_kit.prepare(client, None, gold=True)
    chosen = []
    monkeypatch.setattr("baritone_client.common.inventory.select_item",
                        lambda _, i, slot, allow_swap: chosen.append((i, slot)) or True)
    assert mining_reserve._select_working(client, tunnel_miner.MINING_PICKAXES, True)
    assert chosen == [(IRON, 0)]
