"""Offhand tests model the bridge's inventory slots and lost receipts."""

from copy import deepcopy
from types import SimpleNamespace

import pytest

from baritone_client.common import offhand
from baritone_client.common.tasks import PlayerDeathDetected, SurvivalRecoveryRequired

AIR, TORCH, SHIELD = "minecraft:air", "minecraft:torch", "minecraft:shield"


def stack(slot, item=AIR, n=0):
    entry = dict(slot=slot, id=item, count=n)
    if n:
        entry.update(plain_for_crafting=True, component_hash=99 if item == SHIELD else 22)
    return entry


class World:
    def __init__(self):
        self.transport = SimpleNamespace(dispatch=self.dispatch)
        self.player = dict(velocity={"x": 0, "z": 0, "y": -0.0784}, path_calculating=False,
                           dimension="minecraft:overworld", is_on_ground=True, health=20, food_level=17,
                           is_dead=False, screen="none", is_using_item=False, is_pathing=False,
                           has_gui=False, on_fire=False, eyes_in_water=False)
        self.frame = dict(radius=12, entities=[], count=0, skipped_count=0, player=self.player)
        self.menu = dict(type="InventoryMenu", cursor_empty=True, sync_id=0)
        self.inventory = [stack(i) for i in range(36)]
        self.inventory[1] = stack(1, "minecraft:iron_pickaxe", 1)
        self.inventory[5] = stack(5, TORCH, 4)
        self.hand = stack(40, SHIELD, 1)
        self.selected = 1
        self.clicks = []
        self.calls = []
        self.events = []
        self.uses = 0
        self.timeout = False
        self.drop = None
        self.fail_read = 0

    def dispatch(self, route, params):
        self.calls.append(route)
        if route == "get_screen":
            return self.menu
        if route == "get_state":
            return self.player
        if route == "get_inventory":
            if self.fail_read:
                self.fail_read -= 1
                raise TimeoutError
            return deepcopy(dict(selected_slot=self.selected, inventory=self.inventory,
                                 offhand=[self.hand], snapshot_valid=True))
        if route == "get_combat_snapshot":
            return self.frame
        assert route == "inventory_click"
        assert not self.player["is_using_item"]
        assert params == dict(type="SWAP", slot=params["slot"], button=40, sync_id=0)
        self.clicks.append(params["slot"])
        if self.drop != len(self.clicks):
            i = params["slot"] % 36
            self.hand, self.inventory[i] = dict(self.inventory[i], slot=40), dict(self.hand, slot=i)
        if self.timeout:
            raise TimeoutError

    def consume(self):
        assert self.hand["id"] == TORCH
        self.uses += 1
        self.hand["count"] -= 1
        if not self.hand["count"]:
            self.hand = stack(40)
        return True

    def run(self, use=None):
        return offhand.try_offhand(self, TORCH, "torch", use or self.consume)


@pytest.fixture
def world(monkeypatch):
    w = World()
    monkeypatch.setenv("MCBARATONE_CONTEXT_OFFHAND", "1")
    monkeypatch.setattr(offhand, "emit_diagnostic", lambda name, **kw: w.events.append((name, kw)))
    monkeypatch.setattr(offhand.time, "sleep", lambda _: None)
    return w


@pytest.mark.parametrize("source", [5, 12])
@pytest.mark.parametrize("count", [1, 4])
@pytest.mark.parametrize("shield", [True, False])
def test_one_item_used_then_prior_hand_restored(world, source, count, shield):
    world.inventory[5] = stack(5)
    world.inventory[source] = stack(source, TORCH, count)
    if not shield:
        world.hand = stack(40)
    before = dict(world.hand)
    world.timeout = True
    world.frame.update(entities=[{"type": "minecraft:cow", "is_aggressive": False},
                                 {"type": "minecraft:item"}], count=2)
    assert world.run() is True
    assert world.hand == before and world.inventory[source]["count"] == count - 1
    assert world.uses == 1 and world.selected == 1
    assert world.clicks == [source + 36 if source < 9 else source] * (1 if count == 1 and not shield else 2)
    assert world.events[-1][1]["restored"] is True


def test_opt_in(world, monkeypatch):
    monkeypatch.delenv("MCBARATONE_CONTEXT_OFFHAND")
    assert world.run() is None and not world.calls


@pytest.mark.parametrize("change", [
    lambda w: w.player.update(dimension="minecraft:the_nether"),
    lambda w: w.player.update(health=12),
    lambda w: w.player.update(path_calculating=True),
    lambda w: w.player.update(velocity={"x": .04, "z": .04}),
    lambda w: w.player.update(is_on_ground=False),
    lambda w: w.player.update(is_using_item=True),
    lambda w: w.player.update(has_gui=True),
    lambda w: w.frame.update(radius=8),
    lambda w: w.frame.update(snapshot_valid=False),
    lambda w: w.frame.update(complete=False),
    lambda w: w.frame.update(status="error"),
    lambda w: w.frame.update(skipped_count=1),
    lambda w: w.frame.update(entities=[dict(type="minecraft:zombie")], count=1),
    lambda w: w.menu.update(cursor_empty=False),
    lambda w: w.inventory.pop(),
])
def test_unsafe_or_incomplete_placement_defers_both_hands(world, change):
    change(world)
    assert world.run() is False and not world.clicks and not world.uses
    assert world.events[-1][1]["outcome"] == "deferred"


@pytest.mark.parametrize("change", [
    lambda w: w.inventory[5].update(plain_for_crafting=False),
    lambda w: w.hand.update(id="minecraft:totem_of_undying"),
    lambda w: setattr(w, "selected", 5),
])
def test_safe_ineligible_stack_permits_fallback(world, change):
    change(world)
    assert world.run() is None and not world.clicks and not world.uses
    assert world.events[-1][1]["outcome"] == "skipped"


@pytest.mark.parametrize("drop", [1, 2])
def test_never_repeat_uncertain_click(world, drop):
    world.drop = drop
    world.timeout = True
    assert world.run() is False
    assert world.uses == drop - 1
    assert len(world.clicks) == drop


@pytest.mark.parametrize("error", [PlayerDeathDetected, SurvivalRecoveryRequired, TimeoutError])
def test_exception_while_holding_restores_shield_and_propagates_survival(world, error):
    def interrupted():
        world.fail_read = 1
        raise error()
    if error == TimeoutError:
        assert world.run(interrupted) is False
    else:
        with pytest.raises(error):
            world.run(interrupted)
    assert world.hand == stack(40, SHIELD, 1)


def test_changed_stack_blocks_restore(world):
    def changed():
        world.inventory[5]["component_hash"] = 120
        return world.consume()
    assert world.run(changed) is False
    assert world.clicks == [41] and world.events[-1][1]["restored"] is False


def test_callback_success_without_item_delta_is_not_proof(world):
    assert world.run(lambda: True) is False
    assert world.hand["id"] == SHIELD


def test_restoration_waits_for_release(world, monkeypatch):
    def eating():
        world.player["is_using_item"] = True
        return world.consume()
    monkeypatch.setattr(offhand.time, "sleep", lambda _: world.player.update(is_using_item=False))
    assert world.run(eating) is True and world.hand["id"] == SHIELD


def test_late_threat_restores_shield_without_using(world, monkeypatch):
    clear = iter((True, False))
    monkeypatch.setattr(offhand, "_clear", lambda client: next(clear))
    assert world.run() is False
    assert not world.uses and world.hand["id"] == SHIELD


def test_defer_until_container_closes(world):
    def meal():
        world.player["screen"] = "ContainerScreen"
        return world.consume()
    assert world.run(meal) is False
    assert world.events[-1][1]["reason"] == "restore_unverified"
    offhand.recover_shield(world, world.player)
    assert world.clicks == [41]
    world.player["screen"] = "none"
    offhand.recover_shield(world, world.player)
    assert world.clicks == [41, 41] and world.hand["id"] == SHIELD
    assert world.inventory[5]["count"] == 3 and world.uses == 1
    assert world.events[-1][1]["reason"] == "shield_returned"


def test_no_repeated_return_click_after_timeout(world):
    world.drop = 2
    world.timeout = True
    assert world.run() is False
    offhand.recover_shield(world, world.player)
    assert world.clicks == [41, 41]
    assert world.events[-1][1]["reason"] == "return_click_unverified"


@pytest.mark.parametrize("change", ["none", "no_log", "old", "custom", "two", "different", "already_sent"])
def test_startup_only_reclaims_recent_unambiguous_borrow(world, tmp_path, monkeypatch, change):
    from baritone_client import observability
    import json
    import time

    monkeypatch.setattr(observability, "_event_path", lambda: tmp_path / "events.jsonl")
    world.player["off_hand"] = TORCH
    world.hand = stack(40, TORCH, 3)
    world.inventory[5] = dict(stack(5, SHIELD, 1), damage=60, max_damage=336)
    world.inventory[31] = dict(stack(31, SHIELD, 1), damage=100 if change == "two" else 314, max_damage=336)
    if change == "custom":
        world.hand["plain_for_crafting"] = False
    if change != "no_log":
        record = dict(event="offhand_action", item=TORCH if change != "different" else "minecraft:stone",
                      context="torch", previous=SHIELD, restored=False,
                      reason="return_click_unverified" if change == "already_sent" else "restore_unverified",
                      unix_time=time.time() - (8000 if change == "old" else 15))
        skip = dict(event="offhand_action", outcome="skipped", reason="occupied_offhand")
        (tmp_path / "job_history.jsonl").write_text(json.dumps(record) + "\n" + json.dumps(skip) + "\n")
    offhand.recover_shield(world, world.player)
    offhand.recover_shield(world, world.player)
    if change == "none":
        assert world.clicks == [41] and world.hand["id"] == SHIELD and world.inventory[5]["count"] == 3
    else:
        assert not world.clicks


def test_pending_retires_on_same_item_drift(world):
    def interrupted():
        world.player["screen"] = "ContainerScreen"
        return world.consume()
    assert world.run(interrupted) is False
    world.player["screen"] = "none"
    world.hand["count"] -= 1
    offhand.recover_shield(world, world.player)
    assert world.transport._offhand_pending is None and world.clicks == [41]


@pytest.mark.parametrize("held", ["brief", "persistent", "late_threat"])
def test_build_contending_with_combat(world, held):
    from threading import Event, Thread

    ready, release = Event(), Event()
    world.inventory[5]["id"] = "minecraft:cobblestone"

    def combat():
        with offhand.exclusive_combat_action(world):
            ready.set()
            if held == "persistent":
                release.wait(3)
            else:
                release.wait(0.04)
                if held == "late_threat":
                    world.player["is_using_item"] = True

    def use():
        world.uses += 1
        world.hand["count"] -= 1
        return True

    owner = Thread(target=combat)
    owner.start()
    try:
        assert ready.wait(1)
        result = offhand.try_offhand(world, "minecraft:cobblestone", "build", use)
        if held == "persistent":
            assert owner.is_alive()
            assert result is False and not world.calls
            assert world.events[-1][1]["outcome"] == "deferred"
            assert world.events[-1][1]["reason"] == "controls_busy"
            assert world.events[-1][1]["restored"] is None
        elif held == "brief":
            assert result is True and world.clicks == [41, 41] and world.uses == 1
            assert world.hand["id"] == SHIELD
        else:
            assert result is False and not world.clicks and not world.uses
            assert world.events[-1][1]["outcome"] == "deferred"
            assert world.events[-1][1]["reason"] == "unsafe_or_unobserved"
    finally:
        release.set()
        owner.join(1)


def test_contention_does_not_hide_deferred_shield_recovery(world, tmp_path, monkeypatch):
    import json
    import time
    from baritone_client import observability

    monkeypatch.setattr(observability, "_event_path", lambda: tmp_path / "events.jsonl")
    failed = dict(event="offhand_action", context="torch", item=TORCH, previous=SHIELD,
                  outcome="failed", restored=False, reason="restore_unverified", unix_time=time.time())
    busy = dict(event="offhand_action", outcome="deferred", reason="controls_busy")
    (tmp_path / "job_history.jsonl").write_text(json.dumps(failed) + "\n" + json.dumps(busy))
    assert offhand._startup_item() == TORCH


@pytest.mark.parametrize("context", ["build", "torch"])
@pytest.mark.parametrize("change", ["busy", "hostile", "unknown", "inventory", "pending", "dimension"])
def test_placement_callers_never_take_over_unsafe_controls(world, monkeypatch, context, change):
    from baritone_client.common import harness_ops, path_lighting

    def forbidden(*args, **kwargs):
        pytest.fail("main-hand fallback after an unsafe observation")

    monkeypatch.setattr(harness_ops, "_load", forbidden)
    monkeypatch.setattr(path_lighting.inventory, "select_item", forbidden)
    monkeypatch.setattr(path_lighting.inventory, "count_item", lambda *_: 4)
    cell = (1, 64, 1)
    world.player["position"] = {"x": 0, "y": 64, "z": 0}

    def dispatch(route, params):
        if route == "get_block":
            return dict(loaded=True, id=AIR if params["y"] == 64 else "minecraft:stone")
        if route == "get_combat_snapshot":
            if change == "busy":
                world.player["is_using_item"] = True
            elif change == "dimension":
                world.player["dimension"] = "minecraft:the_nether"
            elif change == "hostile":
                world.frame.update(entities=[{"type": "minecraft:zombie"}], count=1)
            elif change == "unknown":
                raise TimeoutError
            elif change == "inventory":
                world.fail_read = 1
        return world.dispatch(route, params)

    world.transport.dispatch = dispatch
    if change == "pending":
        world.transport._offhand_pending = object()
    if context == "build":
        world.inventory[5]["id"] = "minecraft:cobblestone"
        assert harness_ops.place_block_exact(world, *cell, "minecraft:cobblestone", allow_break=False) is False
    else:
        assert path_lighting._place(world, (0, 64, 0), cell, 0) == "unverified"
    assert not world.clicks and not world.uses and world.hand["id"] == SHIELD
    assert world.events[-1][1]["outcome"] == "deferred"


@pytest.mark.parametrize("dimension,policy", [
    ("minecraft:the_nether", "shelter"),
    ("minecraft:the_end", "shelter"),
    ("minecraft:overworld", "special_block"),
    ("minecraft:overworld", "occupied"),
    ("minecraft:overworld", "selected"),
])
def test_ordinary_builds_reach_main_hand_before_or_after_offhand_policy(world, monkeypatch, dimension, policy):
    from baritone_client.common import harness_ops

    calls = []
    item = "minecraft:chest" if policy == "special_block" else "minecraft:cobblestone"
    world.inventory[5]["id"] = item
    world.player.update(dimension=dimension, position={"x": 0, "y": 64, "z": 0})
    if policy == "occupied":
        world.hand = stack(40, "minecraft:totem_of_undying", 1)
    if policy == "selected":
        world.selected = 5

    def dispatch(route, params):
        if route == "get_block":
            return dict(loaded=True, id=AIR if params["y"] == 64 else "minecraft:stone")
        return world.dispatch(route, params)

    def place(ctx, x, y, z, block, **kwargs):
        calls.append((ctx, x, y, z, block, kwargs))
        return True

    world.transport.dispatch = dispatch
    monkeypatch.setattr(harness_ops, "_load", lambda: {"place_block_at": place})
    monkeypatch.setattr(harness_ops, "make_ctx", lambda client: client)
    assert harness_ops.place_block_exact(world, 1, 64, 1, item, allow_break=False)
    assert calls == [(world, 1, 64, 1, item, dict(allow_break=False, allow_move=True))]
    assert not world.clicks and not world.uses
    if policy in ("shelter", "special_block"):
        assert "get_combat_snapshot" not in world.calls
    else:
        assert world.events[-1][1]["outcome"] == "skipped"
