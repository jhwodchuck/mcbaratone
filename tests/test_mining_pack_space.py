"""Home chest selection must be justified by the pack and verified after every stop."""

from types import SimpleNamespace

import pytest

from baritone_client import observability
from baritone_client.automator import iron_preparation, mining_storage, spent_gear
from baritone_client.common import food_workstation, inventory, storage_catalog
from baritone_client.core.exceptions import CommandError
from tests.test_iron_preparation import setup

ANCHOR = (0, 70, 0)
SPOIL = {"minecraft:nether_wart_block", "minecraft:weeping_vines", "minecraft:polished_diorite"}
CHEST = (2, 70, 0)
OTHER = (5, 70, 0)


@pytest.fixture
def home(monkeypatch):
    names = sorted(SPOIL) + ["minecraft:" + i for i in (
        "cobblestone", "wheat_seeds", "oak_sapling", "iron_pickaxe", "iron_helmet", "bread",
        "torch", "coal", "oak_planks", "raw_iron", "gold_ingot", "iron_ingot", "carrot",
    )]
    names += ["minecraft:water_bucket"] * (27 - len(names))
    slots = [dict(slot=i, id=name, count=1) for i, name in enumerate(names)]
    slots += [dict(slot=i, id="minecraft:air", count=0) for i in range(27, 36)]
    pack = SimpleNamespace(slots=slots, events=[], calls=[], valid=True, targets=[(CHEST, SPOIL)])
    pack.client = SimpleNamespace(transport=SimpleNamespace(dispatch=lambda route, payload: {
        "inventory": slots, "snapshot_valid": pack.valid,
    }))
    pack.rows = []
    monkeypatch.setattr(storage_catalog, "catalog_for", lambda *_: SimpleNamespace(list_containers=lambda: pack.rows))
    monkeypatch.setattr(food_workstation, "_fresh_safe_position", lambda *a, **kw: ANCHOR)
    monkeypatch.setattr(spent_gear, "home_deposit_targets", lambda *_: pack.targets)
    monkeypatch.setattr(observability, "emit_diagnostic", lambda event, **data: pack.events.append((event, data)))
    monkeypatch.setattr(inventory, "deposit_excess_to_chest", lambda c, p, **kw: pack.calls.append((p, kw)) or 1)
    return pack


def bank(home):
    return mining_storage.bank_home_excess(home.client, object(), ANCHOR, 10)


def test_only_excess_is_considered_and_partial_transfer_is_not_a_free_slot(home):
    home.targets = [(CHEST, {r["id"] for r in home.slots})]
    assert not bank(home)
    assert home.calls[0][1]["deposit_items"] == SPOIL
    assert home.events == [("pack_space", dict(
        free_before=9, free_after=9, required=10, attempted=[CHEST],
        eligible=sorted(SPOIL), outcome="insufficient_space",
    ))]


@pytest.mark.parametrize("change", ["missing", "partial", "duplicate", "stale", "ambiguous"])
def test_incomplete_inventory_makes_no_chest_or_movement_requests(home, monkeypatch, change):
    monkeypatch.setattr(food_workstation, "_fresh_safe_position", lambda *a, **kw: pytest.fail("left inventory"))
    if change == "missing":
        home.client.transport.dispatch = lambda *_: {}
    elif change == "partial":
        home.slots.pop()
    elif change == "duplicate":
        home.slots[-1]["slot"] = 0
    elif change == "stale":
        home.valid = False
    else:
        home.slots[0]["count"] = 0
    assert not bank(home)
    assert not home.calls and home.events[-1][1]["free_after"] is None


@pytest.mark.parametrize("cell", [(3, 70, 0), (2, 65, 0), (40, 70, 0)])
def test_possible_player_owned_half_and_nonlocal_storage_are_skipped(home, cell):
    home.rows = [dict(x=4, y=70, z=0, dimension="minecraft:overworld", metadata_json={"player_owned": True})]
    home.targets = [(cell, SPOIL)]
    assert not bank(home)
    assert not home.calls and home.events[-1][1]["outcome"] == "no_safe_target"


def test_second_chest_takes_matching_stock_before_purge(setup, home, monkeypatch):
    setup.free, setup.tool = 9, True
    monkeypatch.setattr(inventory, "resolve_storage_location", lambda *a, **kw: None)
    home.targets = [(CHEST, SPOIL), (OTHER, {home.slots[0]["id"]})]

    def transfer(client, chest, **kw):
        home.calls.append(chest)
        if chest == CHEST:
            raise CommandError("stale target")
        assert kw["deposit_items"] == {home.slots[0]["id"]}
        home.slots[0].update(id="minecraft:air", count=0)
        setup.free += 1
        return 0

    monkeypatch.setattr(inventory, "deposit_excess_to_chest", transfer)
    assert iron_preparation.prepare_iron_inventory(home.client, object()) == ""
    assert home.calls == [CHEST, OTHER]
    assert not setup.purges and not setup.drops
    assert home.events[-1][1]["free_after"] == 10


def test_uncertain_result_stops_before_opening_another_chest(home, monkeypatch):
    home.targets.append((OTHER, SPOIL))

    def transfer(client, chest, **kw):
        home.calls.append(chest)
        home.valid = False
        return 1

    monkeypatch.setattr(inventory, "deposit_excess_to_chest", transfer)
    assert not bank(home)
    assert home.calls == [CHEST]
    assert home.events[-1][1]["free_after"] is None
