"""Offline, synthetic hopper/crafter and button transactions."""

from types import SimpleNamespace

import pytest

from baritone_client.automator import crafter_machine as cm, machine_materials

ORIGIN = (15, 64, 0)
NUGGET, INGOT = "minecraft:gold_nugget", "minecraft:gold_ingot"


def _slot(i, item="minecraft:air", n=0):
    return dict(slot=i, id=item, count=n, plain_for_feed=bool(n))


class World:
    def __init__(self):
        self.transport = self
        self.blocks = {}
        self.menu = None
        self.sync = self.grid = self.output = self.clicks = self.pulses = 0
        self.nuggets = 18
        self.fault = ""
        self.state = SimpleNamespace(custom_data={
            cm.KEY: dict(origin=list(ORIGIN), enabled=True, recipe="gold_ingot"),
            "structures": {"starter_house": {"origin": [0, 64, 0]}}, "base_location": [0, 64, 0],
        })
        self.position = ORIGIN

    def screen(self):
        kind, size = cm.MENUS.get(self.menu, ("InventoryMenu", 46))
        slots = [_slot(i) for i in range(size)]
        if self.menu is None:
            for i, part in enumerate(cm.PARTS, start=10):
                if part not in self.blocks.values():
                    slots[i] = _slot(i, part, 1)
        if self.nuggets:
            start = {None: 9, cm.CRAFTER: 9, cm.BARREL: 27, cm.HOPPER: 5}[self.menu]
            slots[start] = _slot(start, NUGGET, self.nuggets)
        if self.menu == cm.CRAFTER:
            for i in range(9):
                n = (self.grid + 8 - i) // 9
                if n:
                    slots[i] = _slot(i, NUGGET, n)
            if self.grid >= 9 and self.fault != "preview":
                slots[45] = _slot(45, INGOT, 1)
        if self.menu == cm.BARREL and self.output:
            slots[0] = _slot(0, INGOT, self.output)
        return dict(type=kind, sync_id=self.sync if self.menu else 0, total_slots=size, slots=slots,
                    cursor_empty=True, crafter_disabled_slots=[0] if self.fault == "disabled" else [],
                    crafter_powered=False, workstation_token="known" if self.fault != "token" else None)

    def dispatch(self, cmd, params):
        if cmd == "get_version":
            return dict(capabilities=dict(directional_placement_v1=True, utility_blocks_v1=True,
                                          crafter_feed_v1=self.fault != "old"))
        if cmd == "get_state":
            return dict(block_position=cm._pos(self.position), dimension="minecraft:overworld",
                        path_calculating=False, on_fire=self.fault == "fire", eyes_in_water=False,
                        food_level=19, health=20, is_sneaking=False, is_pathing=False, game_mode="survival",
                        is_on_ground=True, is_dead=False)
        if cmd == "get_view":
            cells = {(x, 63, z): "minecraft:stone" for x in range(13, 18) for z in range(-2, 3)}
            cells.update(self.blocks)
            return dict(voxels=[dict(**cm._pos(cell), id=b) for cell, b in cells.items()])
        if cmd == "get_block":
            pos = tuple(params[a] for a in "xyz")
            item = self.blocks.get(pos, "minecraft:stone" if pos[1] == 63 else "minecraft:air")
            return dict(id=item, loaded=True, state={"open": "false"})
        if cmd == "get_screen":
            return self.screen()
        if cmd == "close_screen":
            self.menu = None
            return {}
        if cmd == "interact_block":
            part = params["expected_block"]
            assert self.menu is None and self.blocks[tuple(params[k] for k in "xyz")] == part
            if part == cm.BUTTON:
                assert self.grid >= 9
                assert params["expected_state"] == {"powered": "false", "face": "wall", "facing": "north"}
                self.pulses += 1
                if self.fault != "no_consume":
                    self.grid -= 9
                if self.fault != "no_output":
                    self.output += 1
            else:
                self.sync += 1
                self.menu = part
            return dict(accepted=True, **params)
        if cmd == "inventory_click":
            assert self.menu == cm.HOPPER and params == dict(
                slot=5, button=0, type="QUICK_MOVE", sync_id=self.sync, workstation_token="known")
            self.clicks += 1
            self.grid += self.nuggets
            self.nuggets = 0
            return {"clicked": self.fault != "lost"}
        raise AssertionError(cmd)


@pytest.fixture
def world(monkeypatch):
    w = World()

    def place(client, pos, item, *args, **kwargs):
        assert pos not in w.blocks
        if item != cm.BARREL:
            assert kwargs["require_air"] is True
        w.blocks[pos] = item
        return True

    def walk(client, *pos):
        client.position = pos
        return True

    monkeypatch.setattr(cm, "_walk", walk)
    monkeypatch.setattr(cm, "bind_home_surface", lambda c, s: setattr(c, "_protected_home_anchor", ORIGIN))
    monkeypatch.setattr(cm, "scan_for_threats", lambda *a, **kw: [])
    monkeypatch.setattr(cm, "catalog_for", lambda *a: None)
    monkeypatch.setattr(cm, "reserved_home_cells", lambda *a, **kw: set())
    monkeypatch.setattr(cm, "time", SimpleNamespace(sleep=lambda s: None))
    monkeypatch.setattr(cm, "_select", lambda *a: None)
    monkeypatch.setattr(cm, "place_on_face", place)
    monkeypatch.setattr(machine_materials, "supply", lambda c, s, needed: set(needed) == set(cm.PARTS))
    monkeypatch.setattr(cm.placement, "place_directional", place)
    monkeypatch.setattr(cm.placement, "matches_directional",
                        lambda c, pos, part, *a, **kw: c.blocks.get(pos) == part)
    return w


def test_resume_queue_without_second_feed(world):
    signals = SimpleNamespace(safe_for_local_work=True, count=lambda item: world.nuggets)
    assert cm.select(world.state, signals, True).kind == cm.OpportunityKind.CRAFTER_MACHINE
    for i in (1, 2):
        assert cm.select(world.state, signals, True)
        ok, detail, _, progress = cm.run(world, world.state)
        assert ok and progress == 1, detail
        assert world.output == world.pulses == i
        assert world.clicks == 1
        assert world.grid == world.state.custom_data[cm.RUNTIME]["queued"] == 18 - 9 * i
    assert cm.select(world.state, signals, True) is None


@pytest.mark.parametrize("fault,clicks,pulses", [
    ("old", 0, 0), ("fire", 0, 0), ("disabled", 0, 0), ("token", 0, 0), ("lost", 1, 0),
    ("preview", 1, 0), ("no_output", 1, 1), ("no_consume", 1, 1),
])
def test_no_credit_or_repeat_on_incomplete_evidence(world, fault, clicks, pulses):
    world.fault = fault
    for _ in range(2):
        assert not cm.run(world, world.state)[0]
        assert (world.clicks, world.pulses, world.menu) == (clicks, pulses, None)
    if fault == "old":
        assert not world.blocks


def test_no_takeover_or_obstructed_site(world):
    world.blocks[ORIGIN] = cm.CRAFTER
    assert not cm.run(world, world.state)[0]
    assert world.blocks == {ORIGIN: cm.CRAFTER}
    assert world.clicks == world.pulses == 0


def test_no_implicit_permission(world):
    for value in (1, False, None, "true"):
        world.state.custom_data[cm.KEY]["enabled"] = value
        assert not cm.run(world, world.state)[0]
    assert not world.blocks


def test_refuse_protected_output_and_farm(world, monkeypatch):
    world.state.custom_data["farm_location"] = list(ORIGIN)
    assert not cm.run(world, world.state)[0]
    del world.state.custom_data["farm_location"]
    monkeypatch.setattr(cm, "reserved_home_cells", lambda *a, **kw: {cm._cell(ORIGIN, cm.BARREL)})
    assert not cm.run(world, world.state)[0]
    assert not world.blocks


def test_resume_partial_batch_and_preserve_eight_left_over(world):
    world.nuggets = 17
    assert cm.run(world, world.state)[0]
    assert world.grid == 8
    world.nuggets = 1
    assert cm.run(world, world.state)[0]
    assert world.grid == 0 and world.output == 2


def test_detect_external_grid_changes_before_feeding(world):
    world.grid = 1
    assert not cm.run(world, world.state)[0]
    assert world.clicks == world.pulses == 0


def test_wheat_reserve_and_custom_input():
    wheat, reserve = cm.RECIPES["hay_block"]
    stack = _slot(5, wheat, 64)
    other = _slot(6, wheat, 9)
    assert cm._source([stack, other], wheat, reserve, 0) == other
    with pytest.raises(ValueError):
        cm._source([stack], wheat, reserve, 0)
    other["plain_for_feed"] = False
    with pytest.raises(ValueError):
        cm._source([stack, other], wheat, reserve, 0)


@pytest.mark.parametrize("confirmed", [False, True])
def test_crafter_retrieves_only_missing_nuggets_and_rechecks_before_feed(world, monkeypatch, confirmed):
    world.nuggets = 4
    signals = SimpleNamespace(safe_for_local_work=True, count=lambda item: world.nuggets)
    assert cm.select(world.state, signals, True) is None
    pos = (2, 64, 0)
    monkeypatch.setattr(machine_materials, "_sources", lambda *_: {NUGGET: (5, pos)})
    monkeypatch.setattr(machine_materials.jobs, "safe", lambda *_: None)
    monkeypatch.setattr(machine_materials.bench, "available_pack", lambda _: world.screen()["slots"][9:45])
    calls = []

    def withdraw(client, chest, items, **params):
        calls.append(params)
        assert chest == pos and items == [NUGGET]
        if confirmed:
            world.nuggets += 5
        return 5

    monkeypatch.setattr(machine_materials, "withdraw_bounded_items", withdraw)
    assert cm.select(world.state, signals, True)
    assert cm.run(world, world.state)[0] is confirmed
    assert calls == [dict(target_total=9, open_attempts=1, allow_recovery_access=False, require_plain_feed=True)]
    assert world.pulses == world.clicks == int(confirmed)
