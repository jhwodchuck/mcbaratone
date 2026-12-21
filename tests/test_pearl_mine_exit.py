"""A pending mine return takes precedence over generic End preparation ascent."""

from types import SimpleNamespace

import pytest

from baritone_client.automator import armor_upkeep, base_wall, pearl_armor, pearl_armor_kit
from baritone_client.common import food_workstation, navigation, pearl_egress, tunnel_miner
from tests.test_tunnel_miner import _open_spine, world  # noqa: F401

HOME = (0, 70, 0)
WALL = (-14, -14, 14, 14, 70)
ROUTE = [(x, 70 - x, 0) for x in range(19)]


@pytest.fixture
def recovery(world, monkeypatch):
    record = dict(spine=[list(p) for p in ROUTE], return_pending=True)
    run = SimpleNamespace(custom_data=dict(iron_stockpile=record, base_location=HOME, pearl_ascent_pending=True))
    _open_spine(world, ROUTE)
    world.pos = (18, 52, 1)
    for y in (52, 53):
        world.blocks.pop((18, y, 1), None)
    world.state_extra = dict(is_on_ground=True, path_calculating=False, game_mode="survival",
                             on_fire=False, eyes_in_water=False, has_gui=False, is_using_item=False)
    events = []
    moves = []

    def dispatch(route, payload):
        assert route not in ("dig_block", "find_blocks")
        result = world.dispatch(route, payload)
        if route == "get_block":
            result["loaded"] = True
        return result

    def walk(client, x, y, z, **kwargs):
        assert world.allow_break == "false"
        moves.append((x, y, z))
        return world.goto(client, x, y, z, **kwargs)

    monkeypatch.setattr(world.transport, "dispatch", dispatch)
    monkeypatch.setattr(navigation, "goto", walk)
    monkeypatch.setattr(food_workstation, "_fresh_safe_position", lambda *a, **k: world.pos)
    monkeypatch.setattr(base_wall, "wall_bounds", lambda _: WALL)
    monkeypatch.setattr(armor_upkeep, "worn_out_pieces", lambda _: [])
    monkeypatch.setattr(pearl_armor_kit, "gaps", lambda _: {})
    monkeypatch.setattr(pearl_egress, "emit_diagnostic", lambda event, **k: events.append(k))
    return SimpleNamespace(client=world, record=record, run=run, events=events, moves=moves,
                           go=lambda: pearl_armor.prepare_home_armor(world, run))


@pytest.mark.parametrize("on_route", [True, False])
def test_end_phase_returns_on_verified_stairs_without_digging(recovery, on_route):
    if on_route:
        recovery.client.pos = ROUTE[-1]
    assert recovery.go()
    assert recovery.moves == list(reversed(ROUTE[:-1] if on_route else ROUTE))
    assert recovery.client.pos == HOME and recovery.client.allow_break == "true"
    assert not recovery.client.dug and not recovery.record.get("return_pending")
    assert not recovery.run.custom_data.get("pearl_ascent_pending")
    assert recovery.events[-1]["reason"] == "tunnel_verified"
    assert recovery.events[-1]["success"] is True


@pytest.mark.parametrize("fault", ["wet", "support", "moving", "setting", "hostile", "invalid", "wall"])
def test_do_not_start_a_second_route_after_refusal(recovery, fault, monkeypatch):
    client = recovery.client
    if fault == "wet":
        client.blocks[client.pos] = "minecraft:water"
    if fault == "support":
        client.blocks.pop((18, 51, 0))
    if fault == "moving":
        client.pathing = True
    if fault == "setting":
        client.never_apply_allow_break = True
    if fault == "hostile":
        client.entities = [dict(type="minecraft:creeper", distance=2)]
    if fault == "invalid":
        recovery.record["spine"][2] = [True, 68, 0]
    if fault == "wall":
        monkeypatch.setattr(base_wall, "wall_bounds", lambda _: None)
    assert not recovery.go()
    assert not recovery.moves and not client.dug
    assert recovery.run.custom_data["pearl_ascent_pending"]
    assert recovery.events[-1]["success"] is False


def test_transient_interruptions_keep_route_and_progress_resets_budget(recovery, monkeypatch):
    stops = iter([18, 18, 18, 6, 6, 0])

    def retreat(miner):
        i = next(stops)
        recovery.client.pos = ROUTE[i]
        miner.stats.retreat_reason = "could not rejoin the tunnel after defence"
        return i == 0

    monkeypatch.setattr(tunnel_miner.TunnelMiner, "retreat", retreat)
    for retries in (0, 1, 2, 0, 1):
        assert not recovery.go()
        assert recovery.record["return_pending"] and recovery.record["return_attempts"] == retries
    assert recovery.go()
    assert not recovery.record.get("return_pending")


def test_a_false_arrival_never_credits_recovery(recovery, monkeypatch):
    monkeypatch.setattr(tunnel_miner.TunnelMiner, "retreat", lambda _: True)
    assert not recovery.go()
    assert recovery.events[-1]["reason"] == "tunnel_unverified"


def test_home_respawn_clears_both_return_flags_without_travel(recovery):
    recovery.client.pos = HOME
    assert recovery.go()
    assert not recovery.record.get("return_pending")
    assert not recovery.run.custom_data.get("pearl_ascent_pending")
    assert not recovery.moves


@pytest.mark.parametrize("invalid", [True, False])
def test_clear_inapplicable_route_before_testing_tunnel_floor(recovery, monkeypatch, invalid):
    if invalid:
        recovery.record["spine"] = []
    else:
        recovery.client.pos = (18, 52, 15)
    monkeypatch.setattr(pearl_egress.pearl_recovery, "_block",
                        lambda *_: pytest.fail("irrelevant tunnel floor check"))
    monkeypatch.setattr(pearl_egress, "_landing", lambda *_: None)
    assert not recovery.go()
    assert not recovery.record.get("return_pending") and not recovery.moves
    assert recovery.events[-1]["reason"] == ("tunnel_exhausted" if invalid else "no_loaded_landing")
