"""Exercise the real scheduler and menu helpers with a simulated bridge."""

from copy import deepcopy
import json
from types import SimpleNamespace

import pytest

from baritone_client.automator import utility_jobs as jobs
from baritone_client.automator.adaptive_scheduler import AdaptiveScheduler, GameSignals
from baritone_client.automator.local_opportunity import OpportunityKind
from baritone_client.common import utility_workflows as workflows
from baritone_client.common.utility_blocks import FAMILIES
from baritone_client.common.utility_logistics import run_logistics
from baritone_client.world_identity import WorldIdentity

AIR = "minecraft:air"
STONE = "minecraft:stone"
SLAB = "minecraft:stone_slab"
POINT = [2, 65, 3]
WORLD = WorldIdentity(seed=234, world_name="fixture")
PLAYER = "00000000-0000-0000-0000-000000000001"


def stack(item=AIR, count=0):
    return {"id": item, "count": count, "max_count": 64, "components": {}}


def blank(n):
    return [stack() for _ in range(n)]


class Bridge:
    def __init__(self):
        self.transport = self
        self.calls = []
        self.state = {
            "world_identity": WORLD.to_dict(),
            "entity_uuid": PLAYER,
            "dimension": jobs.OVERWORLD,
            "is_dead": False,
            "is_pathing": False,
            "health": 20.0,
            "food_level": 20,
            "world_time": 100,
            "is_on_ground": True,
            "block_position": dict(zip("xyz", POINT)),
        }
        self.blocks = {2: "minecraft:chest", 3: "minecraft:hopper", 4: "minecraft:stonecutter"}
        self.box = {2: blank(27), 3: blank(5), 4: blank(2)}
        self.box[2][1] = stack(STONE, 6)
        self.pack = blank(36)
        self.current = None
        self.cursor = stack()
        self.sync = self.revision = 0
        self.recipe = -1
        self.selected = 0

    def screen(self):
        if self.current is None:
            return {"type": "InventoryMenu", "sync_id": 0, "cursor_empty": True}
        kind = {2: "ChestMenu", 3: "HopperMenu", 4: "StonecutterMenu"}[self.current]
        slots = self.box[self.current] + self.pack
        result = dict(
            type=kind,
            sync_id=self.sync,
            workstation_token=f"{self.sync}-{self.revision}",
            cursor_empty=not self.cursor["count"],
            cursor=deepcopy(self.cursor),
            slots=[dict(row, slot=i) for i, row in enumerate(slots)],
            total_slots=len(slots),
        )
        if self.current == 4:
            result.update(
                visible_recipes=[dict(stack(SLAB, 2), slot=0)],
                visible_recipe_count=1,
                selected_recipe_index=self.recipe,
            )
        else:
            result.update(workstation="storage")
        return result

    def dispatch(self, route, params):
        self.calls.append((route, params))
        if route == "get_state":
            return deepcopy(self.state)
        if route == "get_version":
            return {"capabilities": {"utility_blocks_v1": True, "workstation_actions_v1": True}}
        if route == "get_inventory":
            return {
                "snapshot_valid": True,
                "selected_slot": self.selected,
                "inventory": [dict(s, slot=i) for i, s in enumerate(self.pack[27:] + self.pack[:27])],
            }
        if route == "select_slot":
            self.selected = params["slot"]
            return {"selected_slot": self.selected}
        if route == "get_block":
            return {"id": self.blocks[params["x"]], "loaded": True, "state": {}}
        if route == "find_blocks":
            return {"found": [{"x": 4, "y": 65, "z": 3, "block": self.blocks[4]}]}
        if route == "get_screen":
            return self.screen()
        if route == "interact_block":
            assert self.current is None and params["expected_block"] == self.blocks[params["x"]]
            self.current = params["x"]
            self.sync += 1
            return {"accepted": True}
        if route == "close_screen":
            assert not self.cursor["count"] and self.current is not None
            self.current = None
            return {"closed": True}
        assert (
            params["sync_id"] == self.sync
            and params["workstation_token"] == self.screen()["workstation_token"]
        )
        self.revision += 1
        if route == "workstation_action":
            assert params["action"] == "stonecutter_select" and params["index"] == 0
            self.recipe = 0
            self.box[4][1] = stack(SLAB, 2)
            return {"dispatched": True, "sync_id": self.sync, "action": params["action"]}
        assert route == "inventory_click" and params["type"] == "PICKUP"
        index = params["slot"]
        container = self.box[self.current]
        if index >= len(container):
            index -= len(container)
            container = self.pack
        old = container[index]
        if not self.cursor["count"]:
            self.cursor, container[index] = old, stack()
            if container is self.box[4] and index == 1:
                container[0] = stack()
        else:
            take = 1 if params["button"] else self.cursor["count"]
            assert old["id"] in (AIR, self.cursor["id"])
            container[index] = stack(self.cursor["id"], old["count"] + take)
            self.cursor["count"] -= take
            if self.cursor["count"] == 0:
                self.cursor = stack()
        return {"clicked": True, "postcondition_verified": True}


def order(**extra):
    return dict(
        id="stairs",
        family="stonecutter",
        action="craft",
        inputs=[{"slot": 0, "item_id": STONE, "count": 1}],
        expected={"item_id": SLAB, "count": 2},
        **extra,
    )


def setup(tmp_path, monkeypatch, job):
    data = {"version": 1, "world_signature": WORLD.stable_hash, "player_uuid": PLAYER, "jobs": [job]}
    (tmp_path / jobs.PLAN_FILE).write_text(json.dumps(data), encoding="utf-8")
    state = SimpleNamespace(checkpoint_dir=tmp_path, custom_data={})
    client = Bridge()
    client.pack[4] = stack(STONE, 3)
    signals = GameSignals(
        observed=True,
        entities_observed=True,
        dimension=jobs.OVERWORLD,
        position=tuple(POINT),
        inventory={STONE: 3},
        health=20,
        food=20,
        world_time=100,
    )
    monkeypatch.setattr(jobs, "get_nearby_entities", lambda *a, **k: [])
    monkeypatch.setattr(jobs, "assess_threats", lambda *a, **k: [])
    return state, client, signals


def test_storage_reopens_with_new_sync_ids_and_remaps_player_slots():
    c = Bridge()
    job = dict(
        action="sort",
        family="chest",
        position=POINT,
        rules=[
            {
                "destination_family": "hopper",
                "destination_position": [3, 65, 3],
                "item_id": STONE,
                "quantity": 2,
            },
            {
                "destination_family": "hopper",
                "destination_position": [3, 65, 3],
                "item_id": STONE,
                "quantity": 1,
            },
        ],
    )
    result = run_logistics(c, job, guard=lambda: None)
    assert result["verified"] and c.box[2][1]["count"] == c.box[3][0]["count"] == 3
    assert c.pack == blank(36) and c.sync == 6 and c.current is None
    assert {p["sync_id"] for r, p in c.calls if r == "inventory_click"} == {3, 4, 5, 6}


def test_scheduler_stages_selects_collects_closes_and_reconciles_once(tmp_path, monkeypatch):
    state, c, signals = setup(tmp_path, monkeypatch, order())
    op = jobs.select(c, state, signals, True)
    assert op.kind is OpportunityKind.UTILITY and op.location == (4, 65, 3)
    success, _, before, after = jobs.run(c, state, op)
    assert success and (before, after) == (0, 1)
    assert c.pack[4]["count"] == 2 and c.pack[0] == stack(SLAB, 2) and c.current is None
    assert jobs.select(c, state, signals, True) is None
    assert not jobs.run(c, state, op)[0]
    assert sum(r == "workstation_action" for r, _ in c.calls) == 1


def test_scheduler_queue_is_optional_and_ignores_ineligible_jobs(tmp_path, monkeypatch):
    state, c, signals = setup(tmp_path, monkeypatch, order(stock_target=2, max_runs=2))
    assert jobs.select(c, state, signals, False) is None
    signals.inventory[SLAB] = 2
    assert jobs.select(c, state, signals, True) is None
    (tmp_path / jobs.PLAN_FILE).unlink()
    assert jobs.select(c, state, signals, True) is None
    assert not c.calls


@pytest.mark.parametrize("change", ["identity", "threat", "night", "menu", "plan", "dimension"])
def test_changed_handoff_cannot_mutate(change, tmp_path, monkeypatch):
    state, c, signals = setup(tmp_path, monkeypatch, order())
    op = jobs.select(c, state, signals, True)
    if change == "identity":
        c.state["entity_uuid"] = "someone-else"
    if change == "threat":
        monkeypatch.setattr(jobs, "assess_threats", lambda *a, **k: [object()])
    if change == "night":
        c.state["world_time"] = 15000
    if change == "menu":
        c.current = 2
    if change == "dimension":
        c.state["dimension"] = jobs.NETHER
    if change == "plan":
        setup(tmp_path, monkeypatch, order(position=[4, 65, 3]))
    assert not jobs.run(c, state, op)[0]
    assert not [r for r, _ in c.calls if r in {"interact_block", "select_slot", "inventory_click"}]


def test_ambiguous_dispatch_cannot_replay_even_on_restart(tmp_path, monkeypatch):
    state, c, signals = setup(tmp_path, monkeypatch, order())
    op = jobs.select(c, state, signals, True)

    def uncertain(*a, **k):
        raise TimeoutError("lost acknowledgement")

    monkeypatch.setattr(jobs, "execute", uncertain)
    assert "reconcile" in jobs.run(c, state, op)[1]
    assert jobs.select(c, SimpleNamespace(checkpoint_dir=tmp_path), signals, True) is None
    assert not jobs.run(c, state, op)[0]


def test_utility_selection_and_execution_are_wired_into_adaptive_scheduler(tmp_path, monkeypatch):
    state, c, signals = setup(tmp_path, monkeypatch, order())
    scheduler = AdaptiveScheduler(c, SimpleNamespace(), state)
    op = jobs.select(c, state, signals, True)
    result = scheduler.run_local_opportunity(op)
    assert result.success, result.detail
    assert (
        state.custom_data["adaptive_scheduler"]["opportunities"]["utility"]["verified_delta_total"] == 1
    )


@pytest.mark.parametrize("family", sorted(FAMILIES))
def test_all_families_have_explicit_loaded_observation_without_productive_credit(family):
    block = FAMILIES[family].ids[0]
    c = Bridge()
    c.blocks[2] = block
    inspected = workflows.execute(
        c, dict(family=family, action="inspect", position=POINT, block_id=block), guard=lambda: None
    )
    assert inspected["verified"] and inspected["evidence"]["id"] == block
    assert [r for r, _ in c.calls] == ["get_block"]
    assert "inspect" in workflows.CHECKS


@pytest.mark.parametrize("target,cost", [(AIR, 1), (STONE, 0), (AIR, 0)])
def test_place_requires_empty_target_and_observed_cost(monkeypatch, target, cost):
    job = {
        "family": "ladder",
        "action": "place",
        "position": POINT,
        "item": "minecraft:ladder",
        "support_face": "east",
        "expected_state": {"facing": "east"},
    }
    observed = {"id": job["item"], "state": job["expected_state"]}
    client = SimpleNamespace(
        transport=SimpleNamespace(dispatch=lambda r, p: {"id": target, "loaded": True})
    )
    counts = iter([2, 2 - cost])
    calls = []
    monkeypatch.setattr(workflows, "_inventory", lambda _: [{"id": job["item"], "count": next(counts)}])
    monkeypatch.setattr(workflows, "select_item", lambda *a, **kw: True)
    monkeypatch.setattr(
        workflows, "place_on_face", lambda *a, **kw: calls.append((a[1:], kw)) or observed
    )
    if target != AIR:
        with pytest.raises(ValueError, match="air"):
            workflows.execute(client, job, guard=lambda: None)
        assert not calls
    elif not cost:
        with pytest.raises(RuntimeError, match="cost"):
            workflows.execute(client, job, guard=lambda: None)
        assert len(calls) == 1
    else:
        assert workflows.execute(client, job, guard=lambda: None)["evidence"] == observed
        assert calls == [((POINT, job["item"], "east"), {"expected_state": job["expected_state"]})]
