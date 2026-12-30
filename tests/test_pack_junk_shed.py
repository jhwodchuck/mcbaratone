"""Odd pickups and worn spares must be bankable when an iron trip lacks pack room.

Live A1 2026-12-17: 28 of 36 slots used, the iron trip needed 10 free, and
every tidy reported "no_excess". Seven pickups were on no bank list, and a
spare stone sword and a 22-use spare shield were on no spare rule.
"""

from collections import Counter
from types import SimpleNamespace

import pytest

from baritone_client.automator import goal_reservations, pack_upkeep
from baritone_client.automator import spent_gear as sg
from baritone_client.automator.state_manager import Phase
from tests.test_spent_gear import ChestWorld, opened, tool  # noqa: F401 (fixture)

JUNK = {"minecraft:" + name for name in (
    "bone_meal", "oak_button", "ominous_bottle", "crimson_roots", "magma_cream", "birch_fence", "oak_slab",
)}
#: Everything else the live pack carried, and why a tidy must leave it.
KEEP = {
    "minecraft:cooked_porkchop": "prepared food",
    "minecraft:bow": "ranged weapon",
    "minecraft:iron_pickaxe": "mining pick",
    "minecraft:bucket": "water bucket kit",
    "minecraft:iron_sword": "main weapon",
    "minecraft:wooden_hoe": "farm tool",
    "minecraft:birch_planks": "under the plank reserve",
    "minecraft:blaze_rod": "objective counts carried rods",
    "minecraft:stone_sword": "spare gear rules decide, not the bank lists",
    "minecraft:flint_and_steel": "portal lighter",
    "minecraft:stick": "crafting",
    "minecraft:gold_ingot": "ward helmet",
    "minecraft:torch": "tunnel lighting",
    "minecraft:iron_shovel": "digging tool",
    "minecraft:cobblestone": "under the 64 floor",
    "minecraft:shield": "spare gear rules decide, not the bank lists",
    "minecraft:iron_ingot": "iron prep",
    "minecraft:golden_helmet": "spare piglin ward",
}


def live_pack(carrots=(64,)):
    """The 2026-12-17 A1 pack, in slot order, with placeholder slot numbers."""
    names = [
        ("cooked_porkchop", 4), ("bow", 1), ("bone_meal", 9), ("iron_pickaxe", 1), ("bucket", 1),
        ("oak_button", 1), ("iron_sword", 1), ("ominous_bottle", 1), ("wooden_hoe", 1), ("birch_planks", 2),
        ("crimson_roots", 4), ("blaze_rod", 5), ("stone_sword", 1), ("flint_and_steel", 1), ("magma_cream", 3),
        ("stone_sword", 1), ("stick", 3), ("gold_ingot", 2), ("torch", 13), ("birch_fence", 2), ("oak_slab", 5),
        ("iron_shovel", 1), ("cobblestone", 56), ("shield", 1), ("iron_ingot", 2), ("golden_helmet", 1),
    ] + [("carrot", n) for n in carrots]
    slots = [dict(slot=i, id="minecraft:" + name, count=count) for i, (name, count) in enumerate(names)]
    slots += [dict(slot=i, id="minecraft:air", count=0) for i in range(len(slots), 36)]
    return {"snapshot_valid": True, "inventory": slots}


def nether_state():
    state = SimpleNamespace()
    goal_reservations.set_goal(state, Phase.NETHER_AND_BLAZE)
    return state


def eligible(raw):
    retains = goal_reservations.retain_counts(nether_state(), pack_upkeep.CARRY_LIMITS)
    totals = Counter()
    for row in raw["inventory"]:
        totals[row["id"]] += row["count"]
    return {item for item in pack_upkeep._room_items(raw) if totals[item] > retains.get(item, 0)}


@pytest.mark.parametrize("carrots, extra", [((64,), set()), ((46, 64), {"minecraft:carrot"})])
def test_the_live_junk_is_offered_for_banking_and_the_kit_is_not(carrots, extra):
    offered = eligible(live_pack(carrots))
    assert offered == JUNK | extra
    assert not offered.intersection(KEEP)


def test_iron_farm_flower_can_free_last_departure_slot_without_spending_trade_kit():
    raw = live_pack()
    flower = "minecraft:poppy"
    cargo = ["minecraft:emerald", "minecraft:ender_pearl", "minecraft:blaze_rod"]
    for row, item in zip(raw["inventory"], [flower, *cargo]):
        row.update(id=item, count=1)
    offered = eligible(raw)
    assert flower in offered
    assert not offered.intersection(cargo)
    assert not offered.intersection(KEEP)


def test_every_live_item_is_either_banked_or_kept_for_a_reason():
    raw = live_pack((46, 64))
    carried = {row["id"] for row in raw["inventory"]} - {"minecraft:air", "minecraft:carrot"}
    offered = eligible(raw)
    unclassified = {item for item in carried if item not in offered and item not in KEEP}
    assert not unclassified, f"add these to a bank list or to KEEP with a reason: {sorted(unclassified)}"


@pytest.mark.parametrize("wood", ("oak", "spruce", "birch", "jungle", "acacia", "dark_oak", "mangrove", "cherry",
                                  "pale_oak", "bamboo", "crimson", "warped"))
@pytest.mark.parametrize("kind", ["button", "fence", "slab"])
def test_every_wood_button_fence_and_slab_is_bankable(wood, kind):
    assert f"minecraft:{wood}_{kind}" in pack_upkeep.BANKABLE_PICKUPS


@pytest.mark.parametrize("item", [
    "oak_fence_gate", "nether_brick_fence", "stone_button", "stone_slab", "cobblestone_slab", "oak_planks",
    "oak_door", "blaze_rod", "gold_ingot", "flint_and_steel", "torch", "shield", "golden_helmet",
])
def test_building_parts_and_kit_stay_off_the_pickup_list(item):
    assert "minecraft:" + item not in pack_upkeep.BANKABLE_PICKUPS


@pytest.mark.parametrize("count, banked", [(8, False), (17, True)])
def test_only_a_pile_of_doors_is_banked(count, banked):
    raw = live_pack()
    raw["inventory"][0].update(id="minecraft:oak_door", count=count)
    assert ("minecraft:oak_door" in eligible(raw)) is banked


# --- worn spares -------------------------------------------------------------

def plain(slot, name, damage, maximum):
    return dict(tool(slot, name, damage, maximum), plain_for_repair=True)


def gear_pack(*, filler=21, sword=35, stone=(74, 56), shield=314, plain_spares=True):
    """The live gear (wear as seen on 2026-12-17) plus filler stacks for pack pressure."""
    pack = [
        plain(0, "iron_sword", sword, 250),
        plain(1, "stone_sword", stone[0], 131),  # 57 uses
        plain(2, "stone_sword", stone[1], 131),  # 75 uses
        plain(3, "shield", shield, 336),  # 22 uses
        plain(4, "golden_helmet", 70, 77),  # 7 uses: the spare ward, never banked here
        plain(5, "iron_pickaxe", 100, 250),
        plain(6, "bow", 47, 384),
    ]
    if not plain_spares:
        for stack in pack[1:4]:
            stack["plain_for_repair"] = False
    pack += [tool(n, "torch", 0, 0, count=13) for n in range(7, 7 + filler)]
    return pack + [dict(slot=n, id="minecraft:air", count=0) for n in range(7 + filler, 36)]


OFFHAND = plain(40, "shield", 161, 336)  # 175 uses


class OffhandWorld(ChestWorld):
    """A chest world whose inventory read also reports the offhand."""

    def __init__(self, pack, offhand=(OFFHAND,), **kwargs):
        super().__init__(pack, free_chest_slots=27, **kwargs)
        self.offhand = [dict(item) for item in offhand]

    def dispatch(self, route, payload=None):
        data = super().dispatch(route, payload)
        if route == "get_inventory":
            data["offhand"] = [dict(item) for item in self.offhand]
        return data


def banked(world):
    return sorted((item["id"].split(":")[1], item["damage"]) for item in world.chest.values()
                  if item.get("max_damage"))


def test_the_live_spares_are_banked_and_every_working_piece_stays(opened):
    world = OffhandWorld(gear_pack())
    assert sg.bank_spent_gear(world, (2, 70, 3), state=nether_state()) == 2
    assert banked(world) == [("shield", 314), ("stone_sword", 74)]
    kept = {(item["id"].split(":")[1], item.get("damage")) for item in world.pack.values()}
    assert {("iron_sword", 35), ("stone_sword", 56), ("golden_helmet", 70), ("iron_pickaxe", 100)} <= kept


def test_a_roomy_pack_keeps_its_spares(opened):
    world = OffhandWorld(gear_pack(filler=19))  # 26 stacks: just room for an iron trip
    assert sg.bank_spent_gear(world, (2, 70, 3), state=nether_state()) == 0
    assert not world.clicks


#: The spare rules must hold on their own, with or without the expedition floors.
GOALS = pytest.mark.parametrize("goal", [True, False], ids=["nether_goal", "no_goal"])


def run_state(goal):
    return nether_state() if goal else SimpleNamespace()


@GOALS
@pytest.mark.parametrize("change", ["worn_iron_sword", "custom", "lone_stone"])
def test_a_stone_sword_stays_when_it_may_be_needed(opened, change, goal):
    pack = gear_pack(sword=240) if change == "worn_iron_sword" else gear_pack(plain_spares=change != "custom")
    if change == "lone_stone":
        pack[2] = tool(2, "torch", 0, 0, count=13)
    if change == "worn_iron_sword":
        pack[0]["plain_for_repair"] = False  # an enchanted sword: kept, so it cannot hide the rule
    world = OffhandWorld(pack, offhand=())
    sg.bank_spent_gear(world, (2, 70, 3), state=run_state(goal))
    assert not [item for item in banked(world) if item[0] == "stone_sword"]


@pytest.mark.parametrize("offhand, pack_shield, banked_shields", [
    ((OFFHAND,), None, [("shield", 314)]),  # a sound offhand shield covers the worn spare
    ((), None, []),  # no other shield: the worn one is all there is
    ((plain(40, "shield", 316, 336),), None, []),  # 20 uses in hand is no cover either
    ((plain(40, "shield", 311, 336),), None, []),  # 25 uses: over the floor, but no fallback once it breaks
    ((tool(40, "cooked_porkchop", 0, 0, count=4),), 161, [("shield", 314)]),  # offhand borrowed for a meal
])
@GOALS
def test_a_worn_shield_is_banked_only_beside_a_sound_one(opened, offhand, pack_shield, banked_shields, goal):
    pack = gear_pack()
    if pack_shield is not None:
        pack[-1] = plain(35, "shield", pack_shield, 336)
    world = OffhandWorld(pack, offhand=offhand)
    sg.bank_spent_gear(world, (2, 70, 3), state=run_state(goal))
    assert [item for item in banked(world) if item[0] == "shield"] == banked_shields
    if pack_shield is not None:
        assert any(item["id"] == "minecraft:shield" and item["damage"] == 161 for item in world.pack.values())


@GOALS
def test_a_custom_worn_shield_is_never_banked(opened, goal):
    world = OffhandWorld(gear_pack(plain_spares=False))
    sg.bank_spent_gear(world, (2, 70, 3), state=run_state(goal))
    assert banked(world) == []


def test_the_spare_ward_helmet_is_never_a_spare_or_bankable_pickup():
    pack = gear_pack()
    assert 4 not in sg._spare_gear(pack, [OFFHAND])
    assert ("minecraft:golden_helmet", 70) not in sg.spent_gear(pack, [OFFHAND])
    assert "minecraft:golden_helmet" not in pack_upkeep._room_items({"snapshot_valid": True, "inventory": pack})


def test_the_spare_rules_alone_pick_the_most_worn_plain_spares():
    """Without the goal floors or the bank-time protection: the rules themselves decide."""
    assert sg._spare_swords(gear_pack()) == {1}  # the 57-use sword; the 75-use one stays
    assert sg._spare_shields(gear_pack(), [OFFHAND]) == {3}
    custom = gear_pack(plain_spares=False)
    assert sg._spare_swords(custom) == set() and sg._spare_gear(custom, [OFFHAND]) == set()
