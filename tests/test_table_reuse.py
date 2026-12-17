"""Isolation and placement proof for shared home crafting stations."""

from types import SimpleNamespace

import pytest

from baritone_client.common import crafting_workstation as stations, inventory, resources
from baritone_client.common import workstation_ledger as ledger

TABLE = ledger.TABLE
OVERWORLD = "minecraft:overworld"
AIR = "minecraft:air"


class Bridge:
    def __init__(self):
        self.calls = []
        self.tables = []
        self.inventory = 1
        self.complete = True
        self.receipt = True
        self.consume = True

    def dispatch(self, route, data):
        self.calls.append((route, data))
        if route == "get_state":
            return dict(block_position=dict(x=0, y=65, z=0), dimension=OVERWORLD)
        if route == "get_screen":
            return {}
        if route == "find_blocks":
            return dict(complete=self.complete, found=[dict(zip("xyz", cell)) for cell in self.tables],
                        count=len(self.tables), center=data.get("center", dict(x=0, y=65, z=0)), dimension=OVERWORLD)
        target = tuple(data[k] for k in "xyz")
        if route == "get_block":
            return {"id": TABLE if target in self.tables else "minecraft:stone" if target[1] < 65 else AIR}
        if route == "place_block":
            self.tables.append(target)
            self.inventory -= int(self.consume)
            if not self.receipt:
                raise TimeoutError
            return dict(**data, placed=True, accepted=True, observed_block=TABLE, item=TABLE, expected_block=TABLE)
        pytest.fail(route)


@pytest.fixture
def client(monkeypatch):
    state = SimpleNamespace(custom_data={"base_location": [0, 65, 0]})
    c = SimpleNamespace(transport=Bridge(), _automation_state=state)
    monkeypatch.setattr(inventory, "count_item", lambda *_: c.transport.inventory)
    monkeypatch.setattr(inventory, "select_item", lambda *a, **k: True)
    monkeypatch.setattr(inventory, "craft", lambda *_: pytest.fail("unexpected new table"))
    monkeypatch.setattr(ledger, "sleep", lambda _: None)
    monkeypatch.setattr(stations, "_open_table_at", lambda _, target, point: target in c.transport.tables)
    return c


@pytest.mark.parametrize("carried", [0, 1])
def test_reuse_outside_old_scan_without_creating_more(client, carried):
    client.transport.inventory = carried
    client.transport.tables = [(18, 65, 0)]
    assert inventory._open_manual_crafting_table(client)
    assert client.transport.tables == [(18, 65, 0)]
    assert "temporary_workstations" not in client._automation_state.custom_data


@pytest.mark.parametrize("carried", [0, 1])
def test_inaccessible_table_is_not_absent(client, carried, monkeypatch):
    client.transport.inventory = carried
    client.transport.tables = [(1, 65, 0)]
    monkeypatch.setattr(stations, "_open_table_at", lambda *_: False)
    dispatch = client.transport.dispatch
    client.transport.dispatch = lambda cmd, data: {} if cmd == "close_screen" else dispatch(cmd, data)
    assert not inventory._open_manual_crafting_table(client)
    assert not any(cmd == "place_block" for cmd, _ in client.transport.calls)


@pytest.mark.parametrize("carried", [0, 1])
def test_partial_scan_never_allows_creation(client, carried):
    client.transport.inventory = carried
    client.transport.complete = False
    assert not inventory._open_manual_crafting_table(client)
    assert not client.transport.tables


@pytest.mark.parametrize("away", [True, False])
@pytest.mark.parametrize("change", [
    dict(center=dict(x=2, y=65, z=0)), dict(center=None), dict(dimension="minecraft:the_nether"),
    dict(dimension=None), dict(success=False), dict(status="error"), dict(count=None), dict(count=1),
])
def test_unverified_empty_scan_never_authorizes_placement(client, away, change):
    if away:
        client._automation_state.custom_data.clear()
    dispatch = client.transport.dispatch

    def observe(route, params):
        result = dispatch(route, params)
        return {"data": dict(result, **change)} if route == "find_blocks" else result

    client.transport.dispatch = observe
    assert not inventory._open_manual_crafting_table(client)
    assert not client.transport.tables


def test_verified_station_persisted_even_when_open_fails(client, monkeypatch):
    monkeypatch.setattr(stations, "_open_table_at", lambda *_: False)
    assert not inventory._open_manual_crafting_table(client)
    x, y, z = client.transport.tables[0]
    assert client._automation_state.custom_data["temporary_workstations"] == [
        dict(x=x, y=y, z=z, dimension=OVERWORLD, block=TABLE)]
    assert not ledger.place_temporary(client, (x, y, z))
    assert len(client.transport.tables) == 1


@pytest.mark.parametrize("missing", ["receipt", "consume"])
def test_uncertain_ownership_still_reuses_without_cleanup_authority(client, missing):
    setattr(client.transport, missing, False)
    assert inventory._open_manual_crafting_table(client)
    assert len(client.transport.tables) == 1
    assert "temporary_workstations" not in client._automation_state.custom_data


def test_no_placement_site_does_not_mine_or_surface(client, monkeypatch):
    from baritone_client.common import base, automation_utils

    monkeypatch.setattr(base, "open_crafting_table", lambda *_: False)
    monkeypatch.setattr(resources, "count_item", lambda *_: 0)
    monkeypatch.setattr(resources, "ensure_tool_sticks", lambda *_: True)
    monkeypatch.setattr(resources, "ensure_stone_material", lambda *_: True)
    monkeypatch.setattr(automation_utils, "_block_at", lambda *_: "minecraft:stone")
    assert not resources._craft_with_table(client, "minecraft:stone_axe", 1)
    assert not any(cmd in ("chat", "attack_block", "dig_block", "place_block") for cmd, _ in client.transport.calls)


def test_unreadable_position_does_not_bypass_home_rules(client):
    dispatch = client.transport.dispatch
    client.transport.dispatch = lambda cmd, data: {} if cmd == "get_state" else dispatch(cmd, data)
    assert ledger.near_home(client)
    assert not inventory._open_manual_crafting_table(client)
    assert not client.transport.tables


def test_chest_lid_cannot_become_station_foundation(client):
    dispatch = client.transport.dispatch
    client.transport.dispatch = lambda cmd, data: ({"id": "minecraft:chest"}
                                                   if cmd == "get_block" and data["y"] == 64
                                                   else dispatch(cmd, data))
    assert not inventory._open_manual_crafting_table(client)
    assert not client.transport.tables
