"""One carry limit per item, enforced at home; the crop job stops at the limit."""

from types import SimpleNamespace

import pytest

from baritone_client.automator import adaptive_scheduler as adaptive
from baritone_client.automator import pack_upkeep
from baritone_client.automator.adaptive_scheduler import (
    AdaptiveScheduler, GameSignals, LocalOpportunity, OpportunityKind,
)
from baritone_client.automator.state_manager import Phase
from baritone_client.common import home_respawn, inventory, storage_catalog
from baritone_client.automator import spent_gear
from baritone_client.core.exceptions import CommandError

CARROT, WHEAT, COBBLE = "minecraft:carrot", "minecraft:wheat", "minecraft:cobblestone"
CROPS = ("minecraft:wheat", "minecraft:carrot", "minecraft:potato", "minecraft:beetroot")
HOME = (100, 64, 100)  # placeholder home anchor
#: The live A1 pack of 2026-12-10, trimmed to what the limits judge.
A1_PACK = {CARROT: 162, COBBLE: 145, "minecraft:bread": 28, WHEAT: 1,
           "minecraft:wheat_seeds": 128, "minecraft:raw_iron": 33}


def _state(**custom):
    return SimpleNamespace(custom_data={"base_location": list(HOME), **custom})


def _signals(position=HOME, **overrides):
    values = dict(observed=True, entities_observed=True, dimension="minecraft:overworld",
                  health=20.0, food=20, world_time=1000, position=position,
                  inventory=dict(A1_PACK), adult_animals={})
    values.update(overrides)
    return GameSignals(**values)


# --- the table ---------------------------------------------------------------

def test_a1_pack_is_over_on_carrots_and_cobblestone_only():
    assert pack_upkeep.over_limit(A1_PACK) == {CARROT: 98, COBBLE: 81}


def test_less_than_a_stack_over_is_left_alone():
    # A top-up shift-clicks whole stacks; one stack over must not bounce back.
    assert pack_upkeep.over_limit({CARROT: 127, COBBLE: 64}) == {}


@pytest.mark.parametrize("counts,expected", [
    ({CARROT: 64}, True), ({CARROT: 63}, False), ({WHEAT: 70}, True),
    ({CARROT: True}, False), ({CARROT: "200"}, False), ({}, False),
])
def test_at_limit_reads_only_trustworthy_counts(counts, expected):
    assert pack_upkeep.at_limit(counts, CROPS) is expected


def test_carrots_below_the_minimum_are_topped_up_to_the_limit():
    assert pack_upkeep.under_minimum({CARROT: 31}) == {CARROT: 33}
    assert pack_upkeep.under_minimum({CARROT: 32}) == {}


# --- the crop job --------------------------------------------------------------

def _crop_offer(monkeypatch, crop_block, counts):
    monkeypatch.setattr(adaptive.armor_upkeep, "select_armor_opportunity", lambda *_a, **_k: None)
    scheduler = AdaptiveScheduler(SimpleNamespace(), SimpleNamespace(),
                                  SimpleNamespace(custom_data={}))
    opportunity = scheduler.select_local_opportunity(
        _signals(crop_location=(5, 64, 5), crop_block=crop_block, inventory=counts),
        [Phase.SPAWN_BOOTSTRAP], now=1000.0,
    )
    return None if opportunity is None else opportunity.kind


@pytest.mark.parametrize("crop_block", ["minecraft:carrots", "minecraft:wheat"])
def test_a1_replay_a_full_carrot_pack_never_farms_again(monkeypatch, crop_block):
    """Fewer than 18 wheat used to send the crop job to the carrot patch."""
    assert _crop_offer(monkeypatch, crop_block, dict(A1_PACK)) is None


def test_low_wheat_still_farms_a_wheat_patch(monkeypatch):
    counts = {CARROT: 40, WHEAT: 2}
    assert _crop_offer(monkeypatch, "minecraft:wheat", counts) is OpportunityKind.CROP_FARM


def test_low_wheat_no_longer_farms_a_carrot_patch(monkeypatch):
    counts = {CARROT: 40, WHEAT: 2}
    assert _crop_offer(monkeypatch, "minecraft:carrots", counts) is None


def test_a_short_crop_reserve_still_farms_any_patch(monkeypatch):
    counts = {CARROT: 20, WHEAT: 2}
    assert _crop_offer(monkeypatch, "minecraft:carrots", counts) is OpportunityKind.CROP_FARM


# --- choosing the tidy -------------------------------------------------------------

def test_a1_replay_at_home_offers_one_tidy():
    found = pack_upkeep.select_pack_opportunity(None, _state(), _signals(), True, now=1000.0)
    assert found.kind is OpportunityKind.PACK_UPKEEP
    assert found.score == pack_upkeep.SCORE
    assert "98 carrot" in found.reason and "81 cobblestone" in found.reason
    assert found.location == HOME


@pytest.mark.parametrize("change", [
    {"position": (200, 64, 100)},  # away from home: the tidy never walks home
    {"dimension": "minecraft:the_nether"},
    {"nearby_hostiles": 1},
    {"health": 8.0},
    {"inventory": {CARROT: 100, COBBLE: 64}},  # within the limits
])
def test_no_tidy_away_from_home_unsafe_or_within_the_limits(change):
    found = pack_upkeep.select_pack_opportunity(None, _state(), _signals(**change), True, now=1000.0)
    assert found is None


def test_no_tidy_while_cooling_down_or_without_a_home():
    assert pack_upkeep.select_pack_opportunity(None, _state(), _signals(), False, now=1000.0) is None
    state = SimpleNamespace(custom_data={})
    assert pack_upkeep.select_pack_opportunity(None, state, _signals(), True, now=1000.0) is None
    backed_off = _state(pack_upkeep={"next_attempt": 2000.0})
    assert pack_upkeep.select_pack_opportunity(None, backed_off, _signals(), True, now=1000.0) is None


def test_a_top_up_is_offered_only_when_home_storage_has_carrots(monkeypatch):
    low = _signals(inventory={CARROT: 10})
    assert pack_upkeep.select_pack_opportunity(None, _state(), low, True, now=1000.0) is None
    monkeypatch.setattr(pack_upkeep, "home_stock", lambda *_a: 1792)
    found = pack_upkeep.select_pack_opportunity(None, _state(), low, True, now=1000.0)
    assert found.kind is OpportunityKind.PACK_UPKEEP and "carrot below 32" in found.reason


def test_home_stock_counts_only_home_containers(monkeypatch, tmp_path):
    rows = [{"dimension": "minecraft:overworld", "x": 102, "y": 64, "z": 98, "count": 900},
            {"dimension": "minecraft:overworld", "x": 400, "y": 64, "z": 100, "count": 64},
            {"dimension": "minecraft:the_nether", "x": 100, "y": 64, "z": 100, "count": 64}]
    monkeypatch.setattr(storage_catalog, "catalog_for",
                        lambda *_a: SimpleNamespace(find_item=lambda _item: rows))
    state = SimpleNamespace(custom_data={}, checkpoint_dir=str(tmp_path))
    assert pack_upkeep.home_stock(None, state, HOME, CARROT) == 900
    assert pack_upkeep.home_stock(None, SimpleNamespace(custom_data={}), HOME, CARROT) == 0


def test_the_scheduler_offers_the_tidy_in_a_balanced_role(monkeypatch):
    monkeypatch.setattr(adaptive.armor_upkeep, "select_armor_opportunity", lambda *_a, **_k: None)
    monkeypatch.setattr(adaptive.house_upkeep, "select_house_upkeep_opportunity", lambda *_a: None)
    scheduler = AdaptiveScheduler(SimpleNamespace(), SimpleNamespace(), _state())
    found = scheduler.select_local_opportunity(
        _signals(crop_location=(105, 64, 105), crop_block="minecraft:carrots"),
        [Phase.SPAWN_BOOTSTRAP], now=1000.0,
    )
    assert found.kind is OpportunityKind.PACK_UPKEEP


def test_the_scheduler_dispatches_the_tidy(monkeypatch):
    monkeypatch.setattr(pack_upkeep, "run_pack_upkeep",
                        lambda _client, _state: (True, "banked", 179, 0))
    scheduler = AdaptiveScheduler(SimpleNamespace(), SimpleNamespace(), _state())
    opportunity = LocalOpportunity(OpportunityKind.PACK_UPKEEP, 115, "test", location=HOME)
    result = scheduler.run_local_opportunity(opportunity)
    assert (result.success, result.before, result.after) == (True, 179, 0)


# --- running the tidy ---------------------------------------------------------------

@pytest.fixture
def home(monkeypatch):
    """A pack, two home chests and the storage helpers, all offline."""
    world = SimpleNamespace(pack=dict(A1_PACK), room={(101, 64, 99): 10, (99, 64, 101): 10},
                            deposits=[], withdrawals=[], reject=set())

    def deposit(_client, chest, deposit_items, retain_counts, state):
        world.deposits.append((chest, set(deposit_items), dict(retain_counts)))
        if chest in world.reject:
            raise CommandError("interaction rejected")
        moved = 0
        for item in deposit_items:
            surplus = world.pack.get(item, 0) - retain_counts.get(item, 0)
            while surplus > 0 and world.room[chest] > 0:
                step = min(64, surplus)
                world.pack[item] -= step
                surplus -= step
                world.room[chest] -= 1
                moved += 1
        return moved

    def withdraw(_client, _state, item, wanted, **_kwargs):
        world.withdrawals.append((item, wanted))
        world.pack[item] = world.pack.get(item, 0) + 64

    monkeypatch.setattr(inventory, "get_inventory", lambda _client: dict(world.pack))
    monkeypatch.setattr(inventory, "deposit_excess_to_chest", deposit)
    world.rows = [dict(x=x, y=y, z=z, dimension="minecraft:overworld", container_type="minecraft:chest",
                       capacity_slots=27, occupied_slots=27-free)
                  for (x, y, z), free in world.room.items()]
    world.catalog = SimpleNamespace(list_containers=lambda: world.rows)
    monkeypatch.setattr(storage_catalog, "catalog_for", lambda *_a: world.catalog)
    monkeypatch.setattr(home_respawn, "withdraw_from_home_containers", withdraw)
    return world


def test_a1_replay_banks_the_surplus_down_to_the_limits(home):
    state = _state()
    success, detail, before, after = pack_upkeep.run_pack_upkeep(None, state, now=1000.0)
    assert (success, before, after) == (True, 179, 0)
    assert home.pack[CARROT] == 64 and home.pack[COBBLE] == 64
    assert home.pack["minecraft:bread"] == 28 and home.pack["minecraft:wheat_seeds"] == 128
    chest, items, retains = home.deposits[0]
    assert items == {CARROT, COBBLE} and retains[CARROT] == 64
    assert "next_attempt" not in state.custom_data["pack_upkeep"]


def test_a_full_first_chest_moves_on_to_the_next(home):
    home.room[(99, 64, 101)] = 1
    success, *_ = pack_upkeep.run_pack_upkeep(None, _state(), now=1000.0)
    assert success and len(home.deposits) == 2
    assert pack_upkeep.over_limit(home.pack) == {}


def test_a_rejected_chest_moves_on_to_the_next(home):
    home.reject.add((99, 64, 101))
    success, *_ = pack_upkeep.run_pack_upkeep(None, _state(), now=1000.0)
    assert success and [d[0] for d in home.deposits] == [(99, 64, 101), (101, 64, 99)]


def test_no_room_at_home_backs_off_for_an_hour(home):
    home.room = dict.fromkeys(home.room, 0)
    state = _state()
    success, detail, before, after = pack_upkeep.run_pack_upkeep(None, state, now=1000.0)
    assert not success and before == after == 179
    assert "no home chest took the surplus" in detail and "98 carrot" in detail
    assert state.custom_data["pack_upkeep"]["next_attempt"] == 1000.0 + pack_upkeep.FAIL_RETRY_SECONDS
    assert pack_upkeep.select_pack_opportunity(None, state, _signals(), True, now=2000.0) is None


def test_a_low_carrot_pack_is_topped_up_from_home(home):
    home.pack = {CARROT: 10, "minecraft:bread": 28}
    success, _detail, before, after = pack_upkeep.run_pack_upkeep(None, _state(), now=1000.0)
    assert home.withdrawals == [(CARROT, 64)]
    assert success and (before, after) == (54, 0) and home.pack[CARROT] == 74
    assert home.deposits == []  # 74 is within a stack of the limit: no bounce back


def test_no_home_anchor_does_nothing(home):
    success, detail, *_ = pack_upkeep.run_pack_upkeep(None, SimpleNamespace(custom_data={}))
    assert not success and "no home anchor" in detail and home.deposits == []


def test_unscanned_chest_is_tried_ahead_of_many_full_rows(home, tmp_path):
    catalog = home.catalog = storage_catalog.StorageCatalog(tmp_path / "catalog.sqlite", "test")
    dimension = "minecraft:overworld"
    full = [{"slot": i, "count": 64, "id": "minecraft:dirt"} for i in range(27)]
    for x in range(101, 109):
        catalog.observe_inventory((x, 64, 100), full, dimension=dimension, capacity_slots=27)
        home.room[(x, 64, 100)] = 0
    empty = (110, 64, 100)
    catalog.register_container(empty, dimension=dimension, status="known")
    home.room[empty] = 27

    success, _, _, after = pack_upkeep.run_pack_upkeep(None, _state(), now=1000)
    assert success and after == 0
    assert [d[0] for d in home.deposits] == [empty]


def test_stale_full_chests_get_a_bounded_oldest_first_probe(home):
    home.rows = [dict(home.rows[0], x=i, occupied_slots=27, last_inventory_scan=120-i)
                 for i in range(101, 108)]
    home.room = {(i, 64, 99): 0 for i in range(101, 108)}
    assert not pack_upkeep.run_pack_upkeep(None, _state())[0]
    assert [d[0][0] for d in home.deposits] == [107, 106, 105]
    assert len(home.deposits) == spent_gear.MAX_HOME_CHESTS
    home.room[(106, 64, 99)] = 10
    assert pack_upkeep.run_pack_upkeep(None, _state())[0]
    assert not pack_upkeep.over_limit(home.pack)


def test_category_chests_take_only_their_own_surplus(home):
    home.rows[0]["purpose"] = "quartermaster:food"
    home.rows.append(dict(home.rows[0], x=103, metadata_json='{"player_owned": true}'))
    home.rows.append(dict(home.rows[0], x=100, purpose="quartermaster:ores"))
    assert pack_upkeep.run_pack_upkeep(None, _state())[0]
    assert [(p, items) for p, items, _ in home.deposits] == [
        ((101, 64, 99), {CARROT}), ((99, 64, 101), {COBBLE}),
    ]


def test_matching_stock_is_preferred_over_an_unrelated_stack(home):
    home.catalog.find_item = lambda item: [home.rows[0]] if item == CARROT else []
    home.pack = {CARROT: 128}
    assert pack_upkeep.run_pack_upkeep(None, _state())[0]
    assert [d[0] for d in home.deposits] == [(101, 64, 99)]


def test_joined_chest_consumes_one_visit_even_if_both_halves_are_registered(home):
    home.rows = [dict(home.rows[0], x=i) for i in range(101, 104)]
    home.room = {(101, 64, 99): 0, (102, 64, 99): 0, (103, 64, 99): 10}

    def dispatch(route, payload):
        assert route == "get_block"
        side = {101: "left", 102: "right"}.get(payload["x"], "single")
        return {"id": "minecraft:chest", "state": {"facing": "north", "type": side}}

    client = SimpleNamespace(transport=SimpleNamespace(dispatch=dispatch))
    assert pack_upkeep.run_pack_upkeep(client, _state())[0]
    assert [d[0][0] for d in home.deposits] == [101, 103]
