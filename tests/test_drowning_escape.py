"""A drowning bot must break the ceiling it is trapped under.

dragon-a 2026-09-02: 38 drownings and 53 supervisor restarts on a peaceful
world where only ONE death was a mob. The reflex fired correctly every time
and then failed the same way:

    SURVIVAL: head underwater for 3 supervision ticks; surfacing to avoid drowning
    SURVIVAL: starting upward Y-level ascent to y=62
    SURVIVAL: loaded-column ascent made no vertical progress; falling back to #surface
    SURVIVAL: surface route moved downward; aborting it
    [repeat until dead]

Two defects stacked. `reach_breathing_air` defaults require_stable_support to
False and the drowning path never overrides it, so the obstruction clearer was
skipped exactly when drowning -- the bot routed upward into a ceiling and waited
for air it could not reach. And the clearer hard-required a pickaxe, which a bot
that just drowned and respawned naked does not have, even though what sits above
a submerged bot near shore is usually dirt, sand or gravel.
"""

from __future__ import annotations

import inspect
from types import SimpleNamespace

import pytest

from baritone_client.common import surface_recovery
from baritone_client.common.automation_utils import HAND_BREAKABLE_BLOCKS


def test_the_ceiling_is_cleared_even_when_footing_is_not_required():
    """Drowning is the case that skipped the clearing."""
    source = inspect.getsource(surface_recovery._start_loaded_column_ascent)

    assert "cleared = _clear_reachable_ascent_obstructions(" in source
    # The old form gated the clearing itself on require_stable_support.
    assert "if require_stable_support and not _clear_reachable" not in source
    # Aborting still only happens when stable footing was actually asked for.
    assert "if require_stable_support and not cleared:" in source


def test_a_naked_bot_can_still_dig_out_of_soft_ground():
    source = inspect.getsource(surface_recovery._clear_reachable_ascent_obstructions)

    assert "HAND_BREAKABLE_BLOCKS" in source
    # A missing pickaxe must no longer be an unconditional refusal.
    assert "for pickaxe in (" in source
    assert "and not all(name in HAND_BREAKABLE_BLOCKS" in source


def test_the_hand_breakable_set_covers_what_sits_over_drowned_bots():
    """Shoreline and riverbed cover, specifically."""
    for block in ("dirt", "sand", "gravel", "clay", "grass_block", "mud"):
        assert block in HAND_BREAKABLE_BLOCKS, block

    # Stone-family blocks genuinely need a pickaxe; claiming otherwise would
    # send a naked bot swinging at a block it cannot break while it suffocates.
    for block in ("stone", "deepslate", "obsidian", "andesite", "cobblestone"):
        assert block not in HAND_BREAKABLE_BLOCKS, block

    # Never claim the unbreakables.
    assert HAND_BREAKABLE_BLOCKS.isdisjoint(
        surface_recovery._UNBREAKABLE_EGRESS_BLOCKS
    )


def test_unbreakable_ceilings_still_refuse_rather_than_swing_forever():
    source = inspect.getsource(surface_recovery._clear_reachable_ascent_obstructions)
    assert "_UNBREAKABLE_EGRESS_BLOCKS" in source
    assert "return False" in source


class Lake:
    """Open water up to y=62; every bridge call takes 0.12 s, as it does live.

    Without a movement goal the bot sinks. ``#surface`` does nothing on a lake
    at sea level: Baritone looks for a block above, and there is only air.
    Nor does a climb to a level above the water: there is no footing there.
    Breath lasts 15 s; after that 8 health, what the live bot had, lasts 4 s.
    """

    SHORE = {(x, z): 62 for x in (20, 21) for z in range(-9, 10)}

    def __init__(self, depth, bed=58, shore=SHORE, half=15, roof=None):
        self.now, self.x, self.y, self.goal, self.first_move = 0.0, 0.0, 62.0 - depth, None, None
        self.bed, self.roof, self.breath, self.commands = bed, roof, 15.0, []
        self.ground = {(x, z): bed for x in range(-half, half + 1) for z in range(-half, half + 1)}
        self.ground.update(shore)

    def advance(self, seconds):
        while seconds > 1e-9:
            step = min(0.05, seconds)
            seconds -= step
            self.now += step
            top = 62.0 if self.roof is None else self.roof - 2.0
            if self.goal == "shore":
                self.x = min(20.0, self.x + 3 * step)
            if self.goal is None:
                self.y = max(self.bed + 1.0, self.y - 0.6 * step)
            else:
                self.y = 63.0 if self.x >= 20 else min(top, self.y + 2 * step)
                if self.goal == "up" and self.y >= 62:
                    self.goal = None  # Baritone drops a goal on arrival
            self.breath = 15.0 if self.y >= 61.5 else self.breath - step
            assert self.breath > -4, f"drowned after {self.now:.1f} s"

    def block(self, x, y, z):
        if self.roof is not None and self.roof <= y <= 80:
            return "minecraft:stone"
        if y <= self.ground.get((x, z), self.bed):
            return "minecraft:sand"
        return "minecraft:water" if y <= 62 else "minecraft:air"

    def dispatch(self, route, payload, timeout=None):
        self.advance(0.12)
        self.commands.append(route)
        if route == "get_state":
            return {"health": 20.0, "is_pathing": self.goal is not None, "eyes_in_water": self.y < 61.5,
                    "block_position": {"x": int(self.x), "y": int(self.y), "z": 0}}
        if route == "get_block":
            return {"id": self.block(payload["x"], payload["y"], payload["z"])}
        if route == "find_blocks":
            return {"found": [{"x": x, "y": y, "z": z} for (x, z), y in self.ground.items()]}
        if route in ("goal", "goto"):
            self.goal = "up" if route == "goal" else "shore"
            if route == "goal" and payload["value"] > 62 and payload["value"] - self.y < 5:
                self.goal = None
            if self.goal:
                self.first_move = self.first_move or self.now
        elif route == "cancel":
            self.goal = None
        return {}

    def rescue(self, timeout=12.0, **options):
        return surface_recovery.reach_breathing_air(
            SimpleNamespace(transport=self), timeout=timeout, ensure_alive=lambda *_a: None,
            sleep=self.advance, clock=lambda: self.now, **options)


@pytest.mark.parametrize("depth,bed", [(1, 58), (3, 58), (6, 50), (8, 50), (12, 45), (16, 42)])
def test_a_sinking_bot_swims_up_before_it_runs_out_of_breath(depth, bed):
    # Live A1 2026-12-30, twice: "surfacing to avoid drowning", then no movement
    # command for the 25 s it took to sink and drown.
    lake = Lake(depth, bed=bed)
    assert lake.rescue() or lake.rescue()  # each supervision tick calls it again
    assert lake.first_move < 5.0 and lake.y >= 61.5


@pytest.mark.parametrize("options", [
    dict(timeout=12.0), dict(timeout=30.0, require_stable_support=True),
    dict(timeout=45.0, require_stable_support=True),
])
@pytest.mark.parametrize("depth,bed", [(0, 59), (2, 59), (3, 58), (5, 56)])
def test_a_wide_shallow_lake_without_a_shore_is_survived(options, depth, bed):
    # Hundreds of bed columns once used up the whole timeout, at a read each.
    lake = Lake(depth, bed=bed, shore={}, half=30)
    while lake.now < 120:
        lake.rescue(**options)
    assert lake.first_move is not None and lake.first_move < 7.0


def test_a_nearby_shore_is_reached_from_deep_water():
    lake = Lake(10, bed=48)
    while lake.x < 20 and lake.now < 40:
        lake.rescue()
    assert lake.x >= 20


def test_a_bot_under_a_roof_looks_for_a_shore_at_once():
    lake = Lake(2, roof=62)
    assert lake.rescue(timeout=20.0)
    assert lake.x >= 20


def test_the_shore_search_stops_at_its_deadline():
    lake = Lake(3, shore={}, half=30)
    candidates = surface_recovery._loaded_dry_shore_candidates(
        SimpleNamespace(transport=lake), (0, 59, 0), deadline=1.0, clock=lambda: lake.now)
    assert candidates == [] and lake.now <= 1.3


@pytest.mark.parametrize("depth", [1, 2, 4, 7])
def test_a_caller_that_needs_footing_still_breathes_first(depth):
    lake = Lake(depth, bed=54)
    while lake.x < 20 and lake.now < 60:
        lake.rescue(timeout=30.0, require_stable_support=True)
    assert lake.x >= 20 and lake.first_move < 5.0


def test_a_search_from_the_bed_does_not_use_up_the_one_made_afloat():
    # On a sloping bed every higher wet column ranks as land from below.
    slope = {(x, z): 58 + min(3, (abs(x) + abs(z)) // 5) for x in range(-15, 16) for z in range(-15, 16)}
    lake = Lake(3, shore={**slope, **Lake.SHORE})
    real, lake.dispatch = lake.dispatch, None
    failures = iter([True] * 2)

    def flaky(route, payload, timeout=None):
        if route == "get_block" and lake.first_move is None and next(failures, False):
            raise RuntimeError("bridge read failed")
        return real(route, payload)

    lake.dispatch = flaky
    while lake.x < 20 and lake.now < 40:
        lake.rescue(timeout=30.0, require_stable_support=True)
    assert lake.x >= 20


@pytest.mark.parametrize("options", [
    dict(timeout=12.0), dict(timeout=30.0, require_stable_support=True),
    dict(timeout=45.0, require_stable_support=True),
])
def test_a_low_air_gap_keeps_the_bot_alive(options):
    # One block of air under solid rock: there is no two-high space to look for.
    lake = Lake(3, shore={}, half=30)
    open_water = lake.block
    lake.block = lambda x, y, z: "minecraft:stone" if 64 <= y <= 110 else open_water(x, y, z)
    while lake.now < 90:
        lake.rescue(**options)


def test_a_short_read_outage_does_not_end_the_climbing():
    lake = Lake(6, bed=50)
    working = lake.dispatch

    def outage(route, payload, timeout=None):
        if route in ("get_block", "find_blocks") and 0.9 < lake.now < 2.5:
            lake.advance(0.12)
            raise RuntimeError("bridge read failed")
        return working(route, payload)

    lake.dispatch = outage
    while lake.first_move is None:
        lake.rescue(timeout=30.0, require_stable_support=True)
    assert lake.first_move < 12.0


@pytest.mark.parametrize("depth", [2, 3, 6])
@pytest.mark.parametrize("half", [0, 3])
def test_a_walled_pool_gets_footing_after_the_shore_search_fails(depth, half):
    # Only the two-high level leads out here, by cutting a ledge in the bank.
    lake = Lake(depth, bed=61 - depth, shore={}, half=half)
    lake.ground.update({(x, 8): 58 for x in range(-6, 7)})  # wet columns that lead nowhere
    real, open_water, ledge = lake.dispatch, lake.block, []

    def pool(route, payload, timeout=None):
        if route == "goal" and payload["value"] > 62 and lake.y >= 61.5:
            ledge.append(lake.now)
        elif route in ("goal", "goto", "cancel"):
            ledge.clear()
        elif route == "get_state" and ledge and lake.now - ledge[0] > 1.0:
            lake.y, lake.goal, lake.roof = 63.0, "ledge", 65  # out of the water
        answer = real(route, payload)
        if ledge and route == "goal":
            lake.goal = "ledge"
        return answer

    lake.dispatch = pool
    lake.block = lambda x, y, z: "minecraft:stone" if lake.y >= 63 and y == 62 else open_water(x, y, z)
    assert lake.rescue(timeout=45.0, require_stable_support=True)
    assert lake.y >= 63 and lake.now < 30


def test_a_dropped_route_to_shore_is_tried_again_in_the_same_call():
    lake = Lake(3)
    real, dropped = lake.dispatch, []

    def slow_planner(route, payload, timeout=None):
        answer = real(route, payload)
        if route == "goto" and len(dropped) < 2:
            dropped.append(lake.now)
            lake.goal = None
        return answer

    lake.dispatch = slow_planner
    lake.rescue(timeout=45.0, require_stable_support=True)
    assert len(dropped) == 2 and lake.x >= 20 and lake.now < 45
