"""Offline portal transitions, interrupted returns, and pearl pickup evidence."""

from contextlib import nullcontext
from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from baritone_client.automator import warped_expedition as expedition
from baritone_client.common import pearl_telemetry
from baritone_client.common.tasks import PacingHoldRequired, PlayerDeathDetected
from tests.test_pack_pressure import pack

OW = expedition.OVERWORLD
NETHER = expedition.route.NETHER
HOME, ENTRY = (32, 70, 8), (37, 70, 8)
PORTAL, EXIT, SITE = (2, 68, 1), (3, 68, 1), (12, 68, 1)


def xyz(point):
    return dict(zip("xyz", point))


@pytest.fixture
def run(monkeypatch):
    live = dict(world_seed=12, world_name="example", block_position=xyz(HOME), dimension=OW,
                world_time=2400, is_raining=False, is_thundering=False, game_mode="survival",
                health=20, food_level=20, is_on_ground=True, is_dead=False, on_fire=False,
                eyes_in_water=False, is_pathing=False, path_calculating=False, has_gui=False)
    raw = pack(10)
    for slot in raw["inventory"][10:]:
        slot.update(id="minecraft:torch")
    raw["inventory"][10].update(id="minecraft:flint_and_steel")
    raw["inventory"][11].update(id="minecraft:cobblestone", count=37)
    raw["inventory"][12].update(id="minecraft:golden_helmet")
    raw["inventory"][13].update(id=expedition.PEARL, count=1)
    raw["inventory"][14].update(id="minecraft:bread", count=6)
    client = SimpleNamespace(transport=SimpleNamespace(
        dispatch=lambda method, params: {"get_state": live, "get_inventory": raw}[method]))
    scout = dict(empty_watches=2, dry=2)
    data = dict(base_location=HOME, pearl_scout=scout)
    state = SimpleNamespace(custom_data=data, get_locations=lambda _: dict(nether_portal=[
        dict(dimension=OW, **xyz(ENTRY)), dict(dimension=NETHER, **xyz(PORTAL))]))
    resources = Mock()
    data[expedition.SURVEY] = dict(world=expedition._identity(state, live), portal=list(PORTAL),
                                   center=list(SITE), at=999)
    resources.get_summary.return_value = {"inventory": {expedition.PEARL: 1}}
    r = SimpleNamespace(client=client, live=live, scout=scout, data=data, state=state, raw=raw,
                        events=[], checkpoints=[], crossings=[], now=1000, sites=[SITE])
    state.save_checkpoint = lambda inventory: r.checkpoints.append(deepcopy(data[expedition.KEY]))
    r.attempt = lambda: expedition.attempt(client, state, resources, 8)
    r.resume = lambda: expedition.resume(client, state)

    def emit(event, **fields):
        r.events.append(dict(event=event, **fields))

    def enter(client, entry, *, target_dimension, timeout):
        if target_dimension == NETHER:
            assert r.checkpoints[0]["active"] is True
            assert r.checkpoints[0]["before"] == 1
        r.crossings.append((entry, target_dimension))
        live.update(dimension=target_dimension, block_position=xyz(EXIT if target_dimension == NETHER else ENTRY))
        return True

    def walk(client, path):
        assert live["block_position"] == xyz(path[0])
        live.update(block_position=xyz(path[-1]))
        return True

    def gain(*args, **kwargs):
        raw["inventory"][13]["count"] += 1
        return "gained"

    def sleep(seconds):
        r.now += seconds

    patch = monkeypatch.setattr
    patch(expedition, "time", SimpleNamespace(time=lambda: r.now, monotonic=lambda: r.now, sleep=sleep))
    patch(expedition, "emit_diagnostic", emit)
    patch(pearl_telemetry, "emit_diagnostic", emit)
    patch(expedition.inventory, "_last_inventory", {})
    patch(expedition, "_enderman_safety_tick", lambda c: True)
    patch(expedition, "expedition_shield_status", lambda c: (True, "ready"))
    patch(expedition.pearl_armor_kit, "gaps", lambda c: {})
    patch(expedition.piglin_ward, "_wearing_ward", lambda c: True)
    patch(expedition.piglin_ward, "put_on_ward", Mock(return_value=True))
    patch(expedition.piglin_ward, "preserve_returned_ward", Mock())
    patch(expedition.nether, "_locate_portal_interior", lambda c, p: p)
    patch(expedition.nether, "enter_portal", Mock(side_effect=enter))
    patch(expedition.pearl_shelter, "movement_guard", lambda c: nullcontext())
    patch(expedition.pearl_shelter, "_safe", lambda c, p: True)
    patch(expedition.pearl_shelter, "_block", lambda c, p: expedition.route.PORTAL if p in (
        ENTRY, PORTAL) else "minecraft:air")
    blocks = {(x, 67, z): "minecraft:netherrack" for x in range(0, 16) for z in range(-2, 5)}
    blocks[(12, 67, 1)] = "minecraft:warped_nylium"
    blocks[PORTAL] = expedition.route.PORTAL
    blocks[2, 68, 2] = expedition.route.PORTAL
    patch(expedition.pearl_shelter, "_view", lambda c, radius: blocks)
    patch(expedition.pearl_sites, "sites", Mock(side_effect=lambda *a, **kw: r.sites))
    patch(expedition.route, "walk", Mock(side_effect=walk))
    patch(expedition.pearl_shelter, "prepare", Mock(return_value=SITE))
    patch(expedition.pearl_shelter, "covered", Mock(return_value=True))
    patch(expedition.pearl_combat, "_loot_guard", lambda *a: nullcontext())
    target = dict(id=7, distance=2.0)
    patch(expedition.pearl_combat, "scan_targets", Mock(return_value=([target], [target])))
    patch(expedition.pearl_combat, "engage", Mock(side_effect=gain))
    return r


def test_verified_round_trip_counts_pickup_and_saves_return_before_departure(run):
    assert run.attempt()
    assert run.crossings == [(ENTRY, NETHER), (PORTAL, OW)]
    assert run.data[expedition.KEY]["active"] is False
    assert run.scout == dict(empty_watches=0, dry=0)
    assert run.live["dimension"] == OW
    expedition.pearl_shelter.prepare.assert_called_once_with(run.client, run.state, SITE, warped=True)
    expedition.piglin_ward.preserve_returned_ward.assert_called_once_with(run.client)
    assert [e["gained"] for e in run.events if e["event"] == "pearl_hunt_end"] == [1]
    assert any(e.get("action") == "pickup" and e["pearls"] == 2 for e in run.events)


@pytest.mark.parametrize("fault", ["one_watch", "invalid_watches", "active", "cooldown",
                                    "night", "weak_identity", "nether", "off_base", "pending",
                                    "missing_lighter", "short_blocks", "full_pack", "missing_ward"])
def test_no_departure_without_verified_need_location_and_supplies(run, fault):
    items = run.raw["inventory"]
    if fault == "one_watch":
        run.scout["empty_watches"] = 1
    elif fault == "invalid_watches":
        run.scout["empty_watches"] = "2"
    elif fault == "active":
        run.data[expedition.KEY] = dict(active=True)
    elif fault == "cooldown":
        run.data[expedition.KEY] = dict(retry_at=run.now + 1)
    elif fault == "night":
        run.live["world_time"] = 16000
    elif fault == "weak_identity":
        run.live.pop("world_seed")
    elif fault == "nether":
        run.live["dimension"] = NETHER
    elif fault == "off_base":
        run.live["block_position"] = xyz((500, 70, 8))
    elif fault == "pending":
        expedition.pearl_recovery._pending(run.client, True)
    elif fault == "missing_lighter":
        items[10].update(id="minecraft:torch")
    elif fault == "short_blocks":
        items[11]["count"] = 36
    elif fault == "full_pack":
        items[9].update(id="minecraft:torch", count=1)
    else:
        items[12].update(id="minecraft:torch")
    assert run.attempt() is False
    assert not run.crossings
    expedition.piglin_ward.put_on_ward.assert_not_called()


def test_ward_failure_holds_before_travel(run):
    expedition.piglin_ward.put_on_ward.return_value = False
    with pytest.raises(PacingHoldRequired):
        run.attempt()
    assert not run.crossings
    assert run.data[expedition.KEY]["retry_at"] > run.now


@pytest.mark.parametrize("change", [dict(health=17), dict(food_level=17), dict(is_raining=True),
                                    dict(world_seed=22)])
def test_recheck_departure_after_ward_swap(run, change):
    def swap(*args, **kwargs):
        run.live.update(change)
        return True

    expedition.piglin_ward.put_on_ward.side_effect = swap
    with pytest.raises(PacingHoldRequired):
        run.attempt()
    assert not run.crossings and not run.checkpoints
    expedition.piglin_ward.preserve_returned_ward.assert_called_once_with(run.client)


def test_no_local_site_requires_new_survey(run):
    run.sites = []
    expedition.pearl_shelter._view(run.client, 17).pop((12, 67, 1))
    assert run.attempt()
    assert run.crossings == [(ENTRY, NETHER), (PORTAL, OW)]
    expedition.pearl_combat.scan_targets.assert_not_called()
    assert expedition.SURVEY not in run.data
    run.now += 10000
    assert not run.attempt()
    assert len(run.crossings) == 2


@pytest.mark.parametrize("fault", ["unverified_cover", "scan_failed", "dry_kill", "empty", "survey_error"])
def test_unproductive_scout_returns_without_credit_and_defers_retry(run, fault):
    if fault == "unverified_cover":
        expedition.pearl_shelter.covered.return_value = False
    elif fault == "scan_failed":
        expedition.pearl_combat.scan_targets.return_value = None
    elif fault == "dry_kill":
        expedition.pearl_combat.engage.side_effect = None
        expedition.pearl_combat.engage.return_value = "confirmed_kill"
    elif fault == "empty":
        expedition.pearl_combat.scan_targets.return_value = ([], [])
    else:
        expedition.pearl_sites.sites.side_effect = ValueError("bad snapshot")
    assert run.attempt()
    assert run.live["dimension"] == OW and run.scout["empty_watches"] == 2
    expected = {"unverified_cover": "safety_stop", "scan_failed": "scan_unavailable",
                "dry_kill": "confirmed_kill", "empty": "barren", "survey_error": "survey_error"}
    assert [e["reason"] for e in run.events if e.get("stage") == "return"] == [expected[fault]]
    if fault != "dry_kill":
        expedition.pearl_combat.engage.assert_not_called()
    assert not any(e.get("action") == "pickup" for e in run.events)
    assert not run.attempt()
    assert len(run.crossings) == 2


def test_interrupted_hunt_recovers_return_only(run):
    expedition.pearl_combat.scan_targets.side_effect = PlayerDeathDetected("interrupted")
    with pytest.raises(PlayerDeathDetected):
        run.attempt()
    assert run.data[expedition.KEY]["active"] and run.crossings == [(ENTRY, NETHER)]
    assert [e["reason"] for e in run.events if e["event"] == "pearl_hunt_end"] == ["PlayerDeathDetected"]
    with pytest.raises(PacingHoldRequired):
        run.resume()
    assert run.crossings == [(ENTRY, NETHER), (PORTAL, OW)]
    assert run.data[expedition.KEY]["active"] is False
    assert run.resume() is None
    expedition.pearl_sites.sites.assert_called_once()
    expedition.pearl_combat.scan_targets.assert_called_once()


def test_interrupted_build_descends_only_from_known_scaffold(run, monkeypatch):
    from baritone_client.common import warped_shelter

    def interrupt(*args, **kwargs):
        run.live.update(block_position=xyz((9, 69, 0)))
        raise PacingHoldRequired("build paused")

    def move(client, center, target):
        assert center == SITE and target == (10, 68, 0)
        run.live.update(block_position=xyz(target))
        return True

    monkeypatch.setattr(warped_shelter, "_move", move)
    expedition.pearl_shelter.prepare.side_effect = interrupt
    with pytest.raises(PacingHoldRequired, match="build paused"):
        run.attempt()
    with pytest.raises(PacingHoldRequired):
        run.resume()
    assert run.crossings == [(ENTRY, NETHER), (PORTAL, OW)]
    assert run.data[expedition.KEY]["active"] is False
    expedition.pearl_combat.scan_targets.assert_not_called()


@pytest.mark.parametrize("fault", ["wrong_world", "other_dimension", "too_far", "missing_portal",
                                    "path_blocked", "on_fire", "dead"])
def test_resume_with_bad_return_evidence_never_restarts_scout(run, monkeypatch, fault):
    trip = dict(active=True, world=expedition._identity(run.state, run.live), portal=list(PORTAL))
    run.data[expedition.KEY] = trip
    run.live.update(dimension=NETHER, block_position=xyz(SITE))
    if fault == "wrong_world":
        run.live["world_seed"] += 1
    elif fault == "other_dimension":
        run.live["dimension"] = "minecraft:the_end"
    elif fault == "too_far":
        run.live["block_position"] = xyz((200, 68, 1))
    elif fault == "missing_portal":
        monkeypatch.setattr(expedition.nether, "_locate_portal_interior", lambda *a: None)
    elif fault == "path_blocked":
        monkeypatch.setattr(expedition.pearl_shelter, "_view", lambda *a: {})
    else:
        run.live["on_fire" if fault == "on_fire" else "is_dead"] = True
    with pytest.raises(PlayerDeathDetected if fault == "dead" else PacingHoldRequired):
        run.resume()
    assert trip["active"] is True
    assert not run.crossings
    expedition.route.walk.assert_not_called()
    expedition.pearl_sites.sites.assert_not_called()
    expedition.piglin_ward.preserve_returned_ward.assert_not_called()


@pytest.mark.parametrize("fault", ["unknown_result", "wrong_world", "still_home"])
def test_outbound_transition_must_be_observed_before_any_scout(run, fault):
    def unverified(*args, **kwargs):
        if fault == "wrong_world":
            run.live.update(dimension=NETHER, world_seed=88, block_position=xyz(EXIT))
        return fault != "unknown_result"

    expedition.nether.enter_portal.side_effect = unverified
    with pytest.raises(PacingHoldRequired):
        run.attempt()
    assert run.data[expedition.KEY]["active"] is True
    expedition.pearl_sites.sites.assert_not_called()
    expedition.route.walk.assert_not_called()
    if fault != "wrong_world":
        with pytest.raises(PacingHoldRequired):
            run.resume()
        assert run.data[expedition.KEY]["active"] is False
        expedition.nether.enter_portal.assert_called_once()


@pytest.mark.parametrize("fault", ["wrong_world", "wrong_exit", "airborne", "pathing", "calculating"])
def test_overworld_return_needs_safe_arrival_evidence(run, fault):
    enter = expedition.nether.enter_portal.side_effect

    def arrive(*args, **kwargs):
        result = enter(*args, **kwargs)
        if kwargs["target_dimension"] == OW:
            run.live.update({
                "wrong_world": dict(world_seed=99),
                "wrong_exit": dict(block_position=xyz((500, 70, 12))),
                "airborne": dict(is_on_ground=False),
                "pathing": dict(is_pathing=True),
                "calculating": dict(path_calculating=True),
            }[fault])
        return result

    expedition.nether.enter_portal.side_effect = arrive
    with pytest.raises(PacingHoldRequired):
        run.attempt()
    assert run.data[expedition.KEY]["active"] is True
    assert run.scout["empty_watches"] == 2
    expedition.piglin_ward.preserve_returned_ward.assert_not_called()


def test_return_without_carried_pearl_does_not_clear_empty_watches(run):
    enter = expedition.nether.enter_portal.side_effect

    def lose_drop(*args, **kwargs):
        if kwargs["target_dimension"] == OW:
            run.raw["inventory"][13]["count"] = 1
        return enter(*args, **kwargs)

    expedition.nether.enter_portal.side_effect = lose_drop
    assert run.attempt()
    assert run.scout["empty_watches"] == 2
    assert run.data[expedition.KEY]["active"] is False


@pytest.mark.parametrize("can_step_out", [True, False])
def test_resume_in_portal_needs_verified_step_out_before_reentry(run, can_step_out):
    trip = dict(active=True, outbound=True, world=expedition._identity(run.state, run.live),
                portal=list(PORTAL), entry=list(ENTRY))
    run.data[expedition.KEY] = trip
    run.live.update(dimension=NETHER, block_position=xyz(PORTAL))
    if not can_step_out:
        expedition.route.walk.side_effect = None
        expedition.route.walk.return_value = False
    with pytest.raises(PacingHoldRequired):
        run.resume()
    assert expedition.route.walk.call_count == (2 if can_step_out else 1)
    assert run.crossings == ([(PORTAL, OW)] if can_step_out else [])
    assert trip["active"] == (not can_step_out)


@pytest.mark.parametrize("fault", ["stale", "wrong_portal", "missing", "different_world", "no_food"])
def test_no_blind_scouting_trip(run, fault):
    survey = run.data[expedition.SURVEY]
    if fault == "stale":
        run.now += 86400
    elif fault == "wrong_portal":
        survey["portal"][0] += 1
    elif fault == "missing":
        del run.data[expedition.SURVEY]
    elif fault == "different_world":
        survey["world"] = "unknown"
    else:
        run.raw["inventory"][14]["count"] = 5
    assert not run.attempt()
    assert not run.crossings


def test_regular_nether_visit_can_discover_supported_site(run):
    del run.data[expedition.SURVEY]
    run.live.update(dimension=NETHER, block_position=xyz(EXIT))
    expedition.observe_portal(run.client, run.state, PORTAL)
    assert run.data[expedition.SURVEY]["center"] == list(SITE)
    blocks = expedition.pearl_shelter._view(run.client, 17)
    blocks.pop((3, 67, 2))
    blocks[3, 66, 2] = "minecraft:netherrack"
    expedition.observe_portal(run.client, run.state, PORTAL)
    assert expedition.SURVEY not in run.data
    assert not run.crossings
