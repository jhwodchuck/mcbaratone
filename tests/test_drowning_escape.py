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
    """Open water up to y=62 with a far shore; every bridge call takes 0.1 s.

    Without a movement goal the bot sinks, as it does live.
    """

    def __init__(self, depth):
        self.now, self.y, self.x, self.goal, self.first_move = 0.0, 62.0 - depth, 0.0, None, None
        self.reads = 0
        bed = [(x, 58, z) for x in range(-14, 15) for z in range(-14, 15)]
        self.ground = {(x, z): y for x, y, z in bed} | {(x, z): 62 for x in (20, 21) for z in range(-9, 10)}

    def advance(self, seconds):
        self.now += seconds
        if self.goal == "up":
            self.y = min(62.0, self.y + seconds)
        elif self.goal == "shore":
            self.x = min(20.0, self.x + 4 * seconds)
            self.y = 63.0 if self.x >= 20 else min(62.0, self.y + seconds)
        else:
            self.y = max(59.0, self.y - 0.6 * seconds)

    def dispatch(self, route, payload, timeout=None):
        self.advance(0.1)
        if route == "get_state":
            return {"health": 20.0, "is_pathing": self.goal is not None,
                    "eyes_in_water": self.y < 61.5,
                    "block_position": {"x": int(self.x), "y": int(self.y), "z": 0}}
        if route == "get_block":
            self.reads += 1
            top = self.ground.get((payload["x"], payload["z"]), 58)
            if payload["y"] <= top:
                return {"id": "minecraft:sand"}
            return {"id": "minecraft:water" if payload["y"] <= 62 else "minecraft:air"}
        if route == "find_blocks":
            return {"found": [{"x": x, "y": y, "z": z} for (x, z), y in self.ground.items()]}
        if route in ("goal", "goto"):
            self.goal = "up" if route == "goal" else "shore"
            self.first_move = self.first_move or self.now
        elif route == "cancel":
            self.goal = None
        return {}


@pytest.mark.parametrize("depth", [0, 1, 3])
def test_a_sinking_bot_moves_before_it_runs_out_of_breath(depth):
    # Live A1 2026-12-30, twice: "surfacing to avoid drowning", then no movement
    # command for the 25 s it took to sink and drown.
    lake = Lake(depth)
    assert surface_recovery.reach_breathing_air(
        SimpleNamespace(transport=lake), timeout=12.0, ensure_alive=lambda *_a: None,
        sleep=lake.advance, clock=lambda: lake.now,
    )
    assert lake.first_move < 4.0 and lake.now <= 13.0


def test_the_shore_search_stops_at_its_deadline():
    lake = Lake(3)
    lake.ground = {key: y for key, y in lake.ground.items() if y == 58}
    assert surface_recovery._loaded_dry_shore_candidates(
        SimpleNamespace(transport=lake), (0, 59, 0), deadline=2.0, clock=lambda: lake.now) == []
    assert lake.now <= 2.3
