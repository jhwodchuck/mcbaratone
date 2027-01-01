from types import SimpleNamespace

import pytest

from baritone_client.automator import charcoal_wood as wood


@pytest.fixture
def tree(monkeypatch):
    blocks = {(20, 70 + dy, 0): "minecraft:oak_log" for dy in range(5)}
    blocks[(20, 69, 0)] = "minecraft:grass_block"
    blocks[(21, 69, 0)] = "minecraft:grass_block"
    blocks[(21, 74, 0)] = "minecraft:oak_leaves"
    live = {"health": 20, "food_level": 20, "world_time": 1000,
            "dimension": "minecraft:overworld", "is_dead": False,
            "block_position": {"x": 0, "y": 70, "z": 0}}
    inventory, digs, trips = {}, [], []

    def dispatch(route, payload):
        if route == "get_state":
            return live
        if route == "find_blocks":
            assert payload["radius"] == wood.REACH == 64 and payload["limit"] == wood.LOG_LIMIT == 1000
            return {"found": [{"x": 20, "y": 70, "z": 0}]}
        if route == "get_block":
            return {"id": blocks.get(tuple(payload[a] for a in ("x", "y", "z")), "minecraft:air")}
        if route == "dig_block":
            cell = tuple(payload[a] for a in ("x", "y", "z"))
            digs.append(cell)
            inventory[blocks.pop(cell)] = inventory.get("minecraft:oak_log", 0) + 1
            return {"success": True}
        pytest.fail(f"unexpected route {route}")

    client = SimpleNamespace(transport=SimpleNamespace(dispatch=dispatch), _protected_home_anchor=(0, 70, 0))
    monkeypatch.setattr("baritone_client.common.inventory.count_item", lambda _c, item: inventory.get(item, 0))
    monkeypatch.setattr("baritone_client.common.combat.scan_for_threats", lambda *_a, **_kw: [])
    monkeypatch.setattr(wood, "_travel", lambda _c, *xyz: trips.append(xyz) or True)
    monkeypatch.setattr(wood.time, "sleep", lambda _s: None)
    # Home storage is empty unless a test stocks it.
    monkeypatch.setattr("baritone_client.automator.home_grove.fetch_saplings", lambda *_a, **_kw: None)
    return client, SimpleNamespace(custom_data={}), blocks, live, inventory, digs, trips


def test_small_verified_trunk_supplies_charcoal_and_returns_home(tree):
    client, state, _blocks, _live, inventory, digs, trips = tree
    assert wood.gather_charcoal_logs(client, state, 5, (0, 70, 0)) == 5
    assert inventory["minecraft:oak_log"] == 5 and len(digs) == 5
    assert trips[-1] == (0, 70, 0)
    assert state.custom_data["charcoal_wood"]["logs_harvested"] == 5


@pytest.mark.parametrize("case", ["night", "threat", "unknown_entities", "unsupported", "no_leaves", "protected_structure"])
def test_uncertain_or_unsafe_tree_work_never_digs(tree, monkeypatch, case):
    client, state, blocks, live, _inventory, digs, _trips = tree
    if case == "night":
        live["world_time"] = 13000
    elif case == "threat":
        monkeypatch.setattr("baritone_client.common.combat.scan_for_threats", lambda *_a, **_kw: [{"type": "minecraft:creeper"}])
    elif case == "unknown_entities":
        def unavailable(*_a, **_kw):
            raise RuntimeError("entity telemetry unavailable")
        monkeypatch.setattr("baritone_client.common.combat.scan_for_threats", unavailable)
    elif case == "unsupported":
        blocks.pop((21, 69, 0))
    elif case == "no_leaves":
        blocks.pop((21, 74, 0))
    else:
        blocks[(20, 69, 0)] = "minecraft:oak_planks"
    assert wood.gather_charcoal_logs(client, state, 5, (0, 70, 0)) == 0
    assert not digs


def test_ray_rejection_cools_down_the_failed_tree_and_preserves_home_return(tree):
    client, state, _blocks, _live, _inventory, digs, trips = tree
    original = client.transport.dispatch

    def rejected(route, payload):
        if route == "dig_block":
            raise RuntimeError("not visible on a real block ray")
        return original(route, payload)

    client.transport.dispatch = rejected
    assert wood.gather_charcoal_logs(client, state, 5, (0, 70, 0)) == 0
    assert trips[-1] == (0, 70, 0) and not digs
    attempts = len(trips)
    assert wood.gather_charcoal_logs(client, state, 5, (0, 70, 0)) == 0
    assert len(trips) == attempts


@pytest.mark.parametrize("cover", ["leaf_litter", "short_grass", "fern"])
def test_noncolliding_ground_cover_keeps_supported_tree_stand_usable(tree, cover):
    client, state, blocks, _live, inventory, digs, trips = tree
    blocks[(21, 70, 0)] = "minecraft:" + cover
    assert wood.gather_charcoal_logs(client, state, 5, (0, 70, 0)) == 5
    assert inventory["minecraft:oak_log"] == 5
    assert digs == [(20, 70 + dy, 0) for dy in range(5)]
    assert trips[0] == (21, 70, 0) and trips[-1] == (0, 70, 0)


@pytest.mark.parametrize("obstruction", ["water", "oak_leaves", "stone"])
def test_ground_cover_allowance_does_not_admit_obstructed_stands(tree, obstruction):
    client, state, blocks, _live, _inventory, digs, trips = tree
    blocks[(21, 70, 0)] = "minecraft:" + obstruction
    assert wood.gather_charcoal_logs(client, state, 5, (0, 70, 0)) == 0
    assert not digs and not trips


def test_tree_below_protected_surface_floor_is_not_admitted(tree):
    client, state, _blocks, _live, _inventory, digs, trips = tree
    client._protected_home_anchor = (0, 73, 0)
    assert wood.gather_charcoal_logs(client, state, 5, (0, 73, 0)) == 0
    assert not digs and not trips


def test_progressive_break_waits_for_actual_removal_before_collecting(tree):
    client, state, blocks, _live, inventory, digs, trips = tree
    original = client.transport.dispatch
    pending = {}
    def dispatch(route, payload):
        cell = tuple(payload.get(a) for a in ("x", "y", "z"))
        if route == "dig_block":
            pending[cell] = 5
            return {"started": True}
        if route == "get_block" and cell in pending:
            pending[cell] -= 1
            if pending[cell] == 0:
                original("dig_block", dict(zip(("x", "y", "z"), cell)))
                pending.pop(cell)
        return original(route, payload)
    client.transport.dispatch = dispatch
    assert wood.gather_charcoal_logs(client, state, 1, (0, 70, 0)) == 1
    assert inventory["minecraft:oak_log"] == 1 and digs == [(20, 70, 0)]
    assert trips[-1] == (0, 70, 0)


def test_acknowledged_but_unchanged_log_is_stopped_without_false_credit(tree):
    client, state, _blocks, _live, _inventory, digs, trips = tree
    original = client.transport.dispatch
    stopped = []
    def dispatch(route, payload):
        if route == "dig_block":return {"started": True}
        if route == "stop":stopped.append(True);return {"success": True}
        return original(route, payload)
    client.transport.dispatch = dispatch
    assert wood.gather_charcoal_logs(client, state, 1, (0, 70, 0)) == 0
    assert stopped == [True] and not digs
    assert trips[-1] == (0, 70, 0)


def test_lighting_zone_centre_does_not_replace_the_saved_home_return(tree):
    client, state, _blocks, _live, _inventory, _digs, trips = tree
    assert wood.gather_charcoal_logs(client, state, 1, (5, 70, 5)) == 1
    assert trips[-1] == client._protected_home_anchor


@pytest.mark.parametrize("failure", ["unknown_block", "threat_telemetry"])
def test_progressive_break_stops_on_uncertain_observation(tree, monkeypatch, failure):
    client, _state, _blocks, _live, _inventory, _digs, _trips = tree
    original = client.transport.dispatch
    stopped = []
    def dispatch(route, payload):
        if route == "dig_block":return {"started": True}
        if route == "stop":stopped.append(True);return {}
        if route == "get_block" and failure == "unknown_block":return {"id": "minecraft:void_air"}
        return original(route, payload)
    client.transport.dispatch = dispatch
    if failure == "threat_telemetry":
        def unavailable(*_args):raise RuntimeError("telemetry unavailable")
        monkeypatch.setattr(wood, "_safe", unavailable)
        with pytest.raises(RuntimeError, match="telemetry unavailable"):
            wood._break_log(client, (20, 70, 0), "minecraft:oak_log", (0, 70, 0))
    else:
        assert not wood._break_log(client, (20, 70, 0), "minecraft:oak_log", (0, 70, 0))
    assert stopped == [True]


def test_no_usable_trunk_says_so(tree, capsys):
    """A silent zero hid why A1 never made sticks for its iron-trip torches."""
    client, state, _blocks, _live, _inventory, digs, _trips = tree
    client._protected_home_anchor = (0, 73, 0)
    assert wood.gather_charcoal_logs(client, state, 5, (0, 73, 0)) == 0
    assert "no natural trunk" in capsys.readouterr().out


def _far_tree(tree, monkeypatch, x):
    """One in-band trunk ``x`` blocks east of home and nothing nearer."""
    client, state, blocks, _live, inventory, digs, trips = tree
    blocks.clear()
    blocks.update({(x, 70 + dy, 0): "minecraft:oak_log" for dy in range(5)})
    blocks[(x, 69, 0)] = blocks[(x + 1, 69, 0)] = "minecraft:grass_block"
    blocks[(x + 1, 74, 0)] = "minecraft:oak_leaves"
    original = client.transport.dispatch

    def dispatch(route, payload):
        if route == "find_blocks":
            return {"found": [{"x": x, "y": 70 + dy, "z": 0, "distance": float(x)} for dy in range(5)]}
        return original(route, payload)

    client.transport.dispatch = dispatch
    placed = []
    monkeypatch.setattr(
        "baritone_client.common.harness_ops.place_block_exact",
        lambda _c, *cell, allow_break=True: placed.append(cell) or True,
    )
    return client, state, inventory, digs, trips, placed


def test_a1_replay_in_band_trunk_beyond_48_blocks_is_harvested(tree, monkeypatch):
    """A1 2026-12-10: no in-band trunk within 48 m; 12 stood 48-64 m away."""
    client, state, inventory, digs, trips, _placed = _far_tree(tree, monkeypatch, 55)
    assert wood.gather_charcoal_logs(client, state, 5, (0, 70, 0)) == 5
    assert len(digs) == 5 and trips[0] == (56, 70, 0) and trips[-1] == (0, 70, 0)


def test_trunk_beyond_reach_is_left(tree, monkeypatch):
    client, state, _inventory, digs, trips, _placed = _far_tree(tree, monkeypatch, wood.REACH + 2)
    assert wood.gather_charcoal_logs(client, state, 5, (0, 70, 0)) == 0
    assert not digs and not trips


def test_felled_trunk_is_replanted_with_any_carried_sapling(tree, monkeypatch):
    client, state, inventory, _digs, _trips, placed = _far_tree(tree, monkeypatch, 20)
    inventory["minecraft:birch_sapling"] = 2  # no oak sapling carried
    wood.gather_charcoal_logs(client, state, 5, (0, 70, 0))
    assert placed == [(20, 70, 0, "minecraft:birch_sapling")]


def test_same_kind_sapling_is_preferred_for_the_replant(tree, monkeypatch):
    client, state, inventory, _digs, _trips, placed = _far_tree(tree, monkeypatch, 20)
    inventory.update({"minecraft:birch_sapling": 2, "minecraft:oak_sapling": 1})
    wood.gather_charcoal_logs(client, state, 5, (0, 70, 0))
    assert placed == [(20, 70, 0, "minecraft:oak_sapling")]


@pytest.fixture
def storage(tree, monkeypatch):
    """Home chests holding saplings; placement turns the cell into the sapling."""
    blocks = tree[2]
    client, state, inventory, digs, trips, _placed = _far_tree(tree, monkeypatch, 55)
    stored = {"minecraft:oak_sapling": 8}
    fetches, placed = [], []

    def fetch(_client, _state, anchor, wanted, kinds):
        fetches.append((tuple(anchor), wanted, tuple(kinds), len(trips)))
        for kind in kinds:
            if stored.get(kind):
                inventory[kind] = inventory.get(kind, 0) + stored.pop(kind)  # a whole stack comes out
                return

    def place(_client, x, y, z, item, allow_break=True):
        placed.append(((x, y, z), item, allow_break))
        blocks[(x, y, z)] = item
        inventory[item] -= 1
        return True

    monkeypatch.setattr("baritone_client.automator.home_grove.fetch_saplings", fetch)
    monkeypatch.setattr("baritone_client.common.harness_ops.place_block_exact", place)
    return SimpleNamespace(client=client, state=state, inventory=inventory, digs=digs, trips=trips,
                           stored=stored, fetches=fetches, placed=placed)


def test_a1_replay_harvest_fetches_a_sapling_from_home_and_replants(storage, capsys):
    """A1 2026-12-10: the 63 m oak fell at 09:50 with no sapling carried; prep
    had banked the grove's spare seven a minute before."""
    assert wood.gather_charcoal_logs(storage.client, storage.state, 5, (0, 70, 0)) == 5
    assert len(storage.fetches) == 1
    anchor, wanted, kinds, trips_before = storage.fetches[0]
    assert anchor == (0, 70, 0) and wanted == 1 and kinds[0] == "minecraft:oak_sapling"
    assert trips_before == 0  # fetched at home, before walking out to the tree
    assert storage.placed == [((55, 70, 0), "minecraft:oak_sapling", False)]
    assert storage.inventory["minecraft:oak_sapling"] == 7
    assert storage.state.custom_data["charcoal_wood"]["replanted"] == 1
    assert "replanted minecraft:oak_sapling at (55, 70, 0)" in capsys.readouterr().out
    assert storage.trips[-1] == (0, 70, 0)


def test_a_carried_sapling_needs_no_storage_visit(storage):
    storage.inventory["minecraft:birch_sapling"] = 1
    wood.gather_charcoal_logs(storage.client, storage.state, 5, (0, 70, 0))
    assert not storage.fetches
    assert storage.placed == [((55, 70, 0), "minecraft:birch_sapling", False)]


def test_no_sapling_at_home_still_harvests_and_says_so(storage, capsys):
    storage.stored.clear()
    assert wood.gather_charcoal_logs(storage.client, storage.state, 5, (0, 70, 0)) == 5
    assert len(storage.fetches) == 1 and not storage.placed
    assert "no sapling to replant" in capsys.readouterr().out
    assert "replanted" not in storage.state.custom_data["charcoal_wood"]


def test_no_trunk_means_no_storage_visit(tree, monkeypatch):
    client, state, _blocks, _live, _inventory, _digs, _trips = tree
    fetches = []
    monkeypatch.setattr("baritone_client.automator.home_grove.fetch_saplings",
                        lambda *a, **_kw: fetches.append(a))
    client._protected_home_anchor = (0, 73, 0)  # the only trunk is out of band
    assert wood.gather_charcoal_logs(client, state, 5, (0, 73, 0)) == 0
    assert not fetches


def test_an_unverified_replant_is_not_counted(storage, monkeypatch, capsys):
    monkeypatch.setattr("baritone_client.common.harness_ops.place_block_exact",
                        lambda *_a, **_kw: True)  # acknowledged, but the cell stays air
    wood.gather_charcoal_logs(storage.client, storage.state, 5, (0, 70, 0))
    assert "replanted" not in storage.state.custom_data["charcoal_wood"]
    assert "replanted" not in capsys.readouterr().out


@pytest.mark.parametrize("log, first", [
    ("minecraft:birch_log", "minecraft:birch_sapling"),
    ("minecraft:oak_log", "minecraft:oak_sapling"),
    ("minecraft:dark_oak_log", "minecraft:oak_sapling"),
    ("minecraft:pale_oak_log", "minecraft:oak_sapling"),
    ("minecraft:mangrove_log", "minecraft:oak_sapling"),
])
def test_a_trunk_is_replanted_with_a_kind_that_grows_alone(log, first):
    from baritone_client.automator.home_grove import SAPLINGS

    kinds = wood._replant_kinds(log)
    assert kinds[0] == first and sorted(kinds) == sorted(SAPLINGS)


@pytest.mark.parametrize("rise,expected", [(6, 3), (7, 0)])
def test_gentle_rise_has_a_bounded_height(tree, rise, expected):
    client, state, _, _, _, digs, _ = tree
    client._protected_home_anchor = (0, 70 - rise, 0)
    assert wood.gather_charcoal_logs(client, state, 3, client._protected_home_anchor) == expected
    assert len(digs) == expected


def test_trunk_outside_collection_radius_is_left(tree, monkeypatch):
    client, state, _, digs, trips, _ = _far_tree(tree, monkeypatch, 64)
    client._protected_home_anchor = (0, 68, 0)
    tree[2][(63, 69, 0)] = "minecraft:grass_block"
    assert wood.gather_charcoal_logs(client, state, 3, client._protected_home_anchor) == 0
    assert not digs and not trips
