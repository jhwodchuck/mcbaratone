"""Nether completion needs an observed portal on the player's current side."""

from types import SimpleNamespace

import pytest

from baritone_client.automator.phase_verifier import PhaseVerifier
from baritone_client.automator.state_manager import Phase, StateManager
from baritone_client.common.tasks import PlayerDeathDetected, SurvivalRecoveryRequired, TaskResult


def saved(x=0, dimension="overworld", **extra):
    return dict(x=x, y=64, z=0, dimension=dimension, **extra)


def portal(axis="x", **extra):
    return dict(id="minecraft:nether_portal", loaded=True, state={"axis": axis}) | extra


@pytest.fixture
def world(tmp_path):
    state = StateManager(checkpoint_dir=tmp_path)
    locations = [saved()]
    state.custom_data.update(locations={"nether_portal": locations, "nether_fortress": [saved()]})
    w = SimpleNamespace(state=state, blocks={}, reads=[], locations=locations, dimension="minecraft:overworld",
                        rods=6, next_dimension=None, payload={})

    def dispatch(route, payload):
        if route == "get_state":
            if getattr(w, "interrupt", None):
                raise w.interrupt
            return {"dimension": (w.next_dimension if w.reads and w.next_dimension else w.dimension)}
        assert route == "get_block"
        pos = tuple(payload[k] for k in "xyz")
        w.reads.append(pos)
        value = w.blocks.get(pos, {"id": "minecraft:air", "loaded": True})
        if isinstance(value, Exception):
            raise value
        return value

    client = SimpleNamespace(transport=SimpleNamespace(dispatch=dispatch))
    resources = SimpleNamespace(refresh_inventory=lambda: {"minecraft:blaze_rod": w.rods})
    verifier = PhaseVerifier(client, resources, state)
    w.verify = lambda: verifier.verify(Phase.NETHER_AND_BLAZE, TaskResult.ok("done", **w.payload))
    return w


@pytest.mark.parametrize("offset,axis", [
    ((0, 64, 0), "x"), ((0, 65, 0), "z"), ((1, 65, 0), "x"),
    ((-1, 65, 0), "x"), ((0, 65, -1), "z"), ((0, 65, 1), "z"),
    ((0, 63, 1), "z"), ((-1, 63, 0), "x"),
])
def test_adopted_interior_and_frame_corners(world, offset, axis):
    world.blocks[offset] = {"data": portal(axis)}
    assert world.verify().success


def test_live_nether_only_uses_return_candidates(world):
    world.dimension = "minecraft:the_nether"
    world.locations.extend([saved(40, "the_nether"), saved(70, "minecraft:the_nether")])
    world.blocks[(0, 64, 0)] = portal()
    world.blocks[(40, 64, 0)] = TimeoutError()
    world.blocks[(70, 64, 0)] = portal()
    assert world.verify().success
    assert (0, 64, 0) not in world.reads


@pytest.mark.parametrize("dimension", ["minecraft:the_end", "some:overworld", None, "the_nether"])
def test_other_dimension_never_proves_portal(world, dimension):
    world.dimension = dimension
    world.blocks[(0, 64, 0)] = portal()
    assert not world.verify().success and not world.reads


@pytest.mark.parametrize("block", [
    portal(loaded=False), portal(success=False), portal(error="timeout"), {"success": False, "data": portal()},
    portal(id="minecraft:obsidian"), portal(id="minecraft:fire"), portal(id="minecraft:end_portal"),
    portal("z"), portal(state={}), TimeoutError(),
])
def test_frame_or_invalid_observation_does_not_pass(world, block):
    world.blocks[(1, 65, 0)] = block
    assert not world.verify().success


def test_unloaded_marked_unreadable(world):
    world.blocks[(0, 64, 0)] = portal(loaded=False)
    assert world.verify().evidence_unreadable


def test_dimension_change_invalidates_hit(world):
    world.blocks[(0, 64, 0)] = portal()
    world.next_dimension = "minecraft:the_nether"
    assert not world.verify().success


def test_alternates_and_legacy_location(world):
    world.locations[:] = [None, saved(x=True), saved(40)]
    world.state.custom_data["nether_portal"] = saved(60)
    world.blocks[(60, 64, 0)] = portal()
    assert world.verify().success


def test_only_saved_pair_counts_and_other_gates_still_apply(world):
    world.locations.clear()
    world.payload = {"portal_pair": [saved()]}
    world.blocks[(0, 64, 0)] = portal()
    assert not world.verify().success
    world.state.record_phase_payload(Phase.NETHER_AND_BLAZE, world.payload)
    assert world.verify().success
    world.rods = 5
    assert not world.verify().success


@pytest.mark.parametrize("interrupt", [PlayerDeathDetected, SurvivalRecoveryRequired])
def test_interrupt_stops_before_next_candidate(world, interrupt):
    world.locations.append(saved(30))
    world.blocks[(0, 64, 0)] = interrupt("interrupted")
    world.blocks[(30, 64, 0)] = portal()
    with pytest.raises(interrupt):
        world.verify()
    assert world.reads == [(0, 64, 0)]


@pytest.mark.parametrize("interrupt", [PlayerDeathDetected, SurvivalRecoveryRequired])
def test_interrupt_during_evidence_capture_propagates(world, interrupt):
    world.interrupt = interrupt("interrupted")
    with pytest.raises(interrupt):
        world.verify()
    assert not world.reads
