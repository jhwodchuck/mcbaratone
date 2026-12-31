"""Spent tools and retired armour are banked by wear, never by id, and never the last of a kind."""

from types import SimpleNamespace

import pytest

from baritone_client.automator import spent_gear as sg


def tool(slot, name, damage, maximum, count=1):
    return {"slot": slot, "id": f"minecraft:{name}", "count": count, "damage": damage, "max_damage": maximum}


def a1_pack():
    """The live A1 pack on 2026-12-07 (tools, plus one plain stack)."""
    return [
        tool(0, "stone_pickaxe", 112, 131),  # 19 uses: under the return reserve
        tool(1, "iron_sword", 86, 250),
        tool(3, "bow", 381, 384),
        tool(4, "bow", 381, 384),
        tool(5, "bow", 368, 384),
        tool(8, "cobblestone", 0, 0, count=64),
        tool(14, "stone_sword", 115, 131),  # 16 uses: worn out
        tool(21, "wooden_hoe", 38, 59),
        tool(29, "iron_shovel", 50, 250),
        tool(32, "stone_sword", 53, 131),
        tool(35, "stone_pickaxe", 0, 131),
    ]


def test_the_a1_pack_has_five_spent_stacks_and_keeps_every_working_tool():
    assert sg.spent_gear(a1_pack()) == {
        ("minecraft:stone_pickaxe", 112), ("minecraft:stone_sword", 115),
        ("minecraft:bow", 381), ("minecraft:bow", 368),
    }


@pytest.mark.parametrize("pack, spent", [
    # The last pickaxe stays, however worn: stone gathering still uses it.
    ([tool(0, "stone_pickaxe", 112, 131)], set()),
    # A worn wooden pickaxe goes beside a durable stone one.
    ([tool(0, "wooden_pickaxe", 50, 59), tool(1, "stone_pickaxe", 0, 131)], {("minecraft:wooden_pickaxe", 50)}),
    # A durable wooden pickaxe is not a mining replacement for a worn stone one.
    ([tool(0, "stone_pickaxe", 112, 131), tool(1, "wooden_pickaxe", 0, 59)], set()),
    # A lone worn sword stays; an axe above the floor replaces it.
    ([tool(0, "stone_sword", 120, 131)], set()),
    ([tool(0, "stone_sword", 120, 131), tool(1, "iron_axe", 0, 250)], {("minecraft:stone_sword", 120)}),
    # With arrows a worn bow still shoots, unless a better bow is carried.
    ([tool(0, "bow", 381, 384), tool(1, "arrow", 0, 0, count=5)], set()),
    ([tool(0, "bow", 381, 384), tool(1, "bow", 0, 384), tool(2, "arrow", 0, 0, count=5)], {("minecraft:bow", 381)}),
    # A durable bow waits for arrows.
    ([tool(0, "bow", 10, 384)], set()),
    # Unknown wear never counts.
    ([{"slot": 0, "id": "minecraft:bow", "count": 1, "damage": 381}], set()),
    ([dict(tool(0, "stone_pickaxe", 112, 131), damage="112"), tool(1, "stone_pickaxe", 0, 131)], set()),
])
def test_only_replaced_or_useless_tools_are_spent(pack, spent):
    assert sg.spent_gear(pack) == spent


class ChestWorld:
    """One open 27-slot chest; QUICK_MOVE fills its first empty slot."""

    def __init__(self, pack, free_chest_slots, worn=None):
        self.pack = {item["slot"]: dict(item) for item in pack}
        self.worn = worn
        self.chest = {n: {"id": "minecraft:dirt", "count": 64} for n in range(27 - free_chest_slots)}
        self.clicks = []
        self.transport = SimpleNamespace(dispatch=self.dispatch)

    @staticmethod
    def screen_slot(slot):
        return 27 + (slot - 9 if slot >= 9 else 27 + slot)

    def dispatch(self, route, payload=None):
        if route == "get_block":
            return {"id": "minecraft:chest", "state": {"type": "single"}}
        if route == "get_inventory":
            data = {"inventory": list(self.pack.values()), "snapshot_valid": True}
            if self.worn is not None:
                data["armor"] = [dict(item) for item in self.worn]
            return data
        if route == "get_screen":
            slots = [dict(self.chest.get(n, {"id": "minecraft:air", "count": 0}), slot=n) for n in range(27)]
            for n in range(36):
                item = self.pack.get(n, {"id": "minecraft:air", "count": 0})
                slots.append(dict(item, slot=self.screen_slot(n), max_count=1 if item.get("max_damage") else 64))
            return {"slots": sorted(slots, key=lambda s: s["slot"]), "total_slots": 63, "sync_id": 7}
        if route == "inventory_click":
            assert payload["type"] == "QUICK_MOVE"
            self.clicks.append(payload["slot"])
            source = next(n for n in range(36) if self.screen_slot(n) == payload["slot"])
            empty = next((n for n in range(27) if n not in self.chest), None)
            if empty is not None:
                self.chest[empty] = self.pack.pop(source)
            return {}
        return {}


@pytest.fixture
def opened(monkeypatch):
    calls = SimpleNamespace(opened=[], closed=0, observed=[])
    monkeypatch.setattr("baritone_client.common.container_reads.approach_container", lambda *_a, **_k: True)
    monkeypatch.setattr("baritone_client.common.harness_ops.available", lambda: True)
    monkeypatch.setattr("baritone_client.common.storage_catalog.catalog_for", lambda *_: Catalog([]))
    monkeypatch.setattr("baritone_client.common.harness_ops.open_container",
                        lambda _c, position, **_k: calls.opened.append(position) or True)
    monkeypatch.setattr("baritone_client.common.harness_ops.close_container",
                        lambda _c: setattr(calls, "closed", calls.closed + 1))
    monkeypatch.setattr("baritone_client.common.storage_catalog.observe_open_container",
                        lambda _c, position, _screen, **_k: calls.observed.append(position))
    monkeypatch.setattr("baritone_client.common.container_transfer.time.sleep", lambda _s: None)
    return calls


@pytest.mark.parametrize("failure", ["refused", "incomplete", "sync", "wear", "replaced"])
def test_verified_open_and_unchanged_wear_are_required(opened, monkeypatch, failure):
    world = ChestWorld([tool(0, "bow", 381, 384)], free_chest_slots=27)
    reads = []
    def dispatch(route, payload):
        data = world.dispatch(route, payload)
        if route == "get_screen":
            reads.append(1)
            if failure == "incomplete":
                data["slots"].pop()
            if failure == "sync":
                data["sync_id"] = None
            if failure == "wear" and len(reads) > 1:
                data["slots"][world.screen_slot(0)]["damage"] = 0
            if failure == "replaced" and len(reads) > 1:
                data["sync_id"] += 1
        return data
    world.transport.dispatch = dispatch
    if failure == "refused":
        monkeypatch.setattr("baritone_client.common.container_reads.approach_container", lambda *_a, **_k: False)
    assert sg.bank_spent_gear(world, (2, 70, 3)) == 0
    assert not world.clicks and len(opened.opened) <= 1
    if failure != "wear":
        assert not opened.observed


def test_spent_gear_reports_one_verified_transfer(opened, monkeypatch):
    world = ChestWorld([tool(0, "bow", 381, 384)], free_chest_slots=27)
    events = []
    monkeypatch.setattr("baritone_client.common.storage_diagnostics.emit_diagnostic",
                        lambda event, **data: events.append((event, data)))
    assert sg.bank_spent_gear(world, (2, 70, 3)) == 1
    (name, data), = events
    assert name == "storage_transfer" and data["outcome"] == "confirmed"
    assert data["items"] == {"minecraft:bow": 1} and data["reported_stacks"] == 1


def test_missing_deposit_postcondition_cannot_credit_spent_gear(opened):
    world = ChestWorld([tool(0, "bow", 381, 384)], free_chest_slots=27)

    def dispatch(route, payload):
        data = world.dispatch(route, payload)
        if route == "inventory_click":
            world.chest.clear()
        return data

    world.transport.dispatch = dispatch
    assert sg.bank_spent_gear(world, (2, 70, 3)) == 0
    assert len(world.clicks) == 1 and not opened.observed and opened.closed == 1


@pytest.mark.parametrize("guard", [{"metadata_json": {"player_owned": True}}, {"purpose": "quartermaster:food"}])
def test_direct_gear_access_preserves_reserved_chests(home, guard):
    world = ChestWorld([tool(0, "bow", 381, 384)], free_chest_slots=27)
    home.catalog = Catalog([dict(row(2, 70, 3, 27, 5), **guard)])
    assert sg.bank_spent_gear(world, (2, 70, 3)) == 0
    assert not world.clicks and not home.calls.opened


def test_the_a1_spent_stacks_go_into_home_chests_and_working_tools_stay(opened):
    world = ChestWorld(a1_pack(), free_chest_slots=3)

    assert sg.bank_spent_gear(world, (-408, 79, -14)) == 3
    world.chest = {}  # the next home chest is empty
    assert sg.bank_spent_gear(world, (-408, 79, -13)) == 2

    left = {(item["id"], item["damage"]) for item in world.pack.values()}
    assert left == {
        ("minecraft:iron_sword", 86), ("minecraft:cobblestone", 0), ("minecraft:wooden_hoe", 38),
        ("minecraft:iron_shovel", 50), ("minecraft:stone_sword", 53), ("minecraft:stone_pickaxe", 0),
    }
    assert opened.opened == [(-408, 79, -14), (-408, 79, -13)] and opened.closed == 2
    assert opened.observed == [(-408, 79, -14), (-408, 79, -13)]


def test_a_full_chest_takes_nothing_and_is_never_clicked(opened, monkeypatch):
    labels = []
    monkeypatch.setattr("baritone_client.common.storage_catalog.observe_open_container",
                        lambda _c, position, _screen, **k: opened.observed.append(position) or labels.append(k))
    world = ChestWorld(a1_pack(), free_chest_slots=0)
    assert sg.bank_spent_gear(world, (1, 2, 3)) == 0
    assert world.clicks == [] and opened.closed == 1
    # The catalog learns the chest is full, so it stops looking roomy; its
    # label is left alone.
    assert opened.observed == [(1, 2, 3)] and labels == [{"state": None}]


@pytest.mark.parametrize("response", ["nothing_spent", "stale", "error", "mapping"])
def test_no_chest_is_opened_without_spent_evidence(opened, response):
    world = ChestWorld(a1_pack() if response != "nothing_spent" else a1_pack()[1:2], free_chest_slots=27)
    original = world.dispatch

    def dispatch(route, payload=None):
        result = original(route, payload)
        if route == "get_inventory":
            if response == "stale":
                result["snapshot_valid"] = False
            elif response == "error":
                result = {"error": "bridge busy"}
            elif response == "mapping":
                result["inventory"] = {"minecraft:bow": 3}
        return result

    world.transport.dispatch = dispatch
    assert sg.bank_spent_gear(world, (1, 2, 3)) == 0
    assert opened.opened == [] and world.clicks == []


def test_wear_is_judged_from_the_open_screen(opened):
    world = ChestWorld(a1_pack(), free_chest_slots=27)
    original = world.dispatch

    def dispatch(route, payload=None):
        result = original(route, payload)
        if route == "get_screen":
            for stack in result["slots"]:
                if stack.get("id") == "minecraft:bow":
                    stack["damage"] = 0  # repaired since the inventory read
        return result

    world.transport.dispatch = dispatch
    assert sg.bank_spent_gear(world, (1, 2, 3)) == 2
    assert sum(item["id"] == "minecraft:bow" for item in world.pack.values()) == 3


def a1_armour_pack():
    """The live A1 pack on 2026-12-09: 29 used slots, 10 of them retired armour."""
    return [
        tool(0, "wheat_seeds", 0, 0, count=49), tool(1, "iron_sword", 10, 250),
        tool(2, "iron_chestplate", 190, 240), tool(3, "iron_boots", 133, 195),
        tool(4, "torch", 0, 0, count=4), tool(5, "stone_sword", 88, 131),
        tool(6, "water_bucket", 0, 0), tool(7, "carrot", 0, 0, count=5),
        tool(8, "cobblestone", 0, 0, count=64), tool(9, "oak_log", 0, 0, count=2),
        tool(10, "wheat", 0, 0, count=6), tool(11, "stone_pickaxe", 61, 131),
        tool(13, "bread", 0, 0, count=25), tool(15, "wheat_seeds", 0, 0, count=64),
        tool(17, "nether_brick_fence", 0, 0), tool(18, "nether_bricks", 0, 0, count=2),
        tool(19, "flint_and_steel", 0, 64), tool(20, "soul_soil", 0, 0, count=2),
        tool(23, "iron_boots", 136, 195), tool(25, "iron_chestplate", 201, 240),
        tool(26, "iron_helmet", 113, 165), tool(28, "stick", 0, 0),
        tool(29, "iron_shovel", 50, 250), tool(30, "iron_helmet", 124, 165),
        tool(31, "iron_boots", 150, 195), tool(32, "iron_leggings", 179, 225),
        tool(33, "iron_chestplate", 193, 240), tool(34, "iron_helmet", 108, 165),
        tool(35, "arrow", 0, 0, count=10),
    ]


def a1_worn():
    """What A1 wore at the same moment: 129, 163, 191 and 103 uses left."""
    return [
        tool(36, "iron_boots", 66, 195), tool(37, "iron_leggings", 62, 225),
        tool(38, "iron_chestplate", 49, 240), tool(39, "iron_helmet", 62, 165),
    ]


RETIRED = {
    ("minecraft:iron_chestplate", 190), ("minecraft:iron_boots", 133),
    ("minecraft:iron_boots", 136), ("minecraft:iron_chestplate", 201),
    ("minecraft:iron_helmet", 113), ("minecraft:iron_helmet", 124),
    ("minecraft:iron_boots", 150), ("minecraft:iron_leggings", 179),
    ("minecraft:iron_chestplate", 193), ("minecraft:iron_helmet", 108),
}


def test_the_a1_pack_retires_ten_armour_pieces_beside_a_durable_worn_set():
    assert sg.spent_gear(a1_armour_pack(), a1_worn()) == RETIRED
    # Without the worn set as evidence nothing is retired, and the old
    # one-argument call is unchanged.
    assert sg.spent_gear(a1_armour_pack()) == set()


def piece(name, damage, maximum):
    return tool(0, name, damage, maximum)


@pytest.mark.parametrize("carried, worn, spent", [
    # At or under the floor beside a durable worn piece: retired.
    (piece("iron_helmet", 101, 165), [piece("iron_helmet", 0, 165)], {("minecraft:iron_helmet", 101)}),
    # One use above the floor still protects; it stays.
    (piece("iron_helmet", 100, 165), [piece("iron_helmet", 0, 165)], set()),
    # The worn piece is itself at the floor: the spare is the next one up.
    (piece("iron_helmet", 120, 165), [piece("iron_helmet", 101, 165)], set()),
    # Nothing worn in that slot: the spare is the only helmet.
    (piece("iron_helmet", 120, 165), [piece("iron_boots", 0, 195)], set()),
    (piece("iron_helmet", 120, 165), [], set()),
    # Unknown wear never counts, on either side.
    (piece("iron_helmet", 120, 165), [{"id": "minecraft:iron_helmet", "count": 1}], set()),
    ({"slot": 0, "id": "minecraft:iron_helmet", "count": 1, "max_damage": 165}, [piece("iron_helmet", 0, 165)], set()),
    # A worse worn tier does not retire a better spare.
    (piece("diamond_helmet", 330, 363), [piece("iron_helmet", 0, 165)], set()),
    (piece("iron_helmet", 120, 165), [piece("golden_helmet", 0, 77)], set()),
    (piece("iron_helmet", 120, 165), [piece("diamond_helmet", 0, 363)], {("minecraft:iron_helmet", 120)}),
    # The piglin ward and freeze boots are kept by design, however worn.
    (piece("golden_helmet", 40, 77), [piece("iron_helmet", 0, 165)], set()),
    (piece("leather_boots", 30, 65), [piece("iron_boots", 0, 195)], set()),
    # A worn piece with no count, or an unreadable one, is not worn.
    (piece("iron_helmet", 120, 165), [dict(piece("iron_helmet", 0, 165), count=0)], set()),
    (piece("iron_helmet", 120, 165), [dict(piece("iron_helmet", 0, 165), count="1")], set()),
])
def test_only_armour_a_durable_worn_piece_replaced_is_retired(carried, worn, spent):
    assert sg.spent_gear([carried], worn) == spent


def test_the_a1_retired_armour_goes_into_home_chests_and_the_kit_stays(opened):
    world = ChestWorld(a1_armour_pack(), free_chest_slots=2, worn=a1_worn())

    assert sg.bank_spent_gear(world, (1, 64, 1)) == 2
    world.chest = {n: {"id": "minecraft:dirt", "count": 64} for n in range(17)}  # 10 free
    assert sg.bank_spent_gear(world, (2, 64, 1)) == 8

    assert 36 - len(world.pack) == 17  # from 7 free slots; iron trips want 10
    left = {(item["id"], item["damage"]) for item in world.pack.values()}
    assert not left & RETIRED
    assert {("minecraft:iron_sword", 10), ("minecraft:stone_pickaxe", 61),
            ("minecraft:iron_shovel", 50), ("minecraft:flint_and_steel", 0)} <= left
    assert opened.observed == [(1, 64, 1), (2, 64, 1)]


def test_a_malformed_worn_list_retires_no_armour(opened):
    world = ChestWorld(a1_armour_pack(), free_chest_slots=27, worn=None)
    original = world.dispatch
    world.transport.dispatch = lambda route, payload=None: (
        dict(original(route, payload), armor={"helmet": "minecraft:iron_helmet"})
        if route == "get_inventory" else original(route, payload))
    assert sg.bank_spent_gear(world, (1, 2, 3)) == 0
    assert opened.opened == [] and world.clicks == []


def test_nether_spoil_is_banked_before_iron_trips():
    from baritone_client.automator.iron_stockpile import CLUTTER

    assert {"minecraft:nether_bricks", "minecraft:nether_brick_fence", "minecraft:soul_soil"} <= CLUTTER
    assert not {"minecraft:blackstone", "minecraft:obsidian", "minecraft:gold_ingot"} & CLUTTER


def row(x, y, z, capacity, occupied, container="minecraft:chest", dimension="minecraft:overworld"):
    return {"x": x, "y": y, "z": z, "container_type": container, "dimension": dimension,
            "capacity_slots": capacity, "occupied_slots": occupied}


class Catalog:
    def __init__(self, rows):
        self.rows = rows

    def list_containers(self):
        return [dict(r) for r in self.rows]


HOME = (0, 64, 0)


def test_home_chests_with_room_come_roomiest_first_and_stay_at_home():
    catalog = Catalog([
        row(2, 64, -3, 27, 27),  # a full house-wall chest
        row(-2, 64, -2, 27, 25),
        row(1, 64, -2, 27, 17),
        row(0, 68, -4, 27, 5),  # upstairs, 22 free
        row(3, 64, 3, 27, 22, container="minecraft:barrel"),
        row(40, 64, 0, 27, 0),  # beyond the home radius
        row(0, 50, 0, 27, 0),  # too far below
        row(0, 64, 1, 27, 0, dimension="minecraft:the_nether"),
        row(1, 64, 1, 3, 0, container="minecraft:furnace"),
        row(-1, 64, -1, 27, 0, container="minecraft:ender_chest"),
        row(-1, 64, 1, None, 0),  # never scanned
        dict(row(1, 64, 2, 27, 0), x="?"),
    ])
    assert sg.home_chests_with_room(catalog, HOME) == [(0, 68, -4), (1, 64, -2), (3, 64, 3), (-2, 64, -2)]


def test_equal_room_goes_to_the_nearer_chest():
    catalog = Catalog([row(20, 64, 0, 27, 17), row(2, 64, 0, 27, 17)])
    assert sg.home_chests_with_room(catalog, HOME) == [(2, 64, 0), (20, 64, 0)]


class HomeWorld(ChestWorld):
    """Several chests; the fixture switches the open one."""

    def __init__(self, pack, chests, worn=None):
        super().__init__(pack, 0, worn=worn)
        self.chests = {pos: {n: {"id": "minecraft:dirt", "count": 64} for n in range(27 - free)}
                       for pos, free in chests.items()}


@pytest.fixture
def home(monkeypatch, opened):
    def open_container(world, position, **_k):
        opened.opened.append(position)
        world.chest = world.chests[position]
        return True

    monkeypatch.setattr("baritone_client.common.harness_ops.open_container", open_container)
    state = SimpleNamespace(catalog=Catalog([]), lookups=0)

    def catalog_for(_client, _state=None):
        state.lookups += 1
        return state.catalog

    monkeypatch.setattr("baritone_client.common.storage_catalog.catalog_for", catalog_for)
    state.calls = opened
    return state


def test_the_a1_retired_armour_goes_to_the_roomy_home_chest_not_the_full_wall(home):
    """Live A1 2026-12-09: the wall chests were full while an upstairs chest
    had 22 free slots and another had 10."""
    chests = {(2, 64, -3): 0, (0, 68, -4): 22, (1, 64, -2): 10}
    world = HomeWorld(a1_armour_pack(), chests, worn=a1_worn())
    home.catalog = Catalog([row(2, 64, -3, 27, 27), row(0, 68, -4, 27, 5), row(1, 64, -2, 27, 17)])

    assert sg.bank_spent_gear_at_home(world, None, HOME) == 10
    assert home.calls.opened == [(0, 68, -4)], "one roomy chest takes all ten"
    assert 36 - len(world.pack) == 17  # from 7 free slots; iron trips want 10
    assert not {(item["id"], item["damage"]) for item in world.pack.values()} & RETIRED


def test_a_stale_row_costs_one_visit_and_the_next_chest_takes_the_gear(home):
    chests = {(0, 68, -4): 0, (1, 64, -2): 2, (-2, 64, -2): 10}
    world = HomeWorld(a1_armour_pack(), chests, worn=a1_worn())
    home.catalog = Catalog([row(0, 68, -4, 27, 5), row(1, 64, -2, 27, 25), row(-2, 64, -2, 27, 17)])

    assert sg.bank_spent_gear_at_home(world, None, HOME) == 10
    assert home.calls.opened == [(0, 68, -4), (-2, 64, -2)]
    assert (0, 68, -4) in home.calls.observed, "the full chest is recorded as full"


def test_gear_splits_across_chests_and_visits_stop_once_none_is_left(home):
    chests = {(1, 64, -2): 3, (-2, 64, -2): 2, (3, 64, 3): 9, (0, 68, -4): 20}
    world = HomeWorld(a1_armour_pack(), chests, worn=a1_worn())
    # Stale counts: the catalog thinks every chest is roomier than it is.
    home.catalog = Catalog([row(1, 64, -2, 27, 0), row(-2, 64, -2, 27, 1),
                            row(3, 64, 3, 27, 2), row(0, 68, -4, 27, 3)])

    assert sg.bank_spent_gear_at_home(world, None, HOME) == 3 + 2 + 5
    assert home.calls.opened == [(1, 64, -2), (-2, 64, -2), (3, 64, 3)]


def test_at_most_three_chests_are_visited(home):
    chests = {(n, 64, 0): 0 for n in range(1, 6)}
    world = HomeWorld(a1_armour_pack(), chests, worn=a1_worn())
    home.catalog = Catalog([row(n, 64, 0, 27, 0) for n in range(1, 6)])

    assert sg.bank_spent_gear_at_home(world, None, HOME) == 0
    assert len(home.calls.opened) == sg.MAX_HOME_CHESTS == 3


def test_nothing_spent_reads_no_catalog_and_opens_no_chest(home):
    world = HomeWorld(a1_armour_pack(), {(0, 68, -4): 22}, worn=None)
    home.catalog = Catalog([row(0, 68, -4, 27, 5)])
    assert sg.bank_spent_gear_at_home(world, None, HOME) == 0
    assert sg.bank_spent_gear_at_home(world, None, None) == 0
    assert home.lookups == 0 and home.calls.opened == []


def test_a_catalog_failure_defers_without_stopping_prep(home, monkeypatch):
    def broken(_client, _state=None):
        raise OSError("catalog locked")

    monkeypatch.setattr("baritone_client.common.storage_catalog.catalog_for", broken)
    world = HomeWorld(a1_armour_pack(), {(0, 68, -4): 22}, worn=a1_worn())
    assert sg.bank_spent_gear_at_home(world, None, HOME) == 0
    assert home.calls.opened == []


def test_a_rejected_chest_interaction_moves_on_to_the_next(home, monkeypatch):
    from baritone_client.core.exceptions import CommandError

    world = HomeWorld(a1_armour_pack(), {(0, 68, -4): 22, (1, 64, -2): 10}, worn=a1_worn())
    home.catalog = Catalog([row(0, 68, -4, 27, 5), row(1, 64, -2, 27, 17)])

    def open_container(target, position, **_k):
        home.calls.opened.append(position)
        if position == (0, 68, -4):
            raise CommandError("Target is not visible on a real block ray")
        target.chest = target.chests[position]
        return True

    monkeypatch.setattr("baritone_client.common.harness_ops.open_container", open_container)
    assert sg.bank_spent_gear_at_home(world, None, HOME) == 10
    assert home.calls.opened == [(0, 68, -4), (1, 64, -2)]


@pytest.mark.parametrize("still_single", [True, False, None])
def test_overflow_rechecked_on_open_screen(home, monkeypatch, still_single):
    pos = (1, 64, 0)
    world = HomeWorld(a1_armour_pack(), {pos: 27}, worn=a1_worn())
    home.catalog = Catalog([dict(row(2, 64, 0, 27, 0), purpose="quartermaster:food")])
    checks = iter([True] if still_single is None else [True, still_single])
    monkeypatch.setattr("baritone_client.common.warehouse_recovery.separate_overflow",
                        lambda *_: next(checks))
    assert sg.bank_spent_gear(world, pos) == (10 if still_single else 0)
    assert home.calls.opened == [pos]
    assert len(world.chests[pos]) == (10 if still_single else 0)


@pytest.mark.parametrize("case", ["crowded", "one_needed", "room", "special", "tie", "worn", "changed", "unknown"])
def test_spare_storage_keeps_best_without_recycling(opened, case):
    pack = [dict(tool(n, "iron_helmet", damage, 165), plain_for_repair=True)
            for n, damage in enumerate([34, 86, 105])]
    pack.extend(tool(n, "dirt", 0, 0) for n in range(3, {"room": 26, "one_needed": 27}.get(case, 30)))
    if case == "special":
        pack[1]["plain_for_repair"] = False
    if case == "unknown":
        del pack[1]["plain_for_repair"]
    if case == "tie":
        pack[1]["damage"] = 34
    if case == "worn":
        for stack in pack[:3]:
            stack["damage"] += 59
        pack[0]["damage"] = 150
    assert not sg.spent_gear(pack)
    world = ChestWorld(pack, free_chest_slots=27)
    reads = []

    def dispatch(route, payload):
        data = world.dispatch(route, payload)
        if route == "get_screen":
            reads.append(1)
            if case == "changed" and len(reads) > 1:
                data["slots"][world.screen_slot(0)]["plain_for_repair"] = False
        return data

    world.transport.dispatch = dispatch
    expected = {"crowded": 2, "tie": 1, "one_needed": 1}.get(case, 0)
    assert sg.bank_spent_gear(world, (2, 70, 3)) == expected
    assert len(world.clicks) == expected
    assert 0 in world.pack


def test_third_plain_stone_pick_is_banked_only_under_pressure(opened):
    picks = [dict(tool(n, "stone_pickaxe", damage, 131), plain_for_repair=True)
             for n, damage in enumerate((64, 0, 61))]
    pack = picks + [tool(n, "dirt", 0, 0) for n in range(3, 27)]
    state = SimpleNamespace(custom_data={"pearl_gear_resupply": True})
    assert not sg._spare_picks(pack)
    assert not sg._spare_picks(pack[:-1], state)
    assert not sg._spare_picks([dict(picks[0], plain_for_repair=False), *pack[1:]], state)
    world = ChestWorld(pack, 1)
    assert sg.bank_spent_gear(world, (0, 64, 0), state=state) == 1
    assert world.chest[26]["damage"] == 64
    assert set(world.pack) == set(range(1, 27))
