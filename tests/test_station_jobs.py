"""Exercise the controller through the real guarded helpers on simulated menus."""

from copy import deepcopy
from types import SimpleNamespace

import pytest

from baritone_client.automator import station_jobs as jobs
from baritone_client.automator.adaptive_scheduler import GameSignals
from baritone_client.automator.local_opportunity import OpportunityKind
from baritone_client.observability import _mining_gates

MC = "minecraft:"
HOME = (2, 65, 3)
PICK = MC + "iron_pickaxe"


def stack(item="air", count=0, **extra):
    return dict(id=MC + item, count=count, **extra)


def bottle(name):
    return stack("potion", 1, components={"minecraft:potion_contents": {
        "id": MC + name, "custom_effects": False, "effects": []}})


def offers():
    return [dict(index=i, clue=MC + clue, clue_level=i + 1, level_cost=i + 1,
                 required_level=10 * (i + 1), lapis_cost=i + 1, available=True)
            for i, clue in enumerate(("efficiency", "fortune", "silk_touch"))]


class Menu:
    def __init__(self, kind):
        self.transport = self
        self.kind = kind
        self.sync = 0
        self.cursor = stack()
        self.fuel = 0
        self.xp = 40
        self.actions = []
        self.pack = [stack("iron_pickaxe", 1, plain_for_repair=True, damage=12,
                           max_damage=250, enchantments=[]), stack("lapis_lazuli", 9)]
        if kind == "brewing":
            self.pack += [bottle("water"), stack("nether_wart", 3), stack("magma_cream", 2),
                          stack("blaze_powder", 13)]
        self.pack += [stack() for _ in range(36 - len(self.pack))]
        self.top = [stack() for _ in range(5 if kind == "brewing" else 2)]
        self.version = 1
        self.running = None
        self.choices = offers()

    def screen(self):
        rows = self.top + self.pack if self.sync else [stack()] * 9 + self.pack + [stack()]
        data = dict(type="InventoryMenu", slots=[dict(row, slot=i) for i, row in enumerate(rows)],
                    cursor=self.cursor, cursor_empty=not self.cursor["count"], total_slots=len(rows),
                    sync_id=self.sync, workstation_token=str(self.version))
        if self.kind == "brewing":
            previews = [dict(slot=0, can_mix=True, preview=self.running)] if self.running else []
            data["brewing"] = dict(fuel=self.fuel, ticks_remaining=100 if self.running else 0,
                                   bottles=previews, ingredient_candidates=[8, 9])
            if self.running and not self.cursor["count"]:
                self.top[0], self.top[3] = self.running, stack()
                self.running = None
                self.fuel -= 1
                self.version += 1
        else:
            data["enchanting"] = dict(player_level=self.xp, lapis=self.top[1]["count"], offers=self.choices)
        return deepcopy(data)

    def dispatch(self, route, params):
        if route == "get_version":
            return {"capabilities": {self.kind + "_v1": True, "workstation_click_guard_v1": True}}
        if route == "get_state":
            return dict(health=20, food_level=20, world_time=3000, dimension=MC + "overworld", is_pathing=False,
                        is_dead=False, is_on_ground=True, block_position=dict(zip("xyz", HOME)))
        if route == "get_screen":
            return self.screen()
        if route == "get_block":
            return {"id": jobs.STATIONS[self.kind]}
        if route == "find_blocks":
            return dict(dimension=MC + "overworld", complete=True,
                        found=[dict(x=2, y=65, z=4, block=jobs.STATIONS[self.kind])])
        self.actions.append(route)
        if route == "interact_block":
            self.sync = 4
            return {}
        if route == "close_screen":
            if self.kind == "enchanting":
                for i in range(2):
                    if self.top[i]["count"]:
                        self.pack[i] = self.top[i]
            self.sync = 0
            return {}
        assert params["sync_id"] == self.sync and params["workstation_token"] == str(self.version)
        self.version += 1
        if route == "select_enchantment":
            index = params["index"]
            offer = self.choices[index]
            self.xp -= index + 1
            self.top[1]["count"] -= index + 1
            self.top[0].update(enchantments=[dict(id=offer["clue"], level=offer["clue_level"])])
            return dict(sync_id=4, offer=offer, postcondition_verified=True, enchanted=True)
        assert route == "inventory_click"
        i = params["slot"]
        j = i - len(self.top)
        if params["type"] == "QUICK_MOVE":
            if j >= 0:
                dest = int(self.pack[j]["id"] == jobs.LAPIS)
                self.top[dest], self.pack[j] = self.pack[j], stack()
            else:
                self.pack[next(k for k, row in enumerate(self.pack) if not row["count"])] = self.top[i]
                self.top[i] = stack()
        elif j >= 0:
            self.cursor, self.pack[j] = self.pack[j], self.cursor
        else:
            assert params["button"] == 1
            if i == 4:
                self.fuel = 20
            else:
                self.top[i] = dict(self.cursor, count=1)
                self.running = bottle("awkward" if self.cursor["id"] == jobs.WART else "fire_resistance")
            self.cursor["count"] -= 1
            if not self.cursor["count"]:
                self.cursor = stack()
        return dict(clicked=True, postcondition_verified=True)


def choose(client, ready=True, **changes):
    signals = dict(observed=True, entities_observed=True, dimension=MC + "overworld",
                   health=20, food=20, position=HOME, experience_level=client.xp,
                   inventory={s["id"]: s["count"] for s in client.pack})
    state = SimpleNamespace(custom_data=dict(base_location=HOME))
    trace = SimpleNamespace(station_gate={})
    job = jobs.select(client, state, GameSignals(**{**signals, **changes}), ready, trace)
    return state, job, _mining_gates(trace.station_gate)


@pytest.fixture(autouse=True)
def nearby(monkeypatch):
    monkeypatch.setattr(jobs, "approach_container", lambda *_: True)
    monkeypatch.setattr(jobs, "get_nearby_entities", lambda *a, **kw: [])


@pytest.mark.parametrize("kind", ["brewing", "enchanting"])
def test_verified_visit(kind):
    from baritone_client.common.crafting_stations import run_station

    client = Menu(kind)
    state, job, gates = choose(client)
    assert job.kind == OpportunityKind.WORKSTATION and gates[kind]["reason"] == "offered"
    result = run_station(client, jobs.station_for_job(job), action="visit", state=state, job=job)
    assert result[0] and result[2:] == (0, 1), result
    assert not client.sync and not client.cursor["count"]
    if kind == "brewing":
        assert bottle("fire_resistance") in client.pack
        assert jobs.count(client.pack, jobs.POWDER) == 12
        assert jobs.count(client.pack, jobs.WART) == 2
        assert jobs.count(client.pack, MC + "magma_cream") == 1
        assert not jobs.brew_plan(client.pack)
    else:
        assert client.xp == 38 and jobs.count(client.pack, jobs.LAPIS) == 7
        assert client.pack[0]["enchantments"][0]["id"] == MC + "fortune"
        assert not jobs.tool(client.pack)


def test_reserves_and_safety():
    client = Menu("enchanting")
    for params in (dict(health=12), dict(nearby_hostiles=1), dict(ready=False), dict(position=(90, 70, 0)),
                   dict(experience_level=30), dict(inventory={jobs.LAPIS: 3})):
        assert choose(client, **params)[1] is None
    client.pack[0]["damage"] = 170
    assert choose(client)[1] is None
    client = Menu("brewing")
    client.pack[5]["count"] = 12
    state, job, _ = choose(client)
    assert not jobs.run(client, state, job)[0]
    assert "inventory_click" not in client.actions


def test_no_substitute_or_spend_when_clues_are_unwanted():
    client = Menu("enchanting")
    for offer in client.choices:
        offer["clue"] = MC + "silk_touch"
    state, job, _ = choose(client)
    assert not jobs.run(client, state, job)[0]
    assert client.xp == 40 and client.pack[0]["id"] == PICK and not client.sync
    assert "select_enchantment" not in client.actions


def test_healing_from_awkward_and_no_custom_potions():
    pack = [bottle("awkward"), stack("glistering_melon_slice", 1)]
    assert jobs.brew_plan(pack) == ("healing", "awkward", [MC + "glistering_melon_slice"])
    pack[0]["components"]["minecraft:potion_contents"]["custom_effects"] = True
    assert not jobs.brew_plan(pack)


def test_occupied_stand_is_untouched():
    client = Menu("brewing")
    client.top[1] = bottle("water")
    state, job, _ = choose(client)
    assert not jobs.run(client, state, job)[0]
    assert "inventory_click" not in client.actions
    assert not client.sync


def test_interrupted_brew_never_replays_or_takes_an_unknown_result(monkeypatch):
    client = Menu("brewing")
    state, job, _ = choose(client)
    original = jobs.safe

    def interrupt(c, anchor):
        original(c, anchor)
        if c.fuel == 19:
            raise ValueError("nearby_threat")

    monkeypatch.setattr(jobs, "safe", interrupt)
    assert not jobs.run(client, state, job)[0]
    assert not client.sync and client.top[0] == bottle("awkward")
    assert jobs.count(client.pack, jobs.WART) == 2
    assert jobs.count(client.pack, MC + "magma_cream") == 2


def test_no_station_records_reason_and_never_opens(monkeypatch):
    client = Menu("enchanting")
    monkeypatch.setattr(client, "dispatch", lambda *_: dict(
        found=[], center=dict(zip("xyz", HOME)), complete=True, dimension=MC + "overworld"))
    _, job, gates = choose(client)
    assert job is None
    assert gates["enchanting"]["reason"] == "no_home_station"
    assert gates["brewing"]["reason"] == "need_bottle_or_ingredient"
