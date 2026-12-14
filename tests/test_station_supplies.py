"""Read-only catalog decisions and bounded home station withdrawals."""

from types import SimpleNamespace

import pytest

from baritone_client.automator import station_jobs as jobs, station_supplies as supplies
from baritone_client.common.storage_catalog import catalog_for
from tests.test_station_jobs import HOME, MC, PICK, Menu, stack, bottle

CHEST = (3, 65, 4)
WORLD = MC + "overworld"


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.delenv("MC_SHARED_STORAGE_CATALOG", raising=False)
    state = SimpleNamespace(custom_data={"base_location": HOME}, checkpoint_dir=tmp_path,
                            bound_world_identity=SimpleNamespace(stable_hash="test-world"))
    catalog = catalog_for(None, state)
    catalog.observe_inventory(CHEST, [
        dict(slot=0, id=jobs.LAPIS, count=32),
        dict(slot=1, id=jobs.WART, count=2),
        dict(slot=2, id=MC+"magma_cream", count=5),
        dict(slot=3, id=jobs.POWDER, count=14),
        dict(slot=4, id=jobs.POTION, count=1),
    ], dimension=WORLD, capacity_slots=27, purpose="general_storage")
    monkeypatch.setattr(jobs, "get_nearby_entities", lambda *_a, **_kw: [])
    return state, catalog


def test_selection_read_only_and_only_pull_missing_lapis(home, monkeypatch):
    state, _ = home
    client = Menu("enchanting")
    client.pack[1]["count"] = 2
    assert supplies.plan(client, state, client.pack, "enchanting") == PICK
    assert not client.actions
    calls = []

    def take(c, pos, items, **options):
        assert c is client and pos == CHEST and items == [jobs.LAPIS]
        assert options == dict(open_attempts=1, allow_recovery_access=False, target_total=4)
        calls.append(pos)
        client.pack[1]["count"] += 2
        return 2

    monkeypatch.setattr(supplies, "withdraw_bounded_items", take)
    supplies.acquire(client, state, "enchanting", PICK)
    assert calls == [CHEST]
    assert client.pack[1]["count"] == 4


@pytest.mark.parametrize("reason", ["owned", "adjacent", "category", "no_room", "world", "away"])
def test_never_open_ineligible_sources(home, reason):
    state, catalog = home
    client = Menu("enchanting")
    client.pack[1] = stack()
    if reason in ("owned", "adjacent", "category"):
        pos = (4, 65, 4) if reason == "adjacent" else CHEST
        metadata = {"player_owned": True} if reason != "category" else {"category": "food"}
        catalog.register_container(pos, dimension=WORLD, metadata=metadata)
    elif reason == "world":
        state.bound_world_identity.stable_hash = "other"
    elif reason == "no_room":
        client.pack[1:26] = [stack("apple", 1)] * 25
    else:
        state.custom_data["base_location"] = (100, 80, 100)
    assert supplies.plan(client, state, client.pack, "enchanting") is None
    with pytest.raises(ValueError):
        supplies.acquire(client, state, "enchanting", PICK)
    assert not client.actions


def test_brew_with_home_ingredients_and_enough_fuel_for_eyes(home, monkeypatch):
    state, _ = home
    client = Menu("brewing")
    client.pack[3:6] = [stack(), stack(), stack()]
    assert supplies.plan(client, state, client.pack, "brewing") == "fire_resistance"
    calls = []

    def take(c, pos, items, *, target_total, **options):
        calls.append((items[0], target_total))
        c.pack[2 + len(calls)] = dict(id=items[0], count=target_total)
        return target_total

    monkeypatch.setattr(supplies, "withdraw_bounded_items", take)
    supplies.acquire(client, state, "brewing", "fire_resistance")
    assert calls == [(jobs.WART, 1), (MC+"magma_cream", 1), (jobs.POWDER, 13)]
    assert jobs.brew_plan(client.pack)[0] == "fire_resistance"


def test_brewing_can_preserve_eyes_with_stored_rods_and_one_fuel(home):
    state, catalog = home
    client = Menu("brewing")
    client.pack[4] = stack()
    client.pack[5] = stack("blaze_powder", 1)
    catalog.observe_inventory(CHEST, [dict(slot=0, id=MC+"magma_cream", count=2),
                                      dict(slot=1, id=MC+"blaze_rod", count=6)],
                              dimension=WORLD, capacity_slots=27, purpose="general_storage")
    target, needs = supplies._choose(client, state, client.pack, "brewing")
    assert target == "fire_resistance"
    assert needs[MC+"blaze_rod"] == 6 and needs[jobs.POWDER] == 1
    client.pack[5] = stack()
    assert supplies.plan(client, state, client.pack, "brewing") is None


def test_no_unknown_potion_or_substitute_from_home(home, monkeypatch):
    state, _ = home
    client = Menu("brewing")
    client.pack[2] = stack()
    top = [bottle("poison")] + [stack()] * 26
    data = dict(slots=[dict(s, slot=i) for i, s in enumerate(top + client.pack)],
                total_slots=63, sync_id=5, cursor_empty=True)
    monkeypatch.setattr(supplies, "open_verified_container", lambda *_a, **_k: data)
    monkeypatch.setattr(supplies, "verified_quick_move", lambda *_a, **_k: pytest.fail("unknown potion"))
    with pytest.raises(ValueError, match="no_verified_base_potion"):
        supplies.acquire(client, state, "brewing", "fire_resistance")
    assert client.actions == ["close_screen"]


def test_positive_transfer_without_pack_delta_fails(home, monkeypatch):
    state, _ = home
    client = Menu("enchanting")
    client.pack[1] = stack()
    monkeypatch.setattr(supplies, "withdraw_bounded_items", lambda *_a, **_k: 4)
    with pytest.raises(ValueError, match="station_pack_unverified"):
        supplies.acquire(client, state, "enchanting", PICK)


def test_verified_awkward_from_home_does_not_need_an_extra_wart(home, monkeypatch):
    state, _ = home
    client = Menu("brewing")
    client.pack[2:4] = [stack(), stack()]
    top = [bottle("poison"), bottle("awkward")] + [stack()] * 25

    def screen():
        return dict(slots=[dict(s, slot=i) for i, s in enumerate(top + client.pack)],
                    total_slots=63, sync_id=5, cursor_empty=True)

    def take(c, **params):
        assert params["slot"] == 1 and params["sync_id"] == 5
        assert not params["source_guard"](dict(top[0], slot=1), c.pack)
        assert params["source_guard"](dict(top[1], slot=1), c.pack)
        c.pack[2], top[1] = top[1], stack()
        return 1

    normal = client.dispatch
    monkeypatch.setattr(client, "dispatch", lambda cmd, payload:
                        screen() if cmd == "get_screen" and client.sync else normal(cmd, payload))

    def open_chest(*_a, **_kw):
        client.sync = 5
        return screen()

    monkeypatch.setattr(supplies, "open_verified_container", open_chest)
    monkeypatch.setattr(supplies, "verified_quick_move", take)
    monkeypatch.setattr(supplies.storage, "observe_open_container", lambda *_a, **_kw: None)
    monkeypatch.setattr(supplies, "withdraw_bounded_items", lambda *_a, **_kw: pytest.fail("extra ingredient"))
    supplies.acquire(client, state, "brewing", "fire_resistance")
    assert jobs.potion(client.pack[2]) == "awkward"
    assert not client.sync


def test_unknown_catalog_never_created_on_selection(tmp_path, monkeypatch):
    monkeypatch.delenv("MC_SHARED_STORAGE_CATALOG", raising=False)
    state = SimpleNamespace(custom_data={"base_location": HOME}, checkpoint_dir=tmp_path,
                            bound_world_identity=SimpleNamespace(stable_hash="test-world"))
    client = Menu("enchanting")
    client.pack[1] = stack()
    assert not supplies.supports(client, state, client.pack, {jobs.LAPIS: 4})
    assert not list(tmp_path.iterdir())


def test_provision_requires_full_recipe_and_does_not_fetch_extra(home):
    state, catalog = home
    client = Menu("enchanting")
    recipe = {MC+"obsidian": 14, MC+"diamond": 5, MC+"book": 1}
    assert not supplies.supports(client, state, client.pack, recipe)
    catalog.observe_inventory(CHEST, [dict(slot=i, id=item, count=n) for i, (item, n) in enumerate(recipe.items())],
                              dimension=WORLD, capacity_slots=27, purpose="general_storage")
    assert supplies.supports(client, state, client.pack, recipe)
    assert not supplies.supports(client, state, client.pack, {**recipe, MC+"diamond": 6})
    assert not supplies.supports(client, state, client.pack, {MC+"iron_pickaxe": 1})
    assert not client.actions
