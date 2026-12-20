"""A damaged walkway and a coal shortage must not strand carried raw meals."""
import pytest

from baritone_client.automator import furnace_bank as bank
from baritone_client.common import container_reads, navigation
from baritone_client.common.tasks import PlayerDeathDetected
from tests.test_furnace_bank import BANK_ORIGIN, Bank, _built_state
from tests.test_furnace_tending import COAL, RAW

PORK = "minecraft:porkchop"
COOKED = "minecraft:cooked_porkchop"
PLANK = "minecraft:birch_planks"


@pytest.mark.parametrize("batch,needed", [(1, 1), (3, 2), (10, 7), (64, 43)])
def test_spare_planks_fund_food_only_then_collect(monkeypatch, batch, needed):
    kitchen = Bank(monkeypatch, pack=[(PORK, batch), (RAW, 5)], stored={PLANK: 128})
    def take(_, __, item, wanted):
        kitchen.withdraw(None, None, item, wanted)
        return True

    monkeypatch.setattr(bank, "_take_spare_stack", take)
    state = _built_state()
    ok, detail, _, moved = bank.tend_bank(kitchen.client, state, now=1000)
    assert ok and moved == batch and "fuel birch_planks" in detail
    assert kitchen.stored[PLANK] == 128 - needed and kitchen.carried(PLANK) == 0
    assert kitchen.carried(RAW) == 5 and kitchen.carried(COOKED) == 0
    first = next(iter(kitchen.furnaces.values()))
    assert first[0] == [PORK, batch]
    # A lit furnace already consumed the first plank.
    assert first[1] == ([PLANK, needed - 1] if needed > 1 else None)
    assert state.custom_data[bank.KEY]["next_check"] == 1000 + max(60, batch * 10)
    first.update({0: None, 1: None, 2: [COOKED, batch]})
    assert bank.tend_bank(kitchen.client, state, now=1700)[0]
    assert kitchen.carried(COOKED) == batch


def test_low_stock_and_stale_storage_cannot_fund_a_load(monkeypatch):
    kitchen = Bank(monkeypatch, pack=[(PORK, 10)], stored={PLANK: bank.PLANK_RESERVE + 6})
    state = _built_state()
    assert not bank.tend_bank(kitchen.client, state)[0]
    assert kitchen.stored[PLANK] == bank.PLANK_RESERVE + 6
    monkeypatch.setattr(bank, "_stored", lambda _, item: 100 if item == PLANK else 0)
    monkeypatch.setattr(bank, "_take_spare_stack", lambda *a: False)
    ok, detail, *_ = bank.tend_bank(kitchen.client, state)
    assert not ok and "raw food waiting" in detail and kitchen.carried(PORK) == 10


def test_coal_precedes_wood_and_ore_alone_never_spends_planks(monkeypatch):
    kitchen = Bank(monkeypatch, pack=[(PORK, 3), (COAL, 2)], stored={PLANK: 128})
    assert bank.tend_bank(kitchen.client, _built_state())[0]
    assert kitchen.stored[PLANK] == 128
    kitchen = Bank(monkeypatch, pack=[(RAW, 10)], stored={PLANK: 128})
    assert not bank.tend_bank(kitchen.client, _built_state())[0]
    assert kitchen.stored[PLANK] == 128


def test_ordinary_stall_uses_freshly_safe_alternate_once(monkeypatch):
    kitchen = Bank(monkeypatch, pack=[(PORK, 1), (COAL, 1)])
    x, y, z = bank.stand(BANK_ORIGIN)
    calls = []

    def walk(client, *pos, **kwargs):
        calls.append(pos)
        client._last_navigation_outcome = "stalled"
        return pos == (x, y, z + 1) and kitchen.walk(client, *pos)

    monkeypatch.setattr(navigation, "goto", walk)
    monkeypatch.setattr(container_reads, "_safe_stand", lambda _, cell: cell != (x - 1, y, z))
    assert bank.tend_bank(kitchen.client, _built_state())[0]
    assert calls == [(x, y, z), (x, y, z + 1)]


@pytest.mark.parametrize("reason", ["survival_abort", "defense_abort", "home_surface_abort", "unknown", None])
def test_unsafe_stop_ends_pass_then_next_visit_avoids_old_goal(monkeypatch, reason):
    kitchen = Bank(monkeypatch, pack=[(PORK, 1), (COAL, 1)])
    calls = []
    state = _built_state()

    def walk(client, *pos, **kwargs):
        client._last_navigation_outcome = reason
        calls.append(pos)
        return len(calls) > 1 and kitchen.walk(client, *pos)

    monkeypatch.setattr(navigation, "goto", walk)
    monkeypatch.setattr(container_reads, "_safe_stand", lambda *_: True)
    assert not bank.tend_bank(kitchen.client, state)[0]
    assert calls == [bank.stand(BANK_ORIGIN)] and not kitchen.calls
    assert bank.tend_bank(kitchen.client, state)[0]
    assert calls[0] != calls[1]


def test_storage_death_is_never_swallowed(monkeypatch):
    from baritone_client.common import home_respawn

    def interrupted(*args, **kwargs):
        raise PlayerDeathDetected("stop")

    monkeypatch.setattr(home_respawn, "withdraw_from_home_containers", interrupted)
    with pytest.raises(PlayerDeathDetected):
        bank._withdraw(None, _built_state(), PLANK, 7)


@pytest.mark.parametrize("stacks,actual,success", [
    ([64], 64, False), ([46, 40], 40, True), ([46, 40], 5, False), ([46, 40], 0, False),
])
def test_full_stack_reserve_and_verified_gain(monkeypatch, stacks, actual, success):
    from types import SimpleNamespace
    from baritone_client.common import storage_catalog

    kitchen = Bank(monkeypatch, pack=[(PLANK, 2)])
    state = _built_state()
    pos = state.custom_data["base_location"]
    row = dict(zip("xyz", pos), count=200, dimension="minecraft:overworld")
    catalog = SimpleNamespace(find_item=lambda _: [row], list_containers=lambda: [])
    monkeypatch.setattr(storage_catalog, "catalog_for", lambda *_: catalog)
    monkeypatch.setattr(storage_catalog, "observe_open_container", lambda *a, **kw: None)
    clicks = []

    def screen():
        slots = [dict(slot=i, id="minecraft:air", count=0) for i in range(63)]
        for i, n in enumerate(stacks):
            slots[i].update(id=PLANK, count=n)
        if clicks and actual:
            slots[1].update(id="minecraft:air", count=0)
        slots[27].update(id=PLANK, count=kitchen.carried(PLANK))
        return dict(sync_id=7, slots=slots)

    def dispatch(route, payload):
        if route == "get_state":
            return dict(dimension="minecraft:overworld", is_dead=False)
        if route == "inventory_click":
            clicks.append(payload)
            if actual:
                kitchen._stow([PLANK, actual])
        if route == "get_screen":
            return screen()
        return {}

    kitchen.client.transport.dispatch = dispatch
    monkeypatch.setattr(container_reads, "open_verified_container", lambda *a, **kw: screen())
    assert bank._take_spare_stack(kitchen.client, state, PLANK, 7) is success
    assert len(clicks) == int(len(stacks) > 1)


def test_split_batch_cannot_spend_crafting_planks(monkeypatch):
    kitchen = Bank(monkeypatch, pack=[(PORK, 1), (PORK, 2), (PLANK, 10)], stored={PLANK: 128})

    def take(*args):
        kitchen._stow([PLANK, 64])
        return True

    monkeypatch.setattr(bank, "_take_spare_stack", take)
    assert bank.tend_bank(kitchen.client, _built_state())[0]
    assert kitchen.carried(PLANK) == 72
    assert kitchen.carried(PORK) == 1


def test_storage_abort_prevents_further_visits(monkeypatch):
    kitchen = Bank(monkeypatch, pack=[(PORK, 10)], stored={PLANK: 128})

    def stop(*args):
        kitchen.client._storage_survival_abort = True
        return False

    monkeypatch.setattr(bank, "_take_spare_stack", stop)
    assert not bank.tend_bank(kitchen.client, _built_state())[0]
    assert not kitchen.walked and not kitchen.calls


def test_repair_withdrawal_interrupt_stops_before_table(monkeypatch):
    kitchen = Bank(monkeypatch, pack=[], stored={bank.COBBLESTONE: 32})

    def stop(client, *args):
        client._storage_survival_abort = True

    monkeypatch.setattr(bank, "_withdraw", stop)
    assert bank.supply_furnaces(kitchen.client, _built_state(), bank.FURNACE, 1) == 0
    assert kitchen.client._storage_survival_abort and not kitchen.walked


def test_raised_apron_loads_and_collects_at_original_furnace_cells(monkeypatch):
    from baritone_client import observability

    approach = container_reads.approach_container
    kitchen = Bank(monkeypatch, pack=[(PORK, 3), (COAL, 1)])
    monkeypatch.setattr(container_reads, "approach_container", approach)
    x, y, z = bank.stand(BANK_ORIGIN)
    state = _built_state(failed_stand=[x, y, z])
    cells = bank.furnaces(BANK_ORIGIN)
    events = []

    def block(_, *pos):
        if pos in cells:
            return bank.FURNACE
        return "minecraft:polished_andesite" if pos[1] <= y else "minecraft:air"

    monkeypatch.setattr(container_reads, "_stand_block", block)
    monkeypatch.setattr(observability, "emit_diagnostic", lambda name, **kw: events.append((name, kw)))
    assert bank.tend_bank(kitchen.client, state, now=1000)[0]
    assert kitchen.walked[0] == (x, y + 1, z)
    assert all(cell[1] == y + 1 for cell in kitchen.walked)
    assert set(kitchen.client._container_access) == set(cells)
    assert kitchen.furnaces[cells[0]][0] == [PORK, 3]
    assert ("furnace_station", dict(station=(x, y + 1, z), status="alternate_arrived")) in events
    assert "failed_stand" not in state.custom_data[bank.KEY]
    kitchen.smelt(30)
    assert bank.tend_bank(kitchen.client, state, now=1060)[0]
    assert kitchen.carried(COOKED) == 3 and state.custom_data[bank.KEY]["origin"] == list(BANK_ORIGIN)


@pytest.mark.parametrize("fault", ["unreadable", "buried", "liquid", "low_ceiling"])
def test_unsafe_bank_has_no_navigation_or_menu_actions(monkeypatch, fault):
    kitchen = Bank(monkeypatch, pack=[(PORK, 1), (COAL, 1)])
    _, y, _ = bank.stand(BANK_ORIGIN)

    def block(_, *pos):
        if fault == "unreadable":
            return ""
        if fault == "liquid" and pos[1] == y + 1:
            return "minecraft:water"
        if fault == "buried" or pos[1] <= y or (fault == "low_ceiling" and pos[1] == y + 2):
            return "minecraft:stone"
        return "minecraft:air"

    monkeypatch.setattr(container_reads, "_stand_block", block)
    assert not bank.tend_bank(kitchen.client, _built_state())[0]
    assert not kitchen.walked and not kitchen.calls


@pytest.mark.parametrize("fault", ["wrong_height", "moving", "changed_support", "survival_abort"])
def test_reported_arrival_needs_fresh_safe_stand_before_tending(monkeypatch, fault):
    kitchen = Bank(monkeypatch, pack=[(PORK, 1), (COAL, 1)])

    def walk(client, x, y, z, **kwargs):
        assert client._protected_surface_work and callable(kwargs["route_guard"])
        kitchen.walk(client, x, y, z)
        if fault == "wrong_height":
            kitchen.position = x, y + 1, z
        if fault == "moving":
            client.transport.dispatch = lambda *a: dict(kitchen.dispatch("get_state"), is_pathing=True)
        if fault == "changed_support":
            monkeypatch.setattr(container_reads, "_stand_block", lambda *_: "minecraft:air")
        if fault == "survival_abort":
            client._last_navigation_survival_abort = True
        return True

    monkeypatch.setattr(navigation, "goto", walk)
    assert not bank.tend_bank(kitchen.client, _built_state())[0]
    assert len(kitchen.walked) == 1 and not kitchen.calls
    assert kitchen.client._protected_surface_work is None
