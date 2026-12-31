"""Synthetic departure kits, bounded preparation and interrupted transactions."""

from types import SimpleNamespace

import pytest

from baritone_client.common import escape_kit as kit
from baritone_client.common.tasks import PlayerDeathDetected

PLANK = "minecraft:birch_planks"
LOG = "minecraft:birch_log"
IRON = "minecraft:iron_pickaxe"


def stack(item, count=1, uses=None):
    row = dict(id=item, count=count, plain_for_crafting=True)
    if uses is not None:
        maximum = kit.PICKAXE_MAX_DAMAGE[item]
        row.update(max_damage=maximum, damage=maximum - uses, plain_for_crafting=False)
    return row


class Client:
    def __init__(self):
        self.transport = self
        self.slots = [
            stack(IRON, uses=33), stack(kit.STONE, uses=96),
            stack(kit.STICK, 4), stack(PLANK, 4), stack(kit.COBBLE, 32),
            stack(kit.TABLE),
        ]
        self.events = []

    def dispatch(self, route, params):
        if route == "close_screen":
            return {}
        assert route == "get_inventory"
        rows = self.slots + [stack("minecraft:air", 0)] * (36 - len(self.slots))
        return dict(snapshot_valid=True, inventory=[dict(r, slot=i) for i, r in enumerate(rows)])


@pytest.fixture
def client(monkeypatch):
    c = Client()
    monkeypatch.setattr(kit, "emit_diagnostic", lambda event, **kw: c.events.append(kw))
    return c


def test_usable_working_pick_and_durable_escape_pick(client):
    assert kit.ready(client)
    assert kit.prepare(client, None)
    assert client.events[-1]["reason"] == "ready"


@pytest.mark.parametrize("index,change", [
    (0, {"damage": 218}), (1, {"damage": 36}), (1, {"damage": False}),
    (1, {"max_damage": 9999}), (1, {"count": 2}),
    (2, {"count": 3}), (3, {"plain_for_crafting": False}), (4, {"count": 31}),
    (5, {"id": "minecraft:chest"}),
])
def test_unready_kit(client, index, change):
    client.slots[index].update(change)
    assert not kit.ready(client)
    assert client.events[-1]["reason"] in ("short", "unverified")


def test_missing_pack_and_survival_abort(client, monkeypatch):
    monkeypatch.setattr(client, "dispatch", lambda *a: {"inventory": []})
    assert not kit.prepare(client, None)
    assert client.events[-1]["reason"] == "unverified"

    def died(*a):
        raise PlayerDeathDetected("interrupted")

    monkeypatch.setattr(client, "dispatch", died)
    with pytest.raises(PlayerDeathDetected):
        kit.prepare(client, None)


def test_away_never_starts_another_trip(client, monkeypatch):
    client.slots.pop()
    monkeypatch.setattr(kit, "_home", lambda *_: False)
    assert not kit.prepare(client, None)
    assert client.events[-1]["reason"] == "unsafe_or_away"


def test_full_inventory_before_resupply(client):
    client.slots.pop()
    client.slots.extend([stack("minecraft:dirt")] * 31)
    assert not kit.prepare(client, None)
    assert client.events[-1]["reason"] == "pack_full"


@pytest.mark.parametrize("verified", [True, False])
def test_craft_spare_at_existing_table_and_verify_wear(client, monkeypatch, verified):
    client.slots.pop(1)
    client.slots[1].update(count=6)
    client.slots[3].update(count=35)
    monkeypatch.setattr(kit, "_home", lambda *_: True)
    monkeypatch.setattr(kit.crafting_workstation, "reuse_table", lambda _: True)

    def craft(c, item):
        assert item == kit.STONE
        c.slots[1]["count"] -= 2
        c.slots[3]["count"] -= 3
        c.slots.append(stack(item, uses=131 if verified else 7))
        return True

    monkeypatch.setattr(kit.crafting_grid, "craft_catalog_recipe", craft)
    assert kit.prepare(client, None) is verified
    assert kit.ready(client) is verified


def test_bound_tree_work_and_verify_every_craft(client, monkeypatch):
    from baritone_client.automator import charcoal_wood

    client.slots = client.slots[:2] + [stack(kit.COBBLE, 32)]
    monkeypatch.setattr(kit, "_home", lambda *_: True)
    monkeypatch.setattr(kit, "_fetch", lambda *args: True)
    calls = []

    def gather(c, state, wanted, anchor):
        calls.append(wanted)
        c.slots.append(stack(LOG, wanted))
        return wanted

    def boards(c, item):
        assert item == PLANK
        c.slots[3]["count"] -= 1
        if not c.slots[3]["count"]:
            c.slots[3] = stack("minecraft:air", 0)
        c.slots.append(stack(item, 4))
        return True

    def handles(c, counts):
        c.slots[4]["count"] -= 2
        c.slots.append(stack(kit.STICK, 4))
        return True

    def table(c):
        c.slots[5] = stack(kit.TABLE)
        return True

    monkeypatch.setattr(charcoal_wood, "gather_charcoal_logs", gather)
    monkeypatch.setattr(kit.crafting_grid, "craft_planks", boards)
    monkeypatch.setattr(kit.pearl_ascent, "_craft_recovery_sticks", handles)
    monkeypatch.setattr(kit.crafting_grid, "craft_table", table)
    assert kit.prepare(client, SimpleNamespace())
    assert calls == [3] and kit.ready(client)


def test_unconfirmed_stone_fetch_stops_before_crafting(client, monkeypatch):
    client.slots[4].update(count=7)
    monkeypatch.setattr(kit, "_home", lambda *_: True)
    calls = []
    monkeypatch.setattr(kit, "_fetch", lambda *args: calls.append(args[-1]) or False)
    assert not kit.prepare(client, None)
    assert calls == [32]
    assert client.events[-1]["reason"] == "stone_transfer_unverified"


@pytest.mark.parametrize("delta,expected", [(7, True), (0, False)])
def test_one_managed_source_with_physical_delta(client, monkeypatch, delta, expected):
    from baritone_client.automator import spent_gear, station_supplies
    from baritone_client.common import storage_access, storage_organizer

    client.slots[4].update(count=25)
    catalog = SimpleNamespace(find_item=lambda _: [
        dict(x=x, y=3, z=5, dimension="minecraft:overworld") for x in range(4)
    ])
    dispatch = client.dispatch

    def observe(route, params):
        if route == "get_state":
            return {"dimension": "minecraft:overworld"}
        if route == "get_block":
            assert params == dict(x=3, y=3, z=5)
            return dict(id="minecraft:chest", loaded=True, state={"type": "single"})
        return dispatch(route, params)

    monkeypatch.setattr(client, "dispatch", observe)
    monkeypatch.setattr(station_supplies, "_Stock", lambda _: catalog)
    monkeypatch.setattr(spent_gear, "_home_rows", lambda *a: [
        ((x, 3, 5), {"capacity_slots": 27, "managed": x > 0, "dimension": "minecraft:overworld",
                     "container_type": "minecraft:chest"}, 0) for x in range(4)
    ])
    monkeypatch.setattr(storage_organizer, "_fleet_managed", lambda row: row["managed"])
    monkeypatch.setattr(spent_gear, "reserved_home_cells", lambda *a: {(1, 3, 5)})
    monkeypatch.setattr(storage_access, "unavailable", lambda _: {(2, 3, 5)})
    monkeypatch.setattr(kit, "_home", lambda *_: True)
    calls = []

    def take(c, pos, items, **kwargs):
        calls.append(pos)
        assert kwargs["target_total"] == 32 and not kwargs["allow_recovery_access"]
        assert kwargs["require_plain_feed"] and items == [kit.COBBLE]
        c.slots[4]["count"] += delta
        return 7

    monkeypatch.setattr(kit, "withdraw_bounded_items", take)
    assert kit.prepare(client, None) is expected
    assert calls == [(3, 3, 5)]
