"""Offline coverage for the read-only fortress shelter survey (placeholder coordinates)."""

import json
import math
from types import SimpleNamespace

import pytest

from baritone_client.common import fortress_shelter, nether_site
from baritone_client.common.fortress_recovery import BlazeApproachRecovery
from baritone_client.common.fortress_shelter import KEY, load_record, survey_shelter
from baritone_client.common.nether_site import Site
from baritone_client.common.tasks import PlayerDeathDetected, SurvivalRecoveryRequired
from baritone_client.world_identity import WorldIdentity

NETHERRACK = "minecraft:netherrack"
HERE = (0, 65, 0)
SPAWNER = (0, 65, 24)
SNAPSHOT = {"dimension": "minecraft:the_nether", "difficulty": "normal",
            "block_position": {"x": 0, "y": 65, "z": 0}}
READ_ROUTES = {"get_state", "get_entities", "get_view", "get_inventory"}
NOW = 50_000.0


def _shelf(y=64, extent=12):
    return [{"x": x, "y": y, "z": z, "id": NETHERRACK}
            for x in range(-extent, extent + 1) for z in range(-extent, extent + 1)]


def _recovery(data=None, seed=18):
    state = SimpleNamespace(bound_world_identity=WorldIdentity(seed=seed),
                            custom_data={} if data is None else data)
    return BlazeApproachRecovery(state, SNAPSHOT)


class _Bridge:
    def __init__(self, *, voxels=None, carried=None, entities=(), entity_error=None, **state):
        self.routes = []
        self.entity_error = entity_error
        self.voxels = _shelf() if voxels is None else voxels
        self.carried = {"minecraft:cobblestone": 64} if carried is None else carried
        self.entities = list(entities)
        self.state = {**SNAPSHOT, "health": 20.0, "food_level": 20, **state}
        self.transport = SimpleNamespace(dispatch=self.dispatch)

    def dispatch(self, route, payload):
        self.routes.append(route)
        assert route in READ_ROUTES, route
        if route == "get_state":
            return dict(self.state)
        if route == "get_entities":
            if isinstance(self.entity_error, Exception):
                raise self.entity_error
            return {"error": self.entity_error} if self.entity_error else {"entities": self.entities}
        if route == "get_view":
            assert payload == {"radius": 12}
            return {"voxels": self.voxels}
        return {"inventory": [{"slot": slot, "id": item, "count": count}
                              for slot, (item, count) in enumerate(self.carried.items())]}


@pytest.fixture
def events(monkeypatch):
    seen = []
    monkeypatch.setattr(fortress_shelter, "emit_diagnostic", lambda event, **fields: seen.append((event, fields)))
    return seen


def _at(x, y, z):
    return {"block_position": {"x": x, "y": y, "z": z}}


@pytest.mark.parametrize("case, state, routes, skip", [
    ("no_recovery", {}, [], None),
    ("no_data", {}, [], None),
    ("overworld", {"dimension": "minecraft:overworld"}, ["get_state"], None),
    ("vitals", {"health": 12.0}, ["get_state"], "vitals"),
    ("food", {"food_level": 10}, ["get_state"], "vitals"),
    ("no_health", {"health": None}, ["get_state"], "vitals"),
    ("bad_food", {"food_level": "x"}, ["get_state"], "vitals"),
    ("threats", {}, ["get_state", "get_entities"], "threats"),
    ("entity_read_fails", {}, ["get_state", "get_entities"], "threats"),
    ("entity_read_errors", {}, ["get_state", "get_entities"], "threats"),
])
def test_gates_never_read_the_view(case, state, routes, skip, events):
    recovery = _recovery()
    entities = [{"type": "minecraft:wither_skeleton", "distance": 6, "health": 20,
                 "position": {"x": 6, "y": 65, "z": 0}}] if case == "threats" else []
    error = {"entity_read_fails": RuntimeError("bridge down"), "entity_read_errors": "timeout"}.get(case)
    client = _Bridge(entities=entities, entity_error=error, **state)
    target = {"no_recovery": None, "no_data": SimpleNamespace(data=None, world=None)}.get(case, recovery)
    assert survey_shelter(client, target, SPAWNER, now=NOW) is None
    assert client.routes == routes
    entry = recovery.data.get(KEY, {}).get("shelters", {}).get("0,65,24")
    if skip is None:
        assert entry is None and not events
        return
    assert entry["skips"][skip] == 1 and entry["next_survey_at"] == NOW + 300 and entry["surveys"] == 0
    assert events == [("fortress_shelter_survey_skipped", {"spawner": list(SPAWNER), "reason": skip})]
    # Backing off: no bridge call at all until the skip expires.
    assert survey_shelter(client, recovery, SPAWNER, now=NOW + 299) is None
    assert client.routes == routes


@pytest.mark.parametrize("position", [(0, 65, 13), (0, 65, -15), (0, 96, 0), (30, 65, 0)])
def test_out_of_range_skips_without_backing_off(position, events):
    """Too near or too far from the spawner for any candidate to fall in its band."""
    recovery = _recovery()
    client = _Bridge(**_at(*position))
    assert survey_shelter(client, recovery, SPAWNER, now=NOW) is None
    assert client.routes == ["get_state"]
    entry = recovery.data[KEY]["shelters"]["0,65,24"]
    assert entry["skips"]["out_of_range"] == 1 and entry["next_survey_at"] == 0.0
    assert events == [("fortress_shelter_survey_skipped", {"spawner": list(SPAWNER), "reason": "out_of_range"})]
    # The camp moves on; a survey from bunker range a moment later still looks.
    assert survey_shelter(_Bridge(), recovery, SPAWNER, now=NOW + 5) is not None


def test_a_survey_from_a_blaze_drop_spot_in_range_finds_a_site(events):
    """Kills happen inside the spawner's fight radius; one 20 m out can still see a site."""
    recovery = _recovery()
    client = _Bridge(**_at(0, 65, 4))
    site = survey_shelter(client, recovery, SPAWNER, now=NOW)
    assert site is not None and nether_site.SPAWNER_MIN <= site.spawner_distance <= nether_site.SPAWNER_MAX
    assert recovery.data[KEY]["shelters"]["0,65,24"]["skips"]["out_of_range"] == 0


def test_survey_reads_only_and_records_the_site(events, capsys):
    recovery = _recovery()
    client = _Bridge()
    site = survey_shelter(client, recovery, SPAWNER, now=NOW)
    assert site is not None and site.facing == "north"
    assert set(client.routes) <= READ_ROUTES and client.routes[0] == "get_state"
    assert client.routes.count("get_view") == 1
    record = recovery.data[KEY]
    assert record["world"] == recovery.world and record["version"] == 1
    entry = record["shelters"]["0,65,24"]
    assert entry["last_result"] == "site" and entry["surveys"] == 1
    assert entry["next_survey_at"] == NOW + 1800
    assert entry["site"]["confirmations"] == 1 and entry["site"]["need"] == {"shell": 37, "fill": 0}
    assert "structures" not in recovery.data and "locations" not in recovery.data
    out = capsys.readouterr().out
    assert "FORTRESS SHELTER: site for spawner (0,65,24)" in out
    assert "facing north, 24.0 m out, 0 fills, 37/37 shell blocks" in out
    assert "carrying 0 polished, 64 cobblestone; would use cobblestone) [confirmed 1x]" in out
    (event, fields), = events
    assert event == "fortress_shelter_plan"
    assert set(fields) == {
        "spawner", "result", "origin", "facing", "fills", "spawner_distance", "shell_present", "need",
        "carried", "would_use", "confirmations", "rejects", "floor_columns", "voxels", "seconds",
    }
    assert fields["result"] == "site" and fields["would_use"] == "minecraft:cobblestone"
    # Not due again for half an hour.
    assert survey_shelter(client, recovery, SPAWNER, now=NOW + 60) is None
    assert client.routes.count("get_view") == 1


def test_confirmations_count_the_same_site_and_reset_on_another(events, capsys):
    recovery = _recovery()
    survey_shelter(_Bridge(), recovery, SPAWNER, now=NOW)
    survey_shelter(_Bridge(), recovery, SPAWNER, now=NOW + 1801)
    first = recovery.data[KEY]["shelters"]["0,65,24"]["site"]
    assert first["confirmations"] == 2 and first["found_at"] == NOW
    lava = _shelf() + [{"x": 0, "y": 65, "z": -5, "id": "minecraft:lava"}]
    survey_shelter(_Bridge(voxels=lava), recovery, SPAWNER, now=NOW + 3602)
    moved = recovery.data[KEY]["shelters"]["0,65,24"]["site"]
    assert moved["origin"] != first["origin"] and moved["confirmations"] == 1
    assert survey_shelter(_Bridge(voxels=[]), recovery, SPAWNER, now=NOW + 5403) is None
    entry = recovery.data[KEY]["shelters"]["0,65,24"]
    assert entry["last_result"] == "no_site" and entry["site"]["invalidated_at"] == NOW + 5403
    assert entry["rejects"]
    assert "FORTRESS SHELTER: no site for spawner (0,65,24) from (0,65,0)" in capsys.readouterr().out


def test_a_site_seen_again_after_an_invalidating_survey_starts_over(events):
    recovery = _recovery()
    survey_shelter(_Bridge(), recovery, SPAWNER, now=NOW)
    survey_shelter(_Bridge(voxels=[]), recovery, SPAWNER, now=NOW + 1801)
    assert recovery.data[KEY]["shelters"]["0,65,24"]["site"]["invalidated_at"] == NOW + 1801
    survey_shelter(_Bridge(), recovery, SPAWNER, now=NOW + 3602)
    data = json.loads(json.dumps(recovery.data))
    site = load_record(data, recovery.world)["shelters"]["0,65,24"]["site"]
    assert site["confirmations"] == 1 and "invalidated_at" not in site and site["found_at"] == NOW + 3602


def test_the_same_origin_facing_another_way_is_another_site(events, monkeypatch):
    sites = iter([Site((-1, 64, -2), "north", (), 24.0, 0, (0, 65, 0), (0, 65, -3)),
                  Site((-1, 64, -2), "west", (), 24.0, 0, (1, 65, -3), (-2, 65, -3))])
    monkeypatch.setattr(nether_site, "choose_shelter_site", lambda *_a, **_k: (next(sites), {}))
    recovery = _recovery()
    survey_shelter(_Bridge(), recovery, SPAWNER, now=NOW)
    survey_shelter(_Bridge(), recovery, SPAWNER, now=NOW + 1801)
    site = recovery.data[KEY]["shelters"]["0,65,24"]["site"]
    assert site["facing"] == "west" and site["confirmations"] == 1


def test_record_round_trips_and_is_bound_to_its_world(events):
    recovery = _recovery()
    survey_shelter(_Bridge(), recovery, SPAWNER, now=NOW)
    data = json.loads(json.dumps(recovery.data))
    assert load_record(data, recovery.world) == recovery.data[KEY]
    other = _recovery(data, seed=19)
    assert other.world != recovery.world
    assert load_record(data, other.world)["shelters"] == {}
    stale = dict(data[KEY], version=2)
    assert load_record({KEY: stale}, recovery.world)["shelters"] == {}


def _copy(row, **changes):
    return dict(json.loads(json.dumps(row)), **changes)


def _bad(good, key, stamp, *, spawner=None, site=None, drop=(), **changes):
    """A copy of ``good`` stored under ``key`` and newer than every good row, with one defect."""
    row = _copy(good, spawner=spawner or [int(v) for v in key.split(",")], last_survey_at=stamp, **changes)
    row["site"].update(site or {})
    for name in drop:
        del row["site"][name]
    return row


def test_malformed_rows_are_dropped_and_eight_kept(events):
    recovery = _recovery()
    survey_shelter(_Bridge(), recovery, SPAWNER, now=NOW)
    good = recovery.data[KEY]["shelters"]["0,65,24"]
    rows = {f"{100 + index},65,0": _copy(good, spawner=[100 + index, 65, 0], last_survey_at=NOW + index)
            for index in range(10)}
    newest = iter(range(int(NOW) + 100, int(NOW) + 200))
    bad = {
        "1,65,0": _bad(good, "1,65,0", next(newest), spawner=[1.5, 65, 0]),
        "7,65,0": _bad(good, "7,65,0", next(newest), spawner=[8, 65, 0]),
        "2,65,0": _bad(good, "2,65,0", next(newest), next_survey_at=math.nan),
        "3,65,0": _bad(good, "3,65,0", next(newest), site={"facing": "up"}),
        "4,65,0": _bad(good, "4,65,0", next(newest), drop=("need",)),
        "9,65,0": _bad(good, "9,65,0", next(newest), site={"invalidated_at": math.nan}),
        "10,65,0": _bad(good, "10,65,0", next(newest), site={"fills": [[0, 64, 0]] * 3}),
        "11,65,0": _bad(good, "11,65,0", next(newest), site={"origin": [0, 64.5, 0]}),
        "12,65,0": _bad(good, "12,65,0", next(newest), skips={"vitals": 1}),
        "5,65,0": _bad(good, "5,65,0", math.inf),
        "6,65,0": "not a row",
    }
    rows.update(bad)
    record = load_record({KEY: dict(recovery.data[KEY], shelters=rows)}, recovery.world)
    assert sorted(record["shelters"]) == sorted(f"{100 + index},65,0" for index in range(2, 10))
    # Each bad row, beside one good row, is dropped on its own account.
    for key, row in bad.items():
        alone = load_record({KEY: dict(recovery.data[KEY], shelters={key: row, "100,65,0": rows["100,65,0"]})},
                            recovery.world)
        assert list(alone["shelters"]) == ["100,65,0"], key


def test_a_new_spawner_survey_outranks_the_oldest_of_eight(events):
    recovery = _recovery()
    survey_shelter(_Bridge(), recovery, SPAWNER, now=NOW)
    good = recovery.data[KEY]["shelters"].pop("0,65,24")
    recovery.data[KEY]["shelters"] = {
        f"{100 + index},65,0": _copy(good, spawner=[100 + index, 65, 0], last_survey_at=NOW + index)
        for index in range(8)}
    new = (0, 65, -24)
    assert survey_shelter(_Bridge(health=10.0), recovery, new, now=NOW + 60) is None
    shelters = recovery.data[KEY]["shelters"]
    assert len(shelters) == 8 and "100,65,0" not in shelters
    assert shelters["0,65,-24"]["skips"]["vitals"] == 1 and shelters["0,65,-24"]["next_survey_at"] == NOW + 360


def test_would_use_prefers_carried_polished_deepslate(events):
    carried = fortress_shelter.carried_stone({"minecraft:polished_deepslate": 40, "minecraft:cobblestone": 64,
                                              "minecraft:polished_andesite": 64})
    assert fortress_shelter.would_use(carried, 37) == "minecraft:polished_deepslate"
    assert fortress_shelter.would_use(carried, 41) == "minecraft:polished_andesite"
    assert fortress_shelter.would_use({"minecraft:polished_deepslate": 3}, 37) == "minecraft:cobblestone"
    recovery = _recovery()
    survey_shelter(_Bridge(carried={"minecraft:polished_deepslate": 40}), recovery, SPAWNER, now=NOW)
    assert events[-1][1]["would_use"] == "minecraft:polished_deepslate"


@pytest.mark.parametrize("error, escapes", [
    (RuntimeError("bridge hiccup"), False),
    (PlayerDeathDetected("slain"), True),
    (SurvivalRecoveryRequired("starving"), True),
])
def test_only_death_and_survival_interrupts_escape(error, escapes, monkeypatch):
    def broken(*_args):
        raise error

    monkeypatch.setattr(fortress_shelter, "_survey", broken)
    if escapes:
        with pytest.raises(type(error)):
            survey_shelter(_Bridge(), _recovery(), SPAWNER, now=NOW)
    else:
        assert survey_shelter(_Bridge(), _recovery(), SPAWNER, now=NOW) is None
