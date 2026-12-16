"""Farm earthwork must never issue overlapping builder and manual mining actions."""

import pytest

from baritone_client.automator import blueprint, farm_dig, farm_plot, storehouse
from baritone_client.common import resources

CELL = (0, 64, 0)
STONE = "minecraft:stone"
AIR = "minecraft:air"


class World:
    def __init__(self):
        self.transport = self
        self.here = (2, 65, 0)
        self.blocks = {}
        self.calls = []
        self.tool = "minecraft:stone_pickaxe"
        self.ack = True
        self.breaks = True
        self.moves = False

    def dispatch(self, route, packet):
        self.calls.append((route, packet))
        if route == "get_block":
            pos = tuple(packet[k] for k in "xyz")
            return {"id": self.blocks.get(pos, STONE if pos[1] <= 64 else AIR)}
        if route == "get_state":
            return dict(block_position=dict(zip("xyz", self.here)), dimension="minecraft:overworld",
                        game_mode="survival", health=20, food_level=20, is_dead=False, on_fire=False,
                        is_on_ground=True, is_pathing=False, path_calculating=False, eyes_in_water=False)
        if route == "get_inventory":
            return dict(snapshot_valid=True, selected_slot=0,
                        inventory=[dict(slot=0, id=self.tool, count=1, max_damage=131, damage=10)])
        if route == "dig_block":
            if self.moves:
                self.here = (2, 65, 0)
            if self.breaks:
                self.blocks[CELL] = AIR
            return dict(packet, started=self.ack)
        if route == "cancel":
            return {"cancelled": True}
        if route == "chat":
            return {}
        pytest.fail(f"unexpected {route}")

    def count(self, key):
        return sum(route == key for route, _ in self.calls)


@pytest.fixture
def world(monkeypatch):
    fake = World()

    def goto(client, *spot, **kw):
        assert spot != CELL and kw["radius"] == 0
        client.here = spot
        return True

    monkeypatch.setattr(storehouse, "_get_in_reach", lambda *_: True)
    monkeypatch.setattr(farm_dig, "goto", goto)
    monkeypatch.setattr(farm_dig.time, "sleep", lambda _: None)
    monkeypatch.setattr(resources, "equip_best_pickaxe", lambda *a, **kw: True)
    return fake


def lay(world):
    return blueprint.lay(world, None, farm_plot.PLOT, [(CELL, "dig", "")], set())


def test_manual_farm_cut_selects_one_dry_stand_and_observes_air(world):
    assert lay(world) == (1, "")
    assert world.here == (1, 65, 0)
    assert world.count("dig_block") == 1 and world.count("get_inventory") == 1
    assert world.blocks[CELL] == AIR
    assert world.calls[-1] == ("chat", {"message": "#set allowBreak true"})


@pytest.mark.parametrize("cell,block", [
    ((0, 65, 0), STONE), ((0, 63, 0), AIR), ((1, 64, 0), "minecraft:lava"),
    ((0, 63, 0), "minecraft:void_air"), ((0, 65, 0), "minecraft:gravel"),
])
def test_unsafe_cut_is_rejected_before_dig(world, cell, block):
    world.blocks[cell] = block
    assert lay(world)[0] == 0
    assert not world.count("dig_block")


def test_no_bare_hand_fallback(world):
    world.tool = "minecraft:stick"
    assert lay(world)[0] == 0 and not world.count("dig_block")


@pytest.mark.parametrize("field,value", [("moves", True), ("ack", False), ("breaks", False)])
def test_ambiguous_dig_cancels_once_before_batch_cleanup_without_retry(world, field, value):
    setattr(world, field, value)
    assert lay(world)[0] == 0
    assert world.count("dig_block") == 1 and world.count("cancel") == 2


def test_changed_target_after_equip_never_dug(monkeypatch, world):
    def replace_target(*a, **kw):
        world.blocks[CELL] = "minecraft:chest"
        return True

    monkeypatch.setattr(resources, "equip_best_pickaxe", replace_target)
    assert lay(world)[0] == 0 and not world.count("dig_block")


def test_cancel_timeout_cannot_hide_survival_interruption(world, monkeypatch):
    original = world.dispatch

    def dispatch(route, packet):
        if route == "dig_block":
            raise farm_dig.PlayerDeathDetected("interrupted")
        if route == "cancel":
            raise TimeoutError
        return original(route, packet)

    monkeypatch.setattr(world, "dispatch", dispatch)
    with pytest.raises(farm_dig.PlayerDeathDetected):
        farm_dig.dig_rock(world, CELL, STONE, set())
