"""Only grow storage after verified pressure in a known house."""
from collections import Counter
from contextlib import nullcontext
from types import SimpleNamespace

import pytest

from baritone_client.automator import home_capacity as capacity, machine_materials

HOME = (3, 65, 3)
LOWER, UPPER = (2, 65, 5), (2, 66, 5)
PEER = (1, 65, 1)
CHEST = capacity.CHEST
WOOD = "minecraft:oak_planks"
AIR = "minecraft:air"


def info(pos):
    return dict(zip("xyz", pos), dimension=capacity.WORLD, container_type=CHEST,
                purpose="mining_overflow", capacity_slots=27, occupied_slots=27)


@pytest.fixture
def house(monkeypatch):
    record = dict(chest=list(LOWER), pending_full=list(LOWER))
    state = SimpleNamespace(checkpoint_dir="home", save_checkpoint=lambda _: True,
                            custom_data=dict(mining_storage=record,
                                             structures=dict(starter_house=dict(origin=[0, 64, 0]))))
    rows = [info(LOWER), info(PEER)]
    stored, events, visits, actions = [], [], [], []
    catalog = SimpleNamespace(list_containers=lambda: rows, machine_cells=set(), world_id="world",
                              observe_inventory=lambda pos, slots, **kw: stored.append((pos, slots, kw)))
    blocks = {LOWER: CHEST, PEER: CHEST, (2, 65, 4): "minecraft:furnace",
              (2, 66, 6): WOOD, (1, 64, 5): WOOD, (1, 64, 2): WOOD}
    pack = Counter({WOOD: 10, "minecraft:stick": 4})
    here = SimpleNamespace(position=HOME, fault="", live="world")
    client = SimpleNamespace(transport=SimpleNamespace())

    def dispatch(route, args):
        pos = tuple(args.get(k) for k in "xyz")
        if route == "get_block":
            return dict(loaded=True, id=blocks.get(pos, AIR), state=dict(type="single", waterlogged="false"))
        if route == "get_state":
            return {}
        if route == "get_screen":
            return dict(sync_id=0, cursor_empty=True)
        assert route == "place_block" and pos == UPPER and args["support_face"] == "north"
        actions.append("place")
        if here.fault != "unchanged":
            blocks[pos] = CHEST
            pack[CHEST] -= 1
        return {}

    def observe(client, pos, **kwargs):
        assert kwargs == dict(attempts=1, allow_recovery_access=False)
        visits.append(pos)
        if here.fault == "failed_open":
            return
        filled = pos != UPPER
        if here.fault == "stale" and pos == LOWER:
            filled = False
        if here.fault == "occupied" and pos == UPPER:
            filled = True
        slots = [dict(id=WOOD if filled else AIR, slot=i, count=int(filled)) for i in range(63)]
        return dict(total_slots=63, slots=slots, sync_id=9, cursor_empty=True)

    def take(client, pos, items, **kw):
        assert items == [WOOD] and kw["target_total"] == 12 and kw["require_plain_feed"]
        pack[WOOD] += 2
        actions.append("withdraw")
        return 2

    def craft(client, item, quantity):
        assert item == CHEST and quantity == 1
        actions.append("craft")
        pack[WOOD] -= 8
        pack[CHEST] += 1
        if here.fault == "changed":
            blocks[UPPER] = "minecraft:torch"
        if here.fault == "protection":
            catalog.machine_cells.add(UPPER)
        return True

    def stand(client, pos):
        here.position = pos
        return True

    client.transport.dispatch = dispatch
    monkeypatch.setattr(capacity, "catalog_for", lambda *_: catalog)
    monkeypatch.setattr(capacity, "bind_home_surface", lambda *_: None)
    monkeypatch.setattr(capacity.shelter, "movement_guard", lambda _: nullcontext())
    monkeypatch.setattr(capacity, "expedition_identity", lambda *_: SimpleNamespace(stable_hash=here.live))
    monkeypatch.setattr(capacity.shelter, "_here", lambda _: here.position)
    monkeypatch.setattr(capacity.shelter, "_stand", stand)
    monkeypatch.setattr(capacity.shelter, "_safe", lambda *_: True)
    monkeypatch.setattr(capacity.mining_storage, "_at_home", lambda *_: True)
    monkeypatch.setattr(capacity.container_reads, "open_verified_container", observe)
    monkeypatch.setattr(capacity.harness_ops, "close_container", lambda _: None)
    monkeypatch.setattr(capacity.pack_supplies, "_pack", lambda _: (pack.copy(), 8))
    monkeypatch.setattr(capacity.pack_supplies, "_near", lambda *_: True)
    monkeypatch.setattr(capacity.pack_supplies, "gather_charcoal_logs", lambda *_: pytest.fail("tree harvest"))
    monkeypatch.setattr(machine_materials, "_sources", lambda *_: {WOOD: (18, HOME)})
    monkeypatch.setattr(capacity.pack_supplies, "withdraw_bounded_items", take)
    monkeypatch.setattr(capacity.crafting_workstation, "reuse_table", lambda _: True)
    monkeypatch.setattr(capacity.crafting, "execute_grid", craft)
    monkeypatch.setattr(capacity.inventory, "select_item", lambda *a, **kw: True)
    monkeypatch.setattr(capacity.inventory, "get_inventory", lambda _: pack)
    monkeypatch.setattr(capacity, "emit_diagnostic", lambda _, **kw: events.append(kw))
    return SimpleNamespace(**locals(), run=lambda: capacity.expand_if_needed(client, state, HOME, 10))


def test_one_shelf_is_proven_open_and_preserves_escape_reserve(house):
    assert house.run()
    assert house.events[-1]["outcome"] == "shelf_added"
    assert house.visits == [PEER, LOWER, UPPER, LOWER]
    assert house.actions == ["withdraw", "craft", "place"]
    assert house.pack[WOOD] == house.pack["minecraft:stick"] == 4
    assert house.record == dict(chest=list(UPPER), pending_full=list(UPPER))
    assert len(house.stored) == 1 and len(house.stored[0][1]) == 27
    assert house.stored[0][2]["purpose"] == "mining_overflow"
    assert not house.run()


@pytest.mark.parametrize("cause", ["private", "adjacent", "machine", "spare", "pending", "category", "unmanaged"])
def test_catalog_must_authorize_both_destinations(house, cause):
    if cause == "private":
        house.rows[0]["metadata_json"] = {"player_owned": True}
    if cause == "adjacent":
        house.rows.append(dict(info((3, 66, 5)), metadata_json={"player_owned": True}))
    if cause == "machine":
        house.catalog.machine_cells.add(PEER)
    if cause == "spare":
        house.rows.append(dict(info((1, 65, 3)), occupied_slots=25))
    if cause == "pending":
        house.record["pending_full"] = list(PEER)
    if cause == "category":
        house.rows[0]["purpose"] = "quartermaster:food"
    if cause == "unmanaged":
        house.rows[0]["metadata_json"] = {"fleet_managed": False}
    assert not house.run() and not house.visits and not house.actions


@pytest.mark.parametrize("cause", ["wall", "no_stand", "no_lid", "merge", "stale", "failed_open",
                                   "changed", "protection", "unchanged", "occupied", "no_wood", "world"])
def test_unsafe_or_uncertain_evidence_never_credits_capacity(house, cause, monkeypatch):
    house.here.fault = cause
    if cause == "wall":
        house.blocks[2, 66, 6] = AIR
    if cause == "no_stand":
        house.blocks[2, 65, 4] = AIR
    if cause == "no_lid":
        house.blocks[2, 67, 5] = WOOD
    if cause == "merge":
        house.blocks[3, 66, 5] = CHEST
    if cause == "no_wood":
        monkeypatch.setattr(machine_materials, "_sources", lambda *_: {})
    if cause == "world":
        house.here.live = "other"
    if cause in ("wall", "no_stand", "no_lid", "merge"):
        assert not house.run() and not house.visits
    else:
        assert house.run()
    assert house.events[-1]["outcome"] == "shelf_deferred"
    assert house.record["chest"] == list(LOWER) and not house.stored
    assert house.actions.count("place") == int(cause in ("unchanged", "occupied"))


@pytest.mark.parametrize("cause", ["no_peer", "lost_receipt", "unloaded"])
def test_only_proven_inaccessibility_yields_to_floor_storage(house, cause):
    house.blocks[1, 64, 2] = AIR
    if cause == "lost_receipt":
        house.blocks[UPPER] = CHEST
    if cause == "unloaded":
        house.blocks[1, 64, 2] = "minecraft:void_air"
    assert house.run() is (cause != "no_peer")
    assert not house.visits and not house.actions
