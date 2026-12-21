"""A merchant supply run may step onto a chest, without opening that chest."""

import pytest

from baritone_client.automator import trade_chest as access
from baritone_client.common import container_reads, pearl_shelter
from baritone_client.common.tasks import SurvivalRecoveryRequired
from tests.test_pearl_shelter import World, coords


TARGET, FRONT = (0, 64, 0), (0, 64, 1)


class Store(World):
    def __init__(self):
        super().__init__()
        self.pos = (0, 64, 2)
        self.settings.update(allowPlace="false", allowBreak="false")
        self.blocks.update({TARGET: "minecraft:chest", FRONT: "minecraft:chest",
                            (-1, 64, 0): "minecraft:chest", (-1, 64, 1): "minecraft:chest",
                            (0, 64, -1): "minecraft:stone", (1, 64, 0): "minecraft:stone",
                            (0, 65, -1): "minecraft:stone", (1, 65, 0): "minecraft:stone"})
        self.state = dict(type="single", facing="south", waterlogged="false")
        self.empty, self.height = True, .875
        self.moves = 0

    def dispatch(self, route, params):
        if route == "get_screen":
            return dict(sync_id=0, cursor_empty=self.empty)
        assert route in ("get_state", "get_block", "get_combat_snapshot", "settings")
        result = super().dispatch(route, params)
        if result.get("id") == "minecraft:chest":
            result["state"] = self.state.copy()
        if route in ("get_state", "get_combat_snapshot") and self.pos == FRONT:
            result.get("player", result)["position"] = coords((.5, 64+self.height, 1.5))
        return result

    def try_access(self):
        return access.approach(self, TARGET, self.dispatch("get_block", coords(TARGET)))


@pytest.fixture
def store(monkeypatch):
    monkeypatch.setattr(access.time, "sleep", lambda _: None)
    return Store()


@pytest.mark.parametrize("arrived", [True, False])
def test_guarded_landing_opens_no_chest_and_existing_approach_can_stay(store, monkeypatch, arrived):
    def goto(client, *dest, route_guard, **kwargs):
        assert dest == (0, 65, 1)
        state = client.dispatch("get_state", {})
        assert route_guard(state) and not route_guard(dict(state, health=8))
        client.pos = FRONT
        client._last_navigation_outcome = "arrived" if arrived else "stalled"
        client.moves += 1
        return arrived

    monkeypatch.setattr(access.navigation, "goto", goto)
    assert not list(container_reads._stand_candidates(store, TARGET))
    assert store.try_access() is access.OVER_RIM
    assert pearl_shelter._safety_failure(store, FRONT, standing_cell=True) is None
    assert container_reads.approach_container(store, TARGET)
    assert store.try_access() is access.OVER_RIM
    assert store.moves == 1


@pytest.mark.parametrize("risk", ["wet", "joined", "unloaded", "lid", "ceiling", "trap", "cursor", "place", "break"])
def test_refuses_before_walking(store, risk, monkeypatch):
    monkeypatch.setattr(access.navigation, "goto", lambda *_a, **_k: pytest.fail("unexpected movement"))
    if risk in ("cursor", "place", "break"):
        if risk == "cursor":
            store.empty = False
        else:
            store.settings["allow" + risk.title()] = "true"
        with pytest.raises(ValueError):
            store.try_access()
        return
    if risk == "wet":
        store.state["waterlogged"] = "true"
    elif risk == "joined":
        store.state["type"] = "right"
    elif risk == "unloaded":
        store.loaded = False
    elif risk == "trap":
        store.blocks[FRONT] = "minecraft:trapped_chest"
    else:
        store.blocks[(0, 65, 0) if risk == "lid" else (0, 66, 1)] = "minecraft:stone"
    assert not store.try_access()


@pytest.mark.parametrize("risk", ["floor", "changed", "cursor", "defense", "survival"])
def test_uncertain_arrival_aborts_load(store, risk, monkeypatch):
    def goto(client, *_args, **_kwargs):
        client.pos = FRONT
        if risk == "floor":
            client.height = 0
        elif risk == "changed":
            client.blocks[TARGET] = "minecraft:barrel"
        elif risk == "cursor":
            client.empty = False
        elif risk == "defense":
            client._last_navigation_outcome = "defense_abort"
            return False
        else:
            client._last_navigation_survival_abort = True
        return True

    monkeypatch.setattr(access.navigation, "goto", goto)
    with pytest.raises(SurvivalRecoveryRequired if risk == "survival" else ValueError):
        store.try_access()
