"""A fenced animal pen at home: site, earthwork, fence ring and gate."""

from types import SimpleNamespace
import time

import pytest

from baritone_client.automator import animal_pen, house_upkeep, pen_repair, stone_house, storehouse
from baritone_client.automator.adaptive_scheduler import GameSignals
from baritone_client.automator.local_opportunity import OpportunityKind
from baritone_client.common import base, build_safety, harness_ops, home_respawn, house_clearing, inventory, navigation

HOUSE = (100, 64, 100)  # placeholder starter house origin
ANCHOR = (103, 65, 103)  # placeholder base anchor inside the house
GROUND_Y = 64
GRASS, AIR, POLISHED = "minecraft:grass_block", "minecraft:air", "minecraft:polished_andesite"
COBBLE, DIRT = "minecraft:cobblestone", "minecraft:dirt"
FENCE, GATE = "minecraft:oak_fence", "minecraft:oak_fence_gate"


def _state(**custom):
    house = {"origin": list(HOUSE), "repaired": True, "structure_checked_at": time.time()}
    return SimpleNamespace(custom_data={"structures": {"starter_house": house},
                                        "base_location": list(ANCHOR), **custom})


def _voxels(ground=None, extra=None, center=(103, 65, 98), radius=24):
    ground = ground or {}
    cx, _cy, cz = center
    voxels = [{"x": x, "y": ground.get((x, z), GROUND_Y), "z": z, "id": GRASS}
              for x in range(cx - radius, cx + radius + 1) for z in range(cz - radius, cz + radius + 1)]
    voxels += [{"x": x, "y": y, "z": z, "id": block} for (x, y, z), block in (extra or {}).items()]
    return voxels


def _site(ground=None, extra=None, **kwargs):
    kwargs.setdefault("keep_out", animal_pen._keep_out(_state(), HOUSE))
    return animal_pen.find_pen_site(_voxels(ground, extra), (103, 65, 98), anchor=ANCHOR, **kwargs)


def _columns(origin, pad=0):
    ox, _y, oz = origin
    return {(ox + dx, oz + dz) for dx in range(-pad, animal_pen.SIZE + pad)
            for dz in range(-pad, animal_pen.SIZE + pad)}


def _only(origin):
    """A wall ring that leaves room for a pen at ``origin`` and nowhere else."""
    ox, _y, oz = origin
    return (ox - 3, oz - 3, ox + animal_pen.SIZE + 2, oz + animal_pen.SIZE + 2)


# --- site --------------------------------------------------------------------------

def test_a_flat_site_near_home_clear_of_the_house():
    origin, low, high = _site()
    assert (low, high) == ((), ())
    assert origin[1] == GROUND_Y
    house = {(HOUSE[0] + dx, HOUSE[2] + dz) for dx in range(-3, 10) for dz in range(-5, 10)}
    assert not _columns(origin) & house


def test_the_site_keeps_clear_of_base_features_and_inside_the_wall():
    first, _low, _high = _site()
    bed = (first[0] + 3, GROUND_Y + 1, first[2] + 3)
    second, _l, _h = _site(keep_clear=[bed])
    assert min(abs(bed[0] - x) + abs(bed[2] - z) for x, z in _columns(second)) >= animal_pen.FEATURE_CLEARANCE
    ring = (first[0] - 2, 60, 140, 140)  # the free site would sit two blocks off the wall line
    inside, _l, _h = _site(inside=ring)
    assert inside != first
    xs = [x for x, _z in _columns(inside)]
    zs = [z for _x, z in _columns(inside)]
    assert ring[0] + 2 < min(xs) and max(xs) < ring[2] - 2 and ring[1] + 2 < min(zs) and max(zs) < ring[3] - 2


def test_ground_higher_just_outside_the_fence_is_cut_down_to_the_floor():
    """A mob standing one block above the floor steps straight over a fence.

    Live A1 2026-12-13: every candidate on the hillside home had higher ground
    on its uphill side, so refusing them left no site at all.
    """
    first, _low, _high = _site()
    ox, _y, oz = first
    behind = (ox + 2, oz + animal_pen.SIZE)
    origin, low, high = _site(ground={behind: GROUND_Y + 1}, inside=_only(first))
    assert origin == first and low == () and high == ((*behind, GROUND_Y + 1),)
    dig = [cell for cell, role in animal_pen.pen_plan(origin, low, high) if role == "dig"]
    assert dig == [(behind[0], GROUND_Y + 1, behind[1])]


def test_a_steep_bank_or_a_block_beside_the_fence_rules_a_site_out():
    first, _low, _high = _site()
    ox, y, oz = first
    behind = (ox + 2, oz + animal_pen.SIZE)
    assert _site(ground={behind: GROUND_Y + animal_pen.MAX_CUT}, inside=_only(first))[0] == first
    steep = GROUND_Y + 1 + animal_pen.MAX_CUT + animal_pen.MAX_FILL  # too high even with the floor raised
    assert _site(ground={behind: steep}, inside=_only(first)) is None
    trunk = {(behind[0], y + dy, behind[1]): "minecraft:oak_log" for dy in (1, 2, 3)}
    assert _site(extra=trunk, inside=_only(first)) is None


def test_cutting_the_margin_counts_as_earthwork():
    first, _low, _high = _site()
    bank = {c: GROUND_Y + 2 for c in animal_pen._margin(first[0], first[2])}  # 32 columns, 64 blocks
    assert _site(ground=bank, inside=_only(first)) is None


def test_old_cobblestone_paving_is_dug_like_earth():
    first, _low, _high = _site()
    ox, y, oz = first
    path = {(ox + dx, y + 1, oz + 3): "minecraft:cobblestone" for dx in range(animal_pen.SIZE)}
    origin, low, high = _site(extra=path, inside=_only(first))
    assert origin == first and sorted(high) == sorted((x, z, y + 1) for x, _y, z in path)
    assert _site(extra={(ox + 3, y + 1, oz + 3): "minecraft:oak_planks"})[0] != first


@pytest.mark.parametrize("outside, beyond, usable", [
    (0, 0, True), (-1, 0, True), (-1, -1, True), (0, 1, True), (-2, 0, False), (0, -2, False), (0, 2, False),
])
def test_the_walk_up_to_the_gate_is_at_most_one_step(outside, beyond, usable):
    first, _low, _high = _site()
    ox, y, oz = first
    gate_x = ox + animal_pen.GATE_DX
    ground = {(gate_x, oz - 1): y + outside, (gate_x, oz - 2): y + beyond}
    assert (_site(ground=ground)[0] == first) is usable


def test_a_hillside_is_levelled_by_cut_and_fill():
    heights = {(x, z): GROUND_Y + (1 if x % 2 else 0) for x in range(60, 140) for z in range(60, 140)}
    origin, low, high = _site(ground=heights)
    assert origin[1] in (GROUND_Y, GROUND_Y + 1)
    assert low or high
    plan = animal_pen.pen_plan(origin, low, high)
    assert {cell for cell, role in plan if role == "dig"} == {(x, GROUND_Y + 1, z) for x, z, _g in high}


def test_trees_and_water_rule_a_site_out():
    first, _low, _high = _site()
    ox, y, oz = first
    log = {(ox + 2, y + 1, oz + 2): "minecraft:oak_log"}
    assert _site(extra=log)[0] != first
    pond = {(ox + 4, y + 1, oz + 4): "minecraft:water"}  # standing water on the grass
    assert _site(extra=pond)[0] != first


def test_no_site_in_a_bog():
    wet = {(x, GROUND_Y, z): "minecraft:water" for x in range(70, 140) for z in range(70, 130)}
    assert _site(extra=wet) is None


# --- plan --------------------------------------------------------------------------

def test_the_plan_digs_top_down_fills_bottom_up_then_floor_then_fences():
    origin = (90, 64, 99)
    plan = animal_pen.pen_plan(origin, low=[(91, 100, 62)], high=[(92, 101, 66)])
    roles = [role for _cell, role in plan]
    assert roles == sorted(roles, key=["dig", "fill", "floor", "fence"].index)
    assert [c for c, r in plan if r == "dig"] == [(92, 66, 101), (92, 65, 101)]
    assert [c for c, r in plan if r == "fill"] == [(91, 63, 100), (91, 64, 100)]
    assert len({c for c, _r in plan}) == len(plan) == 2 + 2 + 48 + 23, "the filled top is not a floor cell too"
    fences = [c for c, r in plan if r == "fence"]
    assert len(fences) == animal_pen.FENCES_NEEDED == 23
    assert animal_pen.gate_cell(origin) == (93, 65, 99) and (93, 65, 99) not in fences


@pytest.mark.parametrize("block, fenced", [
    (FENCE, True), ("minecraft:spruce_fence", True), (GATE, True), ("minecraft:cobblestone_wall", True),
    ("minecraft:cobblestone", False), (POLISHED, False), (AIR, False),
])
def test_only_fence_height_blocks_count_as_fence(block, fenced):
    """A full block is one high, which a pig jumps."""
    assert animal_pen._matches(block, "fence") is fenced


# --- building ----------------------------------------------------------------------

class Yard:
    """Blocks of a grass world; placing, digging, crafting and the gate's facing."""

    def __init__(self, monkeypatch, pack=None, height=lambda _x, _z: GROUND_Y, home=None):
        self.blocks = {}
        self.height = height
        self.pack = {COBBLE: 200, POLISHED: 200, "minecraft:oak_planks": 64, **(pack or {})}
        self.home = dict(home or {})
        self.withdrawals = []
        self.stood = (103, 65, 98)
        self.yaw = None
        self.placed = []
        self.gate_facing = None
        self.walks = []
        self.states = {}
        self.crafted = []
        self.dug = []
        mp = monkeypatch
        mp.setattr(pen_repair.pearl_shelter, "_safe", lambda _c, point: point == self.stood)
        mp.setattr(storehouse, "_get_in_reach", lambda *_a, **_k: True)
        mp.setattr(storehouse, "_withdraw_planks", lambda *_a, **_k: None)
        mp.setattr(stone_house, "fetch_stone", self.refuse)
        mp.setattr(home_respawn, "withdraw_from_home_containers", self.withdraw)
        mp.setattr(build_safety, "has_build_survival_margin", lambda *_a, **_k: True)
        mp.setattr(base, "robust_place", self.place)
        mp.setattr(house_clearing, "break_house_block", self.dig)
        mp.setattr(inventory, "get_inventory", lambda _c: {k: v for k, v in self.pack.items() if v > 0})
        mp.setattr(inventory, "count_item", lambda _c, item: self.pack.get(item, 0))
        mp.setattr(inventory, "craft", self.craft)
        mp.setattr(inventory, "select_item", lambda _c, item, **_k: self.pack.get(item, 0) > 0)
        mp.setattr(harness_ops, "move_near", lambda _c, x, y, z, **_k: self._walk((x, y, z)))
        mp.setattr(navigation, "goto", lambda _c, x, y, z, **_k: self._walk((x, y, z)))
        mp.setattr(animal_pen.time, "sleep", lambda _s: None)
        self.client = SimpleNamespace(transport=SimpleNamespace(dispatch=self.dispatch))

    def _walk(self, cell):
        self.walks.append(cell)
        self.stood = cell
        return True

    @staticmethod
    def refuse(*_a, **_k):
        raise AssertionError("the pen must not fetch the polished stone the wall and buildings need")

    def withdraw(self, _client, _state, item, wanted, **_k):
        self.withdrawals.append((item, wanted))
        taken = min(self.home.get(item, 0), max(0, wanted - self.pack.get(item, 0)))
        self.home[item] = self.home.get(item, 0) - taken
        self.pack[item] = self.pack.get(item, 0) + taken

    def block(self, cell):
        return self.blocks.get(cell, GRASS if cell[1] <= self.height(cell[0], cell[2]) else AIR)

    def dispatch(self, route, payload=None):
        payload = payload or {}
        if route == "get_block":
            cell = (payload["x"], payload["y"], payload["z"])
            block = self.block(cell)
            props = {"facing": self.gate_facing, "open": "false"} if block.endswith("_gate") else {}
            return {"id": block, "state": self.states.get(cell, props), "loaded": True}
        if route == "settings":
            return {"key": payload["get"], "value": "1" if payload["get"] == "maxFallHeightNoWater" else "false"}
        if route == "find_blocks":
            cx, cy, cz = (payload["center"][key] for key in "xyz")
            r = payload["radius"]
            found = [{"x": x, "y": y, "z": z, "block": block}
                     for x in range(cx - r, cx + r + 1) for y in range(cy - r, cy + r + 1)
                     for z in range(cz - r, cz + r + 1)
                     if (block := self.block((x, y, z))) in payload["blocks"]]
            return dict(dimension="minecraft:overworld", count=len(found), found=found,
                        complete=True, center=payload["center"])
        if route == "get_state":
            x, y, z = self.stood
            return dict(dimension="minecraft:overworld", block_position=dict(x=x, y=y, z=z), is_pathing=False,
                        health=20, game_mode="survival", is_on_ground=True, is_dead=False)
        if route == "get_view":
            r = int(payload.get("radius", 5))
            cx, _cy, cz = self.stood
            return {"voxels": [{"x": x, "y": self.height(x, z), "z": z, "id": GRASS}
                               for x in range(cx - r, cx + r + 1) for z in range(cz - r, cz + r + 1)]}
        if route == "look":
            self.yaw = payload["yaw"]
        if route == "place_block":
            self.pack[payload["block"]] -= 1
            self.blocks[(payload["x"], payload["y"], payload["z"])] = payload["block"]
            self.gate_facing = "south" if self.yaw == 0.0 else "east"
        return {}

    def place(self, _client, x, y, z, item):
        if self.pack.get(item, 0) < 1 or self.block((x, y, z)) not in (AIR, "minecraft:water"):
            return False  # Minecraft places only into air or water
        self.pack[item] -= 1
        self.blocks[(x, y, z)] = item
        self.placed.append(((x, y, z), item))
        return True

    def dig(self, _client, x, y, z, _current):
        self.blocks[(x, y, z)] = AIR
        self.dug.append((x, y, z))

    def craft(self, _client, item, count=1):
        self.crafted.append((item, count))
        if item == "minecraft:stick":
            self.pack["minecraft:oak_planks"] -= -(-count // 4) * 2
        elif item.endswith("_fence"):
            crafts = -(-count // 3)
            self.pack["minecraft:oak_planks"] -= 4 * crafts
            self.pack["minecraft:stick"] -= 2 * crafts
        elif item.endswith("_fence_gate"):
            self.pack["minecraft:oak_planks"] -= 2
            self.pack["minecraft:stick"] -= 4
            count = 1
        else:
            return False
        if min(self.pack.get("minecraft:oak_planks", 0), self.pack.get("minecraft:stick", 0)) < 0:
            return False
        self.pack[item] = self.pack.get(item, 0) + (3 * -(-count // 3) if item.endswith("_fence") else
                                                    4 * -(-count // 4) if item == "minecraft:stick" else count)
        return True


def _build(yard, state, passes=6):
    results = []
    for _ in range(passes):
        results.append(animal_pen.run_animal_pen(yard.client, state, now=1000.0))
        if state.custom_data[animal_pen.KEY].get("finished"):
            break
    return results


def test_a_pen_is_built_over_passes_and_the_gate_opens_north_south(monkeypatch):
    yard = Yard(monkeypatch)
    state = _state()
    results = _build(yard, state)
    record = state.custom_data[animal_pen.KEY]
    origin = tuple(record["origin"])
    assert record["finished"] and all(ok for ok, *_rest in results)
    ring = animal_pen.fence_tops(origin)
    gate = animal_pen.gate_cell(origin)
    assert {cell for cell in ring if cell != gate} == {cell for cell, item in yard.placed if item == FENCE}
    assert yard.blocks[gate] == GATE and yard.gate_facing == "south"
    assert yard.stood[2] < gate[2], "the gate is hung from outside the north side"
    assert state.custom_data["structures"]["animal_pen"] == {"origin": list(origin), "gate": list(gate), "size": 7}
    assert results[-1][1] == f"animal pen at {origin}: 73/73 cells; gate hung at {gate}"


def test_each_pass_is_bounded(monkeypatch):
    yard = Yard(monkeypatch, height=lambda x, _z: GROUND_Y + (1 if x % 2 else 0))
    state = _state()
    ok, _detail, before, after = animal_pen.run_animal_pen(yard.client, state, now=1000.0)
    assert ok and len(yard.placed) + len(yard.dug) == after - before == animal_pen.BATCH
    assert not state.custom_data[animal_pen.KEY]["finished"]
    assert state.custom_data[animal_pen.KEY]["next_check"] == 1000.0, "more work: due again after the job cooldown"


def test_a_hillside_pen_is_cut_and_filled_level(monkeypatch):
    yard = Yard(monkeypatch, height=lambda x, _z: GROUND_Y + (1 if x % 2 else 0))
    state = _state()
    _build(yard, state, passes=10)
    record = state.custom_data[animal_pen.KEY]
    assert record["finished"]
    ox, y, oz = record["origin"]
    for dx in range(7):
        for dz in range(7):
            assert yard.block((ox + dx, y, oz + dz)) != AIR, "solid floor"
            if (dx, dz) not in animal_pen.ring():
                assert yard.block((ox + dx, y + 1, oz + dz)) == AIR, "level yard, nothing to jump from"
    for x, z in animal_pen._margin(ox, oz):
        assert yard.block((x, y + 1, z)) == AIR, "nothing outside to step over the fence from"


def test_an_existing_full_block_on_the_ring_is_replaced_by_a_fence(monkeypatch):
    yard = Yard(monkeypatch)
    state = _state()
    origin, _low, _high = _site()
    state.custom_data[animal_pen.KEY] = {"origin": list(origin), "low": [], "high": []}
    rubble = (origin[0], origin[1] + 1, origin[2] + 3)
    yard.blocks[rubble] = "minecraft:cobblestone"
    _build(yard, state)
    assert yard.blocks[rubble] == FENCE


def _hillside(x, _z):
    return GROUND_Y + (1 if x % 2 else 0)


def test_fill_and_floor_are_cobblestone_fetched_from_home_and_polished_stone_is_kept(monkeypatch):
    # Live A1 2026-12-13: no polished stone at home stopped the pen at 44/92 cells.
    yard = Yard(monkeypatch, pack={COBBLE: 0}, height=_hillside, home={COBBLE: 772})
    state = _state()
    _build(yard, state, passes=10)
    assert state.custom_data[animal_pen.KEY]["finished"]
    laid = [item for _cell, item in yard.placed if item != FENCE]
    assert laid and set(laid) == {COBBLE}
    assert yard.pack[POLISHED] == 200, "polished stone is for the wall and buildings"
    assert yard.withdrawals and {item for item, _n in yard.withdrawals} == {COBBLE}
    assert yard.home[COBBLE] == 772 - len(laid) + yard.pack[COBBLE]


def test_a_pass_fetches_only_what_its_batch_is_short(monkeypatch):
    yard = Yard(monkeypatch, pack={COBBLE: 3, DIRT: 2}, height=_hillside, home={COBBLE: 772})
    animal_pen._fetch_fill(yard.client, _state(), 20)
    assert yard.withdrawals == [(COBBLE, 3 + 20 - 5)]
    animal_pen._fetch_fill(yard.client, _state(), 20)
    assert len(yard.withdrawals) == 1, "carrying enough already: no trip to the chests"


def test_dug_dirt_fills_once_the_cobblestone_runs_out(monkeypatch):
    yard = Yard(monkeypatch, pack={COBBLE: 5, DIRT: 200}, height=_hillside)
    state = _state()
    _build(yard, state, passes=10)
    assert state.custom_data[animal_pen.KEY]["finished"]
    laid = [item for _cell, item in yard.placed if item != FENCE]
    assert laid[:5] == [COBBLE] * 5 and set(laid[5:]) == {DIRT}


def test_no_fill_anywhere_stops_the_pass_and_says_so(monkeypatch):
    yard = Yard(monkeypatch, pack={COBBLE: 0}, height=_hillside)
    state = _state()
    ok, detail, _b, _a = animal_pen.run_animal_pen(yard.client, state, now=1000.0)
    assert detail.endswith("stopped: out of cobblestone")
    assert not any(item == POLISHED for _cell, item in yard.placed)


def test_the_pen_is_not_finished_until_the_gate_hangs(monkeypatch):
    yard = Yard(monkeypatch)
    monkeypatch.setattr(animal_pen, "_hang_gate", lambda *_a: (False, "no fence gate, and no planks at home"))
    state = _state()
    ok, detail, _b, after = animal_pen.run_animal_pen(yard.client, state, now=1000.0)
    assert ok and after == 72 and detail.endswith("72/73 cells; no fence gate, and no planks at home")
    assert not state.custom_data[animal_pen.KEY]["finished"]
    assert "animal_pen" not in state.custom_data["structures"]


def test_an_east_west_gate_is_rehung(monkeypatch):
    yard = Yard(monkeypatch, pack={GATE: 1})
    origin = (90, 64, 99)
    gate = animal_pen.gate_cell(origin)
    yard.blocks[gate] = GATE
    yard.gate_facing = "east"
    hung, detail = animal_pen._hang_gate(yard.client, _state(), origin)
    assert hung and yard.gate_facing == "south" and detail == f"gate hung at {gate}"


def test_fences_are_crafted_from_planks(monkeypatch):
    yard = Yard(monkeypatch)
    assert animal_pen._ensure_fences(yard.client, _state(), 23) >= 23
    assert ("minecraft:oak_fence", 23) in yard.crafted


def test_no_planks_means_no_fences_and_says_so(monkeypatch):
    yard = Yard(monkeypatch, pack={"minecraft:oak_planks": 3})
    state = _state()
    origin, _low, _high = _site()
    state.custom_data[animal_pen.KEY] = {"origin": list(origin), "low": [], "high": []}
    ok, detail, _before, _after = animal_pen.run_animal_pen(yard.client, state, now=1000.0)
    assert not ok and "no fences, and too few planks" in detail
    assert state.custom_data[animal_pen.KEY]["next_check"] == 1000.0 + animal_pen.FAIL_RETRY_SECONDS


def test_no_site_backs_off_a_day(monkeypatch):
    yard = Yard(monkeypatch)
    monkeypatch.setattr(animal_pen, "_choose_site", lambda *_a: None)
    state = _state()
    ok, detail, _b, _a = animal_pen.run_animal_pen(yard.client, state, now=1000.0)
    assert not ok and detail == "no level 7x7 site within 24 m of home"
    assert state.custom_data[animal_pen.KEY]["next_check"] == 1000.0 + animal_pen.NO_SITE_RETRY_SECONDS
    assert not animal_pen.pen_due(state, now=2000.0)


def test_a_no_site_back_off_from_an_older_search_is_retried():
    """Live A1 2026-12-13: the first search looked from the wrong spot and backed off a day."""
    state = _state(**{animal_pen.KEY: {"next_check": 1000.0 + animal_pen.NO_SITE_RETRY_SECONDS}})
    assert animal_pen.pen_due(state, now=2000.0)
    assert animal_pen.select_pen_opportunity(state, _signals(), True) is not None


def test_the_site_is_searched_for_from_the_home_anchor(monkeypatch):
    """The view is a cube round the player; a site must lie within reach of the anchor."""
    yard = Yard(monkeypatch)
    looked_from = []
    monkeypatch.setattr(animal_pen, "_choose_site", lambda *_a: looked_from.append(yard.stood))
    animal_pen.run_animal_pen(yard.client, _state(), now=1000.0)
    assert looked_from == [ANCHOR]


def test_a_finished_pen_is_inspected_and_tended_even_after_a_long_absence(monkeypatch):
    from baritone_client.automator import pen_herd

    yard = Yard(monkeypatch)
    state = _state()
    _build(yard, state)
    record = state.custom_data[animal_pen.KEY]
    assert record["next_check"] == 1000.0 and record["inspected_at"] == 1000.0
    tended = []
    outcome = [(True, "pen holds 1 animal(s); led a pig into the pen", 0, 1),
               (False, "pen holds 1 animal(s); no wild pig, cow, sheep or chicken near the pen", 1, 1)]
    monkeypatch.setattr(pen_herd, "tend_pen", lambda _c, _s, origin, size, gate, rec, now:
                        tended.append((origin, size, gate, now)) or outcome[len(tended) - 1])
    origin = animal_pen.origin_of(state)
    assert animal_pen.run_animal_pen(yard.client, state, now=2000.0) == outcome[0]
    assert tended == [(origin, animal_pen.SIZE, animal_pen.gate_cell(origin), 2000.0)]
    assert record["next_check"] == 2000.0 + pen_herd.TEND_SOON
    assert animal_pen.run_animal_pen(yard.client, state, now=3000.0) == outcome[1]
    assert record["next_check"] == 3000.0 + pen_herd.TEND_IDLE
    later = 1000.0 + 24 * 3600
    outcome.append(outcome[-1])
    ok, detail, before, after = animal_pen.run_animal_pen(yard.client, state, now=later)
    assert len(tended) == 3 and not ok and before == after == 1 and "no wild pig" in detail
    assert record["inspected_at"] == later


def test_a_finished_pen_is_offered_for_tending():
    pick = animal_pen.select_pen_opportunity(_state(**{animal_pen.KEY: {"finished": True, "origin": [90, 64, 99],
                                                                       "next_check": 0}}), _signals(), True)
    assert pick.reason == "tend the animal pen"


def test_every_observation_tells_the_hunts_where_the_pen_is(monkeypatch):
    from baritone_client.automator import adaptive_scheduler as adaptive
    from baritone_client.common import pen_guard

    monkeypatch.setattr(pen_guard, "_PENS", {})
    monkeypatch.setattr(adaptive, "collect_game_signals", lambda *_a: _signals())
    monkeypatch.setattr(adaptive.mutual_aid, "publish_requests", lambda *_a: None)
    client = SimpleNamespace()
    scheduler = adaptive.AdaptiveScheduler(client, SimpleNamespace(), _state(**{animal_pen.KEY: {"origin": [90, 64, 99]}}))
    scheduler.observe()
    assert pen_guard.pen_of(client) == ((90, 64, 99), animal_pen.SIZE)


# --- selection ---------------------------------------------------------------------

def _signals(**overrides):
    values = dict(observed=True, entities_observed=True, dimension="minecraft:overworld", health=20.0,
                  food=20, nearby_hostiles=0, world_time=1000)
    values.update(overrides)
    return GameSignals(**values)


def test_the_pen_is_offered_at_home_in_calm_weather():
    pick = animal_pen.select_pen_opportunity(_state(), _signals(), True)
    assert pick.kind is OpportunityKind.ANIMAL_PEN and pick.score == animal_pen.SCORE
    assert pick.location == HOUSE


@pytest.mark.parametrize("signals, ready, custom", [
    (_signals(dimension="minecraft:the_nether"), True, {}),
    (_signals(nearby_hostiles=1), True, {}),
    (_signals(health=8.0), True, {}),
    (_signals(), False, {}),
    (_signals(), True, {animal_pen.KEY: {"next_check": time.time() + 600, "site_rule": animal_pen.SITE_RULE}}),
    (_signals(), True, {animal_pen.KEY: {"next_check": time.time() + 600, "origin": [90, 64, 99]}}),
])
def test_the_pen_waits(signals, ready, custom):
    assert animal_pen.select_pen_opportunity(_state(**custom), signals, ready) is None


def test_the_scheduler_runs_a_pen_pass(monkeypatch):
    from baritone_client.automator import adaptive_scheduler as adaptive
    from baritone_client.automator.adaptive_scheduler import AdaptiveScheduler
    from baritone_client.automator.local_opportunity import LocalOpportunity

    calls = []
    monkeypatch.setattr(adaptive.animal_pen, "run_animal_pen",
                        lambda client, state: calls.append(state) or (True, "animal pen: 24/72 cells", 0, 24))
    state = _state()
    scheduler = AdaptiveScheduler(SimpleNamespace(), SimpleNamespace(), state)
    result = scheduler.run_local_opportunity(LocalOpportunity(OpportunityKind.ANIMAL_PEN, 100, "pen", location=HOUSE))
    assert calls == [state] and result.success and result.detail == "animal pen: 24/72 cells"
    assert house_upkeep._house_origin(state) == HOUSE


@pytest.mark.parametrize("finished", [True, False])
def test_tending_repairs_missing_fence_from_storage_before_leading(monkeypatch, finished):
    from baritone_client.automator import pen_herd

    yard, state = Yard(monkeypatch), _state()
    _build(yard, state)
    origin = animal_pen.origin_of(state)
    gap = (origin[0] + animal_pen.SIZE - 1, origin[1] + 1, origin[2] + 3)
    record = state.custom_data[animal_pen.KEY]
    record["finished"] = finished
    yard.blocks[gap] = AIR
    yard.pack["minecraft:oak_fence"] = 0
    yard.pack["minecraft:oak_planks"] = 0
    yard.home["minecraft:oak_fence"] = 1
    seen = []
    monkeypatch.setattr(pen_herd, "tend_pen", lambda *a: seen.append(yard.block(gap)) or (False, "empty", 0, 0))
    animal_pen.run_animal_pen(yard.client, state, now=90000)
    assert record["finished"]
    assert seen == ["minecraft:oak_fence"] and not yard.home["minecraft:oak_fence"]
    yard.blocks[gap] = "minecraft:chest"
    animal_pen.run_animal_pen(yard.client, state, now=180000)
    assert record["next_check"] == 180300
    assert len(seen) == 1 and yard.block(gap) == "minecraft:chest"


def test_repair_fetches_a_banked_fence_of_any_wood(monkeypatch):
    """A pack tidy banks every wood's fences, so repair must fetch them back, not only oak."""
    yard, state = Yard(monkeypatch), _state()
    yard.pack["minecraft:oak_fence"] = 0
    yard.home["minecraft:birch_fence"] = 2
    animal_pen._repair_stock(yard.client, state, 2)
    assert yard.pack["minecraft:birch_fence"] == 2 and not yard.home["minecraft:birch_fence"]
    assert ("minecraft:birch_fence", 2) in yard.withdrawals
    assert yard.withdrawals[-1][0] == "minecraft:birch_fence"  # stops once the pack has enough


def test_unverified_gate_blocks_tending_and_retries_in_five_minutes(monkeypatch):
    from baritone_client.automator import pen_herd

    yard, state = Yard(monkeypatch), _state()
    _build(yard, state)
    yard.gate_facing = "east"
    monkeypatch.setattr(pen_herd, "tend_pen", yard.refuse)
    ok, reason, _, _ = animal_pen.run_animal_pen(yard.client, state, now=90000)
    assert not ok and "gate" in reason
    assert state.custom_data[animal_pen.KEY]["next_check"] == 90300


@pytest.fixture
def finished_pen(monkeypatch):
    from baritone_client.automator import pen_herd

    yard, state = Yard(monkeypatch), _state()
    _build(yard, state)
    yard.walks.clear()
    monkeypatch.setattr(pen_herd, "tend_pen", yard.refuse)
    return yard, state, animal_pen.gate_cell(animal_pen.origin_of(state))


@pytest.mark.parametrize("issue", ["deep_floor", "several_holes", "missing_landing", "pit", "headroom",
                                   "unknown_gate", "gate_support", "unloaded", "incomplete", "missing_facing"])
def test_unsafe_pen_geometry_stops_before_moving(finished_pen, issue):
    yard, state, gate = finished_pen
    x, y, z = gate
    if issue == "deep_floor":
        for h in (y - 1, y - 2):
            yard.blocks[x, h, z + 2] = AIR
    elif issue == "several_holes":
        yard.blocks[x, y - 1, z + 2] = yard.blocks[x, y - 1, z + 3] = AIR
    elif issue == "missing_landing":
        yard.blocks[x, y - 1, z - 1] = AIR
    elif issue == "pit":
        for h in (y - 1, y - 2):
            yard.blocks[x, h, z - 2] = AIR
    elif issue == "headroom":
        yard.blocks[x, y + 1, z - 1] = COBBLE
    elif issue == "unknown_gate":
        yard.blocks[gate] = "minecraft:chest"
    elif issue == "missing_facing":
        yard.gate_facing = None
    elif issue == "gate_support":
        yard.blocks[x, y - 1, z] = AIR
    else:
        def dispatch(route, params):
            row = yard.dispatch(route, params)
            if issue == "unloaded" and route == "get_block":
                row["loaded"] = False
            if issue == "incomplete" and route == "find_blocks":
                row["complete"] = False
            return row

        yard.client.transport.dispatch = dispatch
    before = yard.blocks.copy()
    ok, detail, *_ = animal_pen.run_animal_pen(yard.client, state, now=7000)
    assert not ok and "deferred" in detail
    assert yard.blocks == before and not yard.walks and not yard.dug


@pytest.mark.parametrize("issue", ["intact", "missing_corner", "missing_stair", "wrong_orientation"])
def test_return_to_fenced_street_above_pen(monkeypatch, finished_pen, issue):
    from baritone_client.automator import pen_herd

    yard, state, (x, y, z) = finished_pen
    state.custom_data["structures"]["starter_house"]["origin"][1] += 2
    yard.stood = (x - 1, y + 2, z - 6)
    for offset in (2, 3):
        step = (x, y + offset - 2, z - offset)
        yard.blocks[step] = "minecraft:polished_andesite_stairs"
        yard.blocks[step[0], step[1] - 1, step[2]] = COBBLE
        yard.states[step] = dict(half="bottom", facing="north", shape="straight")
    yard.blocks[x, y + 1, z - 4] = POLISHED
    yard.blocks[x - 3, y + 1, z + 7] = POLISHED
    if issue != "missing_corner":
        yard.blocks[x - 3, y + 2, z + 7] = FENCE
    if issue == "missing_stair":
        yard.blocks[x, y, z - 2] = AIR
    elif issue == "wrong_orientation":
        yard.states[step]["facing"] = "south"
    if issue == "intact":
        monkeypatch.setattr(pen_herd, "tend_pen", lambda *a: (True, "tended", 0, 1))
    ok, detail, *_ = animal_pen.run_animal_pen(yard.client, state, now=7000)
    assert ok is (issue == "intact")
    assert bool(yard.walks) is ok
    if ok:
        assert yard.walks == [(x, y + 2, z - 4), (x, y, z - 1)]
    if issue == "missing_corner":
        assert "open elevated pen rim" in detail


@pytest.mark.parametrize("repair", ["gate", "floor"])
@pytest.mark.parametrize("clear", [False, True])
def test_single_repair_requires_clear_support_and_never_digs(monkeypatch, finished_pen, repair, clear):
    yard, state, gate = finished_pen
    x, y, z = gate
    point = gate if repair == "gate" else (x, y - 1, z + 1)
    yard.blocks[point] = AIR
    before = yard.blocks.copy()
    monkeypatch.setattr(pen_repair, "_clear", lambda *a: clear)
    ok, detail, *_ = animal_pen.run_animal_pen(yard.client, state, now=7000)
    assert ok is clear and yard.walks == [(x, y, z - 1)] and not yard.dug
    if clear:
        assert yard.blocks[point] == (GATE if repair == "gate" else COBBLE)
        assert repair in detail
    else:
        assert yard.blocks == before


def test_new_hole_during_approach_prevents_tending(monkeypatch, finished_pen):
    yard, state, (x, y, z) = finished_pen

    def move(_c, *point, **kwargs):
        yard.blocks[x, y - 1, z + 1] = AIR
        return yard._walk(point)

    monkeypatch.setattr(navigation, "goto", move)
    ok, detail, *_ = animal_pen.run_animal_pen(yard.client, state, now=7000)
    assert not ok and "changed during approach" in detail


def test_descent_stops_on_shortcut_or_under_deck_start(monkeypatch, finished_pen):
    yard, _, _ = finished_pen
    steps = (((3, 64, 5), False), ((3, 65, 4), True), ((3, 65, 3), False))
    yard.stood = (0, 65, 3)

    def walk(_client, *cell, route_guard, **kwargs):
        def accepts(x, y, z):
            return route_guard(dict(dimension="minecraft:overworld", block_position=dict(x=x, y=y, z=z)))

        assert accepts(*yard.stood) and accepts(*cell)
        if cell == (3, 65, 3):
            assert not accepts(0, 64, 3)
            return yard._walk(cell)
        assert accepts(3, 64, 4) and accepts(3, 65, 4)
        return accepts(4, 64, 4)

    monkeypatch.setattr(navigation, "goto", walk)
    with pytest.raises(ValueError, match="could not verify"):
        pen_repair._approach(yard.client, steps)
    assert yard.walks == [(3, 65, 3)]
    yard.stood = (2, 64, 5)
    with pytest.raises(ValueError, match="below street"):
        pen_repair._approach(yard.client, steps)
    assert yard.walks == [(3, 65, 3)]


def test_replacement_gate_must_have_verified_facing(monkeypatch, finished_pen):
    yard, state, gate = finished_pen
    yard.blocks[gate] = AIR
    monkeypatch.setattr(pen_repair, "_clear", lambda *a: True)

    def dispatch(route, params):
        result = yard.dispatch(route, params)
        if route == "place_block":
            yard.gate_facing = None
        return result

    yard.client.transport.dispatch = dispatch
    ok, detail, *_ = animal_pen.run_animal_pen(yard.client, state, now=7000)
    assert not ok and "repair unverified" in detail
