"""Hoglins are evaded, piglins are calmed with gold.

Live A1 2026-12-09, NETHER_AND_BLAZE: 8 of 12 deaths were in the Nether.
- The game blamed hoglins for four. Three were falls ("doomed to fall by
  Hoglin"), and each started with defense choosing ENGAGE "equipped for bounded
  melee" at 7-9 m and walking up to a 40 hp mob whose hit throws the player.
- It blamed piglins for the other four. A1 wore no gold, so every piglin was
  hostile, but defense ignored a piglin beyond 3.5 m because the bridge reports
  no aggression. One death went from 20 to 0 health in 37 s with no defense
  decision at all.
"""

from copy import deepcopy
from types import SimpleNamespace

import pytest

from baritone_client.automator import armor_upkeep
from baritone_client.automator.phases import nether_prep
from baritone_client.common import combat, cornered_defense, inventory, piglin_ward, resources
from baritone_client.common.defense import (
    DefenseMode,
    DefenseRuntime,
    assess_threats,
    choose_defense_action,
)
from baritone_client.common.piglin_ward import GOLD, WARD

PIECES = ("helmet", "chestplate", "leggings", "boots")
ARMOR_SLOTS = {5: "helmet", 6: "chestplate", 7: "leggings", 8: "boots"}
WORN_SLOT = {"helmet": 39, "chestplate": 38, "leggings": 37, "boots": 36}
MAX = {"iron_helmet": 165, "iron_chestplate": 240, "iron_leggings": 225,
       "iron_boots": 195, "golden_helmet": 77, "golden_boots": 91, "shield": 336}
NETHER = "minecraft:the_nether"
OVERWORLD = "minecraft:overworld"


def stack(item="minecraft:air", count=0, damage=0):
    name = item.split(":")[-1]
    return {"id": item, "count": count, "damage": damage, "components": {},
            "max_damage": MAX.get(name, 0)}


class Bot:
    """A bridge with a full pack, worn armour, SWAP clicks and a dimension."""

    def __init__(self, dimension=NETHER, helmet="minecraft:iron_helmet", helmet_damage=0):
        self.dimension = dimension
        self.main = [stack("minecraft:cobblestone", 64) for _ in range(36)]
        self.main[0] = stack("minecraft:iron_sword", 1)
        self.worn = {piece: stack(f"minecraft:iron_{piece}", 1) for piece in PIECES}
        self.worn["helmet"] = stack(helmet, 1, helmet_damage)
        self.offhand = stack()
        self.clicks = []
        self.routes = []

    def put(self, slot, item, count=1, damage=0):
        self.main[slot] = stack(item, count, damage)

    def dispatch(self, route, payload):
        self.routes.append(route)
        if route == "get_state":
            return {"dimension": self.dimension, "health": 20.0}
        if route == "close_screen":
            return {}
        if route == "get_inventory":
            return deepcopy({
                "inventory": [dict(s, slot=i) for i, s in enumerate(self.main) if s["count"]],
                "armor": [dict(s, slot=WORN_SLOT[p]) for p, s in self.worn.items() if s["count"]],
                "offhand": [dict(self.offhand, slot=40)] if self.offhand["count"] else [],
            })
        if route == "inventory_click":
            assert payload["type"] == "SWAP" and payload["button"] == 0
            self.clicks.append(payload["slot"])
            slot = payload["slot"]
            if slot in ARMOR_SLOTS:
                piece = ARMOR_SLOTS[slot]
                self.worn[piece], self.main[0] = self.main[0], self.worn[piece]
            else:
                logical = slot - 36 if slot >= 36 else slot
                self.main[logical], self.main[0] = self.main[0], self.main[logical]
            return {"postcondition_verified": True}
        raise AssertionError(f"unexpected route {route}")


def client_for(bot):
    return SimpleNamespace(transport=bot)


# --- Defense: hoglins ------------------------------------------------------


def _hoglin(distance, health=40.0):
    """Bridge fields for a hoglin: no aggression flags, as live."""
    return {"id": 9100, "uuid": "h", "type": "minecraft:hoglin", "distance": distance,
            "health": health, "position": {"x": 9.0, "y": 68.0, "z": -33.0},
            "velocity": {"x": 0.12, "y": -0.0784, "z": -0.02}}


def _decide(entities, player, health=20.0):
    threats = assess_threats(entities, player)
    return threats, choose_defense_action(
        threats, health=health, armor_count=4, has_weapon=True,
        runtime=DefenseRuntime(), now=100.0,
    )


@pytest.mark.parametrize("distance", [9.5, 7.9, 3.4])
def test_full_kit_evades_a_lone_hoglin_instead_of_chasing_it(distance):
    """01:24 (9.5 m), 00:16 (7.9 m) and 07:25 (3.4 m) all chose ENGAGE."""
    player = {"entity_id": 7, "health": 20.0, "dimension": NETHER,
              "block_position": {"x": 18, "y": 68, "z": -32}}
    threats, decision = _decide([_hoglin(distance)], player)
    assert [t.entity_type for t in threats] == ["hoglin"]
    assert decision.mode is DefenseMode.EVADE
    assert decision.reason == "avoid melee threat"


def test_a_cornered_hoglin_is_still_fought_in_place():
    """No escape endpoint: stand and fight rather than take free hits."""
    threats = assess_threats([_hoglin(1.4)], {"entity_id": 7})
    assert cornered_defense.engageable(threats[0])


# --- Defense: piglins ------------------------------------------------------


def _piglin(distance, **flags):
    return {"id": 9200, "uuid": "p", "type": "minecraft:piglin", "distance": distance,
            "health": 16.0, "position": {"x": -47.0, "y": 70.0, "z": 12.0},
            "velocity": {"x": 0.0, "y": -0.0784, "z": 0.0}, **flags}


@pytest.mark.parametrize("distance", [0.9, 6.0, 14.0])
def test_without_gold_a_piglin_is_hostile_at_any_range(distance):
    """The 00:09 death: piglins out past 3.5 m never counted as threats."""
    player = {"entity_id": 7, "dimension": NETHER, "wears_gold": False}
    assert [t.entity_type for t in assess_threats([_piglin(distance)], player)] == ["piglin"]


def test_an_unknown_gold_state_fails_safe_to_hostile():
    assert assess_threats([_piglin(8.0)], {"entity_id": 7})


@pytest.mark.parametrize("distance", [0.9, 3.0, 12.0])
def test_with_gold_on_a_piglin_is_left_alone(distance):
    """Hitting a calm piglin turns its whole group hostile."""
    player = {"entity_id": 7, "dimension": NETHER, "wears_gold": True}
    assert assess_threats([_piglin(distance)], player) == []


def test_reported_piglin_aggression_wins_over_gold():
    player = {"entity_id": 7, "dimension": NETHER, "wears_gold": True}
    assert assess_threats([_piglin(5.0, is_attacking=True)], player)
    assert assess_threats([_piglin(5.0, target_id=7)], player)


def test_zombified_piglins_keep_the_contact_range_rule():
    player = {"entity_id": 7, "dimension": NETHER, "wears_gold": False}
    zombified = dict(_piglin(8.0), type="minecraft:zombified_piglin")
    assert assess_threats([zombified], player) == []


# --- The combat snapshot carries wears_gold ----------------------------------


class SnapshotBot(Bot):
    def dispatch(self, route, payload):
        if route == "get_combat_snapshot":
            self.routes.append(route)
            return {"player": {"entity_id": 7, "health": 20.0, "dimension": self.dimension},
                    "entities": [_piglin(6.0)]}
        return super().dispatch(route, payload)


@pytest.mark.parametrize("helmet,gold", [(WARD, True), ("minecraft:iron_helmet", False)])
def test_nether_snapshot_reports_whether_gold_is_worn(helmet, gold):
    snapshot = combat._get_combat_snapshot(client_for(SnapshotBot(helmet=helmet)))
    assert snapshot["player"]["wears_gold"] is gold
    expected = [] if gold else ["piglin"]
    found = assess_threats(snapshot["entities"], snapshot["player"])
    assert [t.entity_type for t in found] == expected


def test_overworld_snapshot_costs_no_inventory_read():
    bot = SnapshotBot(dimension=OVERWORLD, helmet=WARD)
    snapshot = combat._get_combat_snapshot(client_for(bot))
    assert "wears_gold" not in snapshot["player"]
    assert bot.routes == ["get_combat_snapshot"]


def test_gold_reading_is_cached_between_ticks():
    bot = Bot(helmet=WARD)
    client = client_for(bot)
    for _ in range(3):
        snap = piglin_ward.note_gold(client, {"player": {"dimension": NETHER}})
        assert snap["player"]["wears_gold"] is True
    assert bot.routes.count("get_inventory") == 1


# --- Armour checks accept the ward -----------------------------------------


def test_golden_helmet_counts_as_an_iron_tier_helmet():
    """2 armour points either way; only the helmet is protection-equal."""
    assert inventory.has_full_armor(client_for(Bot(helmet=WARD)), minimum_material="iron")
    assert not inventory.has_full_armor(client_for(Bot(helmet=WARD)), minimum_material="diamond")
    boots = Bot()
    boots.worn["boots"] = stack("minecraft:golden_boots", 1)
    assert not inventory.has_full_armor(client_for(boots), minimum_material="iron")


@pytest.mark.parametrize("damage,durable", [(0, True), (61, True), (62, False)])
def test_ward_durability_floor_is_its_own(damage, durable):
    """Iron's 64-use floor would retire a 77-use golden helmet after 13."""
    client = client_for(Bot(helmet=WARD, helmet_damage=damage))
    assert inventory.has_durable_full_armor(client, minimum_material="iron") is durable


def test_iron_helmet_keeps_the_iron_floor():
    client = client_for(Bot(helmet_damage=165 - 20))
    assert not inventory.has_durable_full_armor(client, minimum_material="iron")


def test_nether_rearm_keeps_gold_on():
    bot = Bot(dimension=NETHER, helmet=WARD)
    bot.put(22, "minecraft:iron_helmet")
    inventory.equip_best_armor(client_for(bot))
    assert bot.worn["helmet"]["id"] == WARD
    assert bot.clicks == []


def test_overworld_rearm_puts_iron_back_on():
    bot = Bot(dimension=OVERWORLD, helmet=WARD)
    bot.put(22, "minecraft:iron_helmet")
    inventory.equip_best_armor(client_for(bot))
    assert bot.worn["helmet"]["id"] == "minecraft:iron_helmet"
    assert bot.main[22]["id"] == WARD


def test_upkeep_does_not_replace_a_worn_ward_with_iron():
    client = client_for(Bot(helmet=WARD, helmet_damage=30))
    assert armor_upkeep.worn_out_pieces(client) == []


# --- Putting the ward on ----------------------------------------------------


def test_carried_ward_is_swapped_in_with_a_full_pack():
    bot = Bot(dimension=OVERWORLD)
    bot.put(22, WARD)
    client = client_for(bot)
    client._piglin_ward_seen = (0.0, False)
    assert piglin_ward.put_on_ward(client, provision=False) is True
    assert bot.worn["helmet"]["id"] == WARD
    assert bot.main[22]["id"] == "minecraft:iron_helmet"
    assert bot.main[0]["id"] == "minecraft:iron_sword"
    assert client._piglin_ward_seen is None


def test_already_wearing_gold_needs_no_clicks():
    bot = Bot(helmet=WARD)
    assert piglin_ward.put_on_ward(client_for(bot)) is True
    assert bot.clicks == []


def test_no_ward_and_no_provisioning_leaves_the_trip_running():
    bot = Bot()
    assert piglin_ward.put_on_ward(client_for(bot), provision=False) is False
    assert bot.worn["helmet"]["id"] == "minecraft:iron_helmet"


def test_freshest_carried_ward_is_chosen_and_spent_ones_skipped():
    bot = Bot(dimension=OVERWORLD)
    bot.put(10, WARD, damage=70)   # 7 uses left: below the floor
    bot.put(22, WARD, damage=20)
    assert piglin_ward.put_on_ward(client_for(bot), provision=False) is True
    assert bot.worn["helmet"]["damage"] == 20


def test_banked_ward_is_withdrawn(monkeypatch):
    bot = Bot(dimension=OVERWORLD)
    asked = []

    def withdraw(client, requirements, **kwargs):
        asked.append((dict(requirements), kwargs))
        if WARD in requirements:
            bot.put(30, WARD)
        return 1

    monkeypatch.setattr(inventory, "withdraw_required_from_catalog", withdraw)
    monkeypatch.setattr(resources, "ensure_supplies",
                        lambda *_a, **_k: pytest.fail("must not craft when one is banked"))
    assert piglin_ward.put_on_ward(client_for(bot), state="STATE") is True
    assert bot.worn["helmet"]["id"] == WARD
    assert asked == [({WARD: 1}, {"state": "STATE", "max_travel_distance": 96.0,
                                  "max_vertical_distance": 32.0})]


def test_ward_is_crafted_from_banked_gold(monkeypatch):
    bot = Bot(dimension=OVERWORLD)
    crafted = []

    def withdraw(client, requirements, **_kwargs):
        if GOLD in requirements:
            bot.put(31, GOLD, count=5)
        return 1

    def ensure(client, requirements, timeout):
        crafted.append(dict(requirements))
        bot.put(31, WARD)
        return SimpleNamespace(success=True)

    monkeypatch.setattr(inventory, "withdraw_required_from_catalog", withdraw)
    monkeypatch.setattr(resources, "ensure_supplies", ensure)
    assert piglin_ward.put_on_ward(client_for(bot)) is True
    assert crafted == [{WARD: 1}]
    assert bot.worn["helmet"]["id"] == WARD


def test_ward_is_never_crafted_by_mining_gold(monkeypatch):
    bot = Bot(dimension=OVERWORLD)
    bot.put(31, GOLD, count=4)
    monkeypatch.setattr(inventory, "withdraw_required_from_catalog", lambda *_a, **_k: -1)
    monkeypatch.setattr(resources, "ensure_supplies",
                        lambda *_a, **_k: pytest.fail("4 ingots must not start a gold hunt"))
    assert piglin_ward.put_on_ward(client_for(bot)) is False


def test_provisioning_errors_never_fail_the_trip(monkeypatch):
    def boom(*_a, **_k):
        raise RuntimeError("storage unreachable")

    monkeypatch.setattr(inventory, "withdraw_required_from_catalog", boom)
    assert piglin_ward.put_on_ward(client_for(Bot(dimension=OVERWORLD))) is False


def test_golden_helmet_has_a_crafting_route():
    assert "minecraft:golden_helmet" in resources.DEFAULT_REQUIREMENT_STRATEGIES


# --- The Nether phase puts it on before the portal ---------------------------


def _phase_with_portal(monkeypatch, dimension):
    handler = nether_prep.NetherAndBlazeHandler()
    calls = []
    monkeypatch.setattr(handler, "_current_dimension", lambda _c: dimension)
    monkeypatch.setattr(
        nether_prep, "put_on_ward",
        lambda client, state, provision=True: calls.append(("ward", provision)) or True,
    )
    monkeypatch.setattr(
        nether_prep, "enter_portal",
        lambda *_a, **_k: calls.append(("portal", None)) or True,
    )
    monkeypatch.setattr(nether_prep, "find_nearest_portal", lambda *_a: (-50, 82, -7))
    state = SimpleNamespace(
        add_location=lambda *_a, **_k: None,
    )
    handler._persisted_portal_candidates = lambda _state, _dim: [(-433, 80, -31)]
    return handler, state, calls


def test_ward_goes_on_in_the_overworld_before_the_portal(monkeypatch):
    handler, state, calls = _phase_with_portal(monkeypatch, OVERWORLD)
    assert handler._enter_nether(SimpleNamespace(), state) is True
    assert calls == [("ward", True), ("portal", None)]


def test_already_in_the_nether_only_equips_a_carried_ward(monkeypatch):
    handler, state, calls = _phase_with_portal(monkeypatch, NETHER)
    assert handler._enter_nether(SimpleNamespace(), state) is True
    assert calls == [("ward", False)]


def test_nether_readiness_accepts_the_ward(monkeypatch):
    """A retry inside the Nether must not send a warded bot home to rearm."""
    monkeypatch.setattr(nether_prep, "equip_best_weapon", lambda _client: True)
    bot = Bot(helmet=WARD, helmet_damage=30)
    bot.offhand = stack("minecraft:shield", 1)
    bot.put(6, "minecraft:cooked_porkchop", count=8)
    client = client_for(bot)
    state = {"health": 20.0, "food_level": 20, "is_dead": False}
    ready = nether_prep.NetherAndBlazeHandler._nether_loadout_ready(client, state)
    assert ready is True


@pytest.mark.parametrize("helmet,aborts", [(WARD, False), ("minecraft:iron_helmet", True)])
def test_blaze_approach_aborts_for_a_piglin_only_without_gold(monkeypatch, helmet, aborts):
    """The melee approach reads get_state, not the combat snapshot."""
    from baritone_client.common import combat_melee

    class ApproachBot(Bot):
        def dispatch(self, route, payload):
            if route == "get_state":
                return {"dimension": NETHER, "health": 20.0, "food_level": 20,
                        "entity_id": 7, "block_position": {"x": 0, "y": 70, "z": 0}}
            return super().dispatch(route, payload)

    blaze = {"id": 9300, "type": "minecraft:blaze", "distance": 9.0,
             "position": {"x": 9, "y": 72, "z": 0}}
    monkeypatch.setattr(combat, "get_nearby_entities", lambda *_a, **_k: [blaze, _piglin(5.0)])
    intervention = {"reason": None}
    stopped = combat_melee._supervise_approach(
        client_for(ApproachBot(helmet=helmet)), target_id=9300, retreat_health=12,
        tracking_radius=64, no_retreat=False, abort_on_other_hostiles=True,
        intervention=intervention, shielding={"active": False}, shield={"ready": False},
    )
    assert stopped is aborts
    assert intervention["reason"] == ("secondary_hostile" if aborts else None)


# --- gold for the ward (live A1 2026-12-10) ------------------------------------------
# Every Nether trip logged "No golden helmet for the Nether; piglins will be
# hostile": A1 had no gold carried, worn or banked within reach, and nothing
# mined it. Piglins then caused 2 of 7 Nether deaths in one afternoon.

RAW_GOLD = piglin_ward.RAW_GOLD


def test_gold_is_wanted_with_no_ward_and_no_gold():
    bot = Bot(dimension=OVERWORLD)
    assert piglin_ward.gold_wanted(client_for(bot), state=None) is True


@pytest.mark.parametrize("setup", ["worn", "carried", "ingots", "raw"])
def test_gold_is_not_wanted_once_a_ward_or_enough_gold_is_at_hand(setup):
    bot = Bot(dimension=OVERWORLD, helmet=WARD if setup == "worn" else "minecraft:iron_helmet")
    if setup == "carried":
        bot.put(20, WARD)
    if setup == "ingots":
        bot.put(20, GOLD, count=5)
    if setup == "raw":
        bot.put(20, GOLD, count=2)
        bot.put(21, RAW_GOLD, count=3)
    assert piglin_ward.gold_wanted(client_for(bot), state=None) is False


@pytest.mark.parametrize("banked, wanted", [({GOLD: 3}, False), ({GOLD: 2}, True),
                                            ({WARD: 1}, False), ({"minecraft:golden_boots": 1}, True)])
def test_gold_banked_near_home_counts(monkeypatch, banked, wanted):
    bot = Bot(dimension=OVERWORLD)
    bot.put(20, GOLD, count=2)
    monkeypatch.setattr(piglin_ward, "_banked_near_home",
                        lambda _state, items: sum(banked.get(i, 0) for i in items))
    assert piglin_ward.gold_wanted(client_for(bot), state="STATE") is wanted


def test_after_a_trip_raw_gold_is_smelted_and_a_helmet_crafted(monkeypatch):
    from baritone_client.common import livestock_food

    bot = Bot(dimension=OVERWORLD)
    bot.put(20, RAW_GOLD, count=5)
    smelted, crafted = [], []

    def smelt(client, output, target, furnace):
        smelted.append((output, target, furnace))
        bot.put(20, GOLD, count=5)

    def ensure(client, requirements, timeout):
        crafted.append(dict(requirements))
        bot.put(20, WARD)

    monkeypatch.setattr(livestock_food, "_home_furnace", lambda _c, _s: (1, 2, 3))
    monkeypatch.setattr(resources, "_smelt_with_furnace", smelt)
    monkeypatch.setattr(resources, "ensure_supplies", ensure)
    detail = piglin_ward.stock_ward(client_for(bot), "STATE")
    assert smelted == [(GOLD, 5, (1, 2, 3))] and crafted == [{WARD: 1}]
    assert detail == "smelted 5 gold; crafted a golden helmet for piglins"


def test_no_second_helmet_and_no_work_without_gold(monkeypatch):
    monkeypatch.setattr(resources, "ensure_supplies", lambda *_a, **_k: pytest.fail("no craft"))
    monkeypatch.setattr(resources, "_smelt_with_furnace", lambda *_a, **_k: pytest.fail("no smelt"))
    assert piglin_ward.stock_ward(client_for(Bot(dimension=OVERWORLD)), "STATE") == ""
    bot = Bot(dimension=OVERWORLD)
    bot.put(20, WARD)
    bot.put(21, GOLD, count=9)
    assert piglin_ward.stock_ward(client_for(bot), "STATE") == ""


def test_carried_golden_boots_calm_piglins_too():
    bot = Bot(dimension=OVERWORLD)
    bot.put(22, "minecraft:golden_boots")
    assert piglin_ward.put_on_ward(client_for(bot), provision=False) is True
    assert bot.worn["boots"]["id"] == "minecraft:golden_boots"
    assert bot.worn["helmet"]["id"] == "minecraft:iron_helmet"
