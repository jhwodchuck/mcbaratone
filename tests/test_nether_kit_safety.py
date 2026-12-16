"""Expedition water pickup requires a reachable bank, a pool and fresh evidence."""

import pytest

from baritone_client.automator import nether_kit as kit


class Pool:
    def __init__(self):
        self.transport = self
        self.water = {(x, 63, 1) for x in range(3)}
        self.pos = (1, 64, 0)
        self.live = {}
        self.blocks = {}
        self.actions = []
        self.filled = True
        self.verified = True
        self.capable = True

    def dispatch(self, route, params):
        if route == "get_state":
            state = dict(block_position=dict(zip("xyz", self.pos)), is_pathing=False, path_calculating=False,
                         is_on_ground=True, health=20, is_dead=False, dimension="minecraft:overworld",
                         game_mode="survival", eyes_in_water=False, on_fire=False)
            return {**state, **self.live}
        if route == "get_version":
            return {"capabilities": {"water_bucket_postconditions": self.capable}}
        if route == "get_inventory":
            bucket = "minecraft:water_bucket" if self.actions and self.filled else "minecraft:bucket"
            return {"snapshot_valid": True, "inventory": [
                dict(slot=i, id=bucket if i == 0 else "minecraft:air", count=int(i == 0)) for i in range(36)]}
        if route == "find_blocks":
            return {"found": [dict(x=x, y=y, z=z, block="minecraft:water") for x, y, z in self.water]}
        xyz = tuple(params[a] for a in "xyz")
        if route == "get_block":
            if xyz in self.blocks:
                return self.blocks[xyz]
            if xyz in self.water:
                return {"id": "minecraft:water", "state": {"level": 0}}
            return {"id": "minecraft:stone" if xyz[1] < 64 else "minecraft:air"}
        if route == "use_bucket":
            assert params["operation"] == "pickup"
            self.actions.append(xyz)
            return {"postcondition_verified": True, "bucket_effect_verified": self.verified, "water_source_observed": False}
        pytest.fail(route)


@pytest.fixture
def pool(monkeypatch):
    monkeypatch.setattr(kit, "select_item", lambda *a, **kw: True)
    monkeypatch.setattr(kit, "goto", lambda *a, **kw: pytest.fail("unexpected movement"))
    return Pool()


@pytest.mark.parametrize("pool_exists,filled,verified", [(False, False, False), (True, False, True),
                                                        (True, True, False), (True, True, True)])
def test_fill_requires_a_pool_and_observed_inventory(pool, pool_exists, filled, verified):
    if not pool_exists:
        pool.water = {(1, 63, 1)}
    pool.filled, pool.verified = filled, verified
    assert kit._fill_bucket(pool) is (pool_exists and filled and verified)
    assert pool.actions == ([(1, 63, 1)] if pool_exists else [])


@pytest.mark.parametrize("state", [dict(is_on_ground=False), dict(eyes_in_water=True), dict(is_pathing=True),
                                   dict(health=5), dict(dimension="the_nether"), dict(is_dead=True)])
def test_no_fill_from_unsafe_state(pool, state):
    pool.live = state
    assert not kit._fill_bucket(pool)
    assert not pool.actions


@pytest.mark.parametrize("xyz,block", [((1, 64, 0), "water"), ((1, 65, 0), "lava"), ((1, 63, 0), "air"),
                                       ((1, 62, 1), "air"), ((0, 63, 1), "air")])
def test_no_fill_from_unverified_bank_or_nonrenewable_water(pool, xyz, block):
    pool.blocks[xyz] = {"id": "minecraft:" + block}
    assert not kit._fill_bucket(pool)
    assert not pool.actions


def test_no_legacy_key_pulse(pool):
    pool.capable = False
    assert not kit._fill_bucket(pool)
    assert not pool.actions


@pytest.mark.parametrize("arrival", ["dry", "wet", "wrong", "lost_source"])
def test_revalidate_dry_bank_and_pool_after_navigation(pool, arrival, monkeypatch):
    pool.pos = (1, 64, -3)

    def walk(client, *goal, route_guard, radius, **kw):
        assert goal == (1, 64, 0) and radius == 0
        assert route_guard(client.dispatch("get_state", {}))
        assert not route_guard(dict(client.dispatch("get_state", {}), eyes_in_water=True))
        if arrival != "wrong":
            pool.pos = goal
        if arrival == "wet":
            pool.blocks[goal] = {"id": "minecraft:water"}
        if arrival == "lost_source":
            pool.water.remove((0, 63, 1))
        return True

    monkeypatch.setattr(kit, "goto", walk)
    assert kit._fill_bucket(pool) is (arrival == "dry")
    assert len(pool.actions) == int(arrival == "dry")
