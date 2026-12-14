"""Re-clad the plank starter house in stone, a verified batch at a time."""

from types import SimpleNamespace
import time

import pytest

from baritone_client.automator import base_lighting, house_upkeep, stone_house
from baritone_client.automator.adaptive_scheduler import GameSignals
from baritone_client.common import (
    base, build_safety, harness_ops, home_respawn, house_clearing, inventory, navigation,
    storage_catalog,
)


@pytest.fixture(autouse=True)
def _wall_finished(monkeypatch):
    """These cases cover work offered once the base wall is finished."""
    monkeypatch.setattr("baritone_client.automator.base_wall.wall_due", lambda *_a, **_k: False)


ORIGIN = (100, 64, 100)  # placeholder house origin
PLANK, COBBLE = "minecraft:oak_planks", "minecraft:cobblestone"
ANDESITE, GRANITE, DIORITE = "minecraft:andesite", "minecraft:granite", "minecraft:diorite"
P_ANDESITE, P_GRANITE = "minecraft:polished_andesite", "minecraft:polished_granite"
#: The live A1 pack of 2026-12-10, trimmed to the stone and planks.
A1_STONE = {ANDESITE: 106, GRANITE: 11, COBBLE: 145, PLANK: 2}


def _state(repaired=True, **custom):
    house = {"origin": list(ORIGIN)}
    if repaired:
        house.update(repaired=True, structure_checked_at=time.time())
    return SimpleNamespace(custom_data={"structures": {"starter_house": house},
                                        "base_location": list(ORIGIN), **custom})


class World:
    """A plank house, the pack, and every helper the re-clad touches."""

    def __init__(self, pack):
        self.pack = dict(pack)
        self.blocks = {}
        for x, y, z, role in base._good_house_plan(*ORIGIN):
            self.blocks[(x, y, z)] = COBBLE if role == "floor" else PLANK
        self.fail_stone, self.fail_patch, self.withdrawn = set(), set(), []
        self.margin = True
        self.banked = True  # home chests hold more stone
        self.guard = []

    def dispatch(self, route, payload=None, **_kwargs):
        payload = payload or {}
        if route == "get_block":
            return {"id": self.blocks.get((payload["x"], payload["y"], payload["z"]), "minecraft:air")}
        if route == "get_state":
            return {"position": {"x": 103.5, "y": 65.0, "z": 103.5}, "health": 20, "food_level": 20}
        if route == "chat":
            self.guard.append(payload["message"])
        return {}

    def take(self, item):
        if self.pack.get(item, 0) <= 0:
            return False
        self.pack[item] -= 1
        return True

    def place(self, _client, x, y, z, item):
        cell = (x, y, z)
        failing = self.fail_patch if item == PLANK else self.fail_stone
        if cell in failing or not self.take(item):
            return False
        self.blocks[cell] = item
        return True

    def break_block(self, _client, x, y, z, current=None):
        cell = (x, y, z)
        if self.blocks.get(cell) == PLANK:
            self.pack[PLANK] = self.pack.get(PLANK, 0) + 1  # the drop is picked up
        self.blocks[cell] = "minecraft:air"
        return True

    def craft_grid(self, _client, result, placements, crafts=1, output_per_recipe=1):
        raw = placements[0][0]
        made = min(crafts, self.pack.get(raw, 0) // 4)
        self.pack[raw] = self.pack.get(raw, 0) - 4 * made
        self.pack[result] = self.pack.get(result, 0) + output_per_recipe * made
        return made > 0

    def withdraw(self, _client, _state, item, wanted, **_kwargs):
        self.withdrawn.append((item, wanted))
        if self.banked:
            self.pack[item] = max(self.pack.get(item, 0), wanted)


@pytest.fixture
def world(monkeypatch):
    def build(pack=A1_STONE):
        w = World(pack)
        w.client = SimpleNamespace(transport=SimpleNamespace(dispatch=w.dispatch))
        monkeypatch.setattr(navigation, "goto", lambda *_a, **_k: True)
        monkeypatch.setattr(harness_ops, "move_near", lambda *_a, **_k: True)
        monkeypatch.setattr(house_clearing, "break_house_block", w.break_block)
        monkeypatch.setattr(base, "robust_place", w.place)
        monkeypatch.setattr(base, "first_available_item",
                            lambda _c, items: next((i for i in items if w.pack.get(i, 0) > 0), None))
        monkeypatch.setattr(inventory, "get_inventory", lambda _c: dict(w.pack))
        monkeypatch.setattr(build_safety, "has_build_survival_margin", lambda _c: w.margin)
        monkeypatch.setattr(home_respawn, "withdraw_from_home_containers", w.withdraw)
        monkeypatch.setattr("baritone_client.automator.refined_stone.home_counts",
                            lambda _: {"minecraft:polished_deepslate": 64} if w.banked else {})
        monkeypatch.setattr(harness_ops, "ensure_crafting_table_open", lambda *_a, **_k: True)
        monkeypatch.setattr(harness_ops, "craft_recipe_manual", w.craft_grid)
        return w
    return build


def _stone_cells(w):
    return [cell for cell in stone_house.shell_targets(*ORIGIN)
            if w.blocks[cell] in house_clearing.STONE_SHELL_BLOCKS]


# --- the batch ----------------------------------------------------------------

def test_a1_replay_first_pass_swaps_a_batch_of_planks_for_polished_andesite(world):
    w, state = world(), _state()
    success, detail, before, after = stone_house.run_stone_reclad(w.client, state, ORIGIN, now=1000.0)
    assert (success, before, after) == (True, 0, stone_house.BATCH)
    assert _stone_cells(w) == stone_house.shell_targets(*ORIGIN)[:stone_house.BATCH]  # bottom course first
    assert {w.blocks[cell] for cell in _stone_cells(w)} == {P_ANDESITE}  # refined from the carried andesite
    assert w.pack[ANDESITE] == 106 - stone_house.BATCH
    assert w.pack[COBBLE] == 145 and w.pack[PLANK] == 2 + stone_house.BATCH
    assert state.custom_data["stone_house"]["planks_left"] == stone_house.SHELL_BLOCKS - stone_house.BATCH
    assert w.guard == ["#set allowBreak false", "#set allowBreak true"]
    assert "107 plank block(s) left" in detail


def test_only_polished_stone_is_laid_and_cobblestone_is_never_spent(world):
    w = world({GRANITE: 8, COBBLE: 70})
    w.banked = False
    success, detail, _before, after = stone_house.run_stone_reclad(w.client, _state(), ORIGIN, now=1000.0)
    placed = [w.blocks[cell] for cell in _stone_cells(w)]
    assert placed == [P_GRANITE] * 8 and after == 8
    assert w.pack[COBBLE] == 70
    assert success and "out of spare stone" in detail


def test_a_short_pack_fetches_polished_stone_banked_at_home_first(world):
    w = world({COBBLE: 64})
    success, *_ = stone_house.run_stone_reclad(w.client, _state(), ORIGIN, now=1000.0)
    assert w.withdrawn[0] == ("minecraft:polished_deepslate", stone_house.BATCH)
    assert success and len(_stone_cells(w)) == stone_house.BATCH


def test_a_failed_swap_stops_the_batch_and_puts_the_plank_back(world):
    w, state = world(), _state()
    third = stone_house.shell_targets(*ORIGIN)[2]
    w.fail_stone.add(third)
    success, detail, _before, after = stone_house.run_stone_reclad(w.client, state, ORIGIN, now=1000.0)
    assert success and after == 2 and w.blocks[third] == PLANK
    assert "could not swap" in detail and "hole" not in detail
    assert state.custom_data["structures"]["starter_house"]["repaired"] is True


def test_a_hole_that_cannot_be_patched_hands_the_wall_to_house_repair(world):
    w, state = world(), _state()
    first = stone_house.shell_targets(*ORIGIN)[0]
    w.fail_stone.add(first)
    w.fail_patch.add(first)
    success, detail, *_ = stone_house.run_stone_reclad(w.client, state, ORIGIN, now=1000.0)
    assert not success and "a hole is left for house repair" in detail
    assert "repaired" not in state.custom_data["structures"]["starter_house"]
    assert state.custom_data["stone_house"]["next_attempt"] == 1000.0 + stone_house.FAIL_RETRY_SECONDS
    assert not stone_house.reclad_wanted(state, now=2000.0)


def test_no_swap_below_the_construction_margin(world):
    w = world()
    w.margin = False
    success, detail, *_ = stone_house.run_stone_reclad(w.client, _state(), ORIGIN, now=1000.0)
    assert not success and _stone_cells(w) == [] and "construction margin" in detail


def test_an_all_stone_house_is_done_and_rechecked_hours_later(world):
    w, state = world(), _state()
    for cell in stone_house.shell_targets(*ORIGIN):
        w.blocks[cell] = DIORITE
    success, detail, before, after = stone_house.run_stone_reclad(w.client, state, ORIGIN, now=1000.0)
    assert not success and before == after == stone_house.SHELL_BLOCKS and "already stone" in detail
    assert not stone_house.reclad_wanted(state, now=1000.0 + 3600)
    assert stone_house.reclad_wanted(state, now=1000.0 + stone_house.DONE_RECHECK_SECONDS + 1)


def test_chests_door_and_other_furnishings_in_the_shell_are_never_touched(world):
    w = world()
    chest = stone_house.shell_targets(*ORIGIN)[0]
    w.blocks[chest] = "minecraft:chest"
    stone_house.run_stone_reclad(w.client, _state(), ORIGIN, now=1000.0)
    assert w.blocks[chest] == "minecraft:chest"


# --- choosing a pass ----------------------------------------------------------

def _signals(**overrides):
    values = dict(observed=True, entities_observed=True, dimension="minecraft:overworld",
                  health=20.0, food=20, world_time=1000, position=(103, 65, 103),
                  inventory=dict(A1_STONE), adult_animals={})
    values.update(overrides)
    return GameSignals(**values)


@pytest.fixture
def quiet_base(monkeypatch):
    monkeypatch.setattr(base_lighting, "lighting_due", lambda *_a, **_k: False)
    monkeypatch.setattr(stone_house, "home_stone", lambda *_a: 790)


def _offer(state, signals):
    return house_upkeep.select_house_upkeep_opportunity(state, signals, cooldown_ready=True)


def test_a1_replay_a_standing_house_with_stone_at_home_offers_the_reclad(quiet_base):
    offered = _offer(_state(), _signals())
    assert offered.score == stone_house.SCORE and "re-clad in stone" in offered.reason


def test_carried_stone_alone_is_not_enough_for_a_whole_house(monkeypatch):
    monkeypatch.setattr(base_lighting, "lighting_due", lambda *_a, **_k: False)
    # 198 spare carried < 2 x 119: the upgrade waits for more stone.
    assert _offer(_state(), _signals()) is None
    later = _state(stone_house={"planks_left": 40})
    assert _offer(later, _signals()).score == stone_house.SCORE


@pytest.mark.parametrize("change", [
    {"world_time": 13000}, {"world_time": 24000 * 5 + 11500},
    {"position": (300, 65, 100)}, {"dimension": "minecraft:the_nether"},
    {"nearby_hostiles": 1}, {"health": 10.0},
])
def test_no_reclad_at_night_away_from_home_or_unsafe(quiet_base, change):
    assert _offer(_state(), _signals(**change)) is None


def test_repair_and_lighting_come_before_stone(quiet_base, monkeypatch):
    assert _offer(_state(repaired=False), _signals()).score == 110
    monkeypatch.setattr(base_lighting, "lighting_due", lambda *_a, **_k: True)
    assert "dark spots" in _offer(_state(), _signals()).reason


def test_a_backed_off_reclad_is_not_offered(quiet_base):
    state = _state(stone_house={"next_attempt": 9e18})
    assert _offer(state, _signals()) is None


def test_the_upkeep_pass_runs_the_reclad_when_no_lighting_is_due(monkeypatch):
    monkeypatch.setattr(base_lighting, "lighting_due", lambda *_a, **_k: False)
    monkeypatch.setattr(stone_house, "run_stone_reclad",
                        lambda _client, _state, origin: (True, f"re-clad at {origin}", 0, 12))
    result = house_upkeep.run_house_upkeep(SimpleNamespace(), _state())
    assert result == (True, f"re-clad at {ORIGIN}", 0, 12)


def test_the_upkeep_pass_lights_first_when_lighting_is_due(monkeypatch):
    monkeypatch.setattr(base_lighting, "lighting_due", lambda *_a, **_k: True)
    monkeypatch.setattr(base_lighting, "light_base", lambda *_a: (2, 0, "lit 2"))
    monkeypatch.setattr(stone_house, "run_stone_reclad", lambda *_a: pytest.fail("re-clad ran"))
    assert house_upkeep.run_house_upkeep(SimpleNamespace(), _state())[:2] == (True, "lit 2")


def test_home_stone_counts_only_home_containers(monkeypatch, tmp_path):
    rows = {ANDESITE: [{"dimension": "minecraft:overworld", "x": 102, "y": 64, "z": 98, "count": 168},
                       {"dimension": "minecraft:overworld", "x": 400, "y": 64, "z": 100, "count": 64}],
            DIORITE: [{"dimension": "minecraft:the_nether", "x": 100, "y": 64, "z": 100, "count": 64},
                      {"dimension": "minecraft:overworld", "x": 99, "y": 66, "z": 101, "count": 188}]}
    monkeypatch.setattr(storage_catalog, "catalog_for", lambda *_a: SimpleNamespace(
        find_item=lambda item: rows.get(item, [])))
    state = SimpleNamespace(custom_data={}, checkpoint_dir=str(tmp_path))
    assert stone_house.home_stone(state, ORIGIN) == 168 + 188
    assert stone_house.home_stone(SimpleNamespace(custom_data={}), ORIGIN) == 0  # no run directory
