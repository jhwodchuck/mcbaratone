"""Home station provisioning without live bridge access."""

import pytest

from baritone_client.automator import station_jobs as jobs, station_provision as build
from tests.test_station_jobs import HOME, MC, Menu, choose, stack


class Home(Menu):
    complete = True
    placed = False

    def dispatch(self, route, params, **kwargs):
        if route == "find_blocks":
            rows = [dict(block=build.TABLE, x=1, y=65, z=2)]
            if self.placed:
                rows.append(dict(block=jobs.STATIONS[self.kind], x=7, y=65, z=5))
            return dict(dimension=MC + "overworld", complete=self.complete, found=rows, center=params["center"])
        if route == "get_state":
            return dict(super().dispatch(route, params), experience_level=self.xp)
        if route == "get_version":
            return {"capabilities": dict(super().dispatch(route, params)["capabilities"], utility_blocks_v1=True)}
        if route == "get_block":
            if params["x"] == 1:
                return {"id": build.TABLE}
            if self.placed:
                return {"id": jobs.STATIONS[self.kind]}
            return {"id": MC + ("stone" if params["y"] == 64 else "air")}
        if route == "get_screen" and self.sync:
            return dict(type="CraftingMenu", sync_id=4, cursor_empty=True,
                        slots=[stack() for _ in range(10)] + self.pack)
        if route == "place_recipe":
            self.actions.append(route)
            for row in params["placements"]:
                slot = next(s for s in self.pack if s["id"] == row["selector"])
                slot["count"] -= 1
                if not slot["count"]:
                    slot.update(stack())
            self.pack[10] = stack(params["expected_output"].split(":")[1], 1)
            return {"crafted": True, "crafts_completed": 1}
        if route == "close_screen":
            self.sync = 0
            return {}
        return super().dispatch(route, params)


@pytest.fixture(autouse=True)
def guards(monkeypatch):
    monkeypatch.setattr(jobs, "approach_container", lambda *_: True)
    monkeypatch.setattr(jobs, "get_nearby_entities", lambda *a, **kw: [])
    monkeypatch.setattr(build, "select_item", lambda *a, **kw: True)

    def open_table(client, *a, **kw):
        client.sync = 4
        return True

    def place(client, pos, item, face):
        assert pos == (HOME[0] + 5, HOME[1], HOME[2] + 2)
        assert face == "up" and client.pack[10]["id"] == item
        client.actions.append("place")
        client.pack[10] = stack()
        client.placed = True

    monkeypatch.setattr(build, "open_container", open_table)
    monkeypatch.setattr(build, "place_on_face", place)


@pytest.mark.parametrize("kind", ["enchanting", "brewing"])
def test_build_once_with_reserves(kind):
    client = Home(kind)
    if kind == "enchanting":
        client.pack[6:9] = [stack("book", 1), stack("diamond", 5), stack("obsidian", 14)]
    else:
        client.pack[6:8] = [stack("blaze_rod", 1), stack("cobblestone", 3)]
    state, job, _ = choose(client)
    assert job.target_item == jobs.STATIONS[kind] and not client.actions
    result = jobs.run(client, state, job)
    assert result[0], result
    assert client.actions == ["place_recipe", "place"]
    assert not jobs.run(client, state, job)[0]
    assert client.actions == ["place_recipe", "place"]


@pytest.mark.parametrize("diamonds,obsidian", [(4, 14), (5, 13)])
def test_save_pick_and_portal(diamonds, obsidian):
    client = Home("enchanting")
    client.pack[6:9] = [stack("book", 1), stack("diamond", diamonds), stack("obsidian", obsidian)]
    assert choose(client)[1] is None
    assert not client.actions


def test_save_eye_materials():
    client = Home("brewing")
    client.pack[5]["count"] = 12
    client.pack[6:8] = [stack("blaze_rod", 1), stack("cobblestone", 3)]
    assert choose(client)[1] is None
    client.pack[6]["count"] = 2
    assert choose(client)[1].target_item == jobs.STATIONS["brewing"]


def test_pack_station_rechecks_absence_and_placement(monkeypatch):
    client = Home("enchanting")
    client.pack[10] = stack("enchanting_table", 1)
    state, job, _ = choose(client)
    client.complete = False
    assert choose(client)[1] is None
    assert not jobs.run(client, state, job)[0]
    client.complete = True
    monkeypatch.setattr(build, "place_on_face", lambda *_: True)
    assert "placement_unverified" in jobs.run(client, state, job)[1]
    assert not client.actions


def test_missing_or_wrong_center_cannot_prove_station_absent():
    scan = dict(dimension=MC + "overworld", complete=True, found=[])
    assert not build.complete(scan, HOME)
    assert not build.complete(dict(scan, center={"x": 0, "y": 0, "z": 0}), HOME)
