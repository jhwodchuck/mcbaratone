"""Isolate one pre-interaction refusal from confirmed full storage."""

import pytest

from baritone_client.automator import mining_storage as storage
from baritone_client.common import container_reads, inventory
from tests.test_mining_storage import bank, home  # noqa: F401


@pytest.mark.parametrize("case", [
    "safe", "paired", "private", "wrong_category", "unsafe", "double_refusal",
    "no_stand", "unknown", "unverified", "partial", "saved_inaccessible", "adjacent", "saved_lost",
])
def test_one_access_refusal_requires_independent_capacity_and_a_safe_stand(home, monkeypatch, case):
    client, state, _, blocks, stock, actions, observed = home
    first, second, refused, target = (1, 71, 1), (1, 71, 5), (5, 71, 5), (5, 71, 1)
    saved = refused if case == "saved_inaccessible" else first
    if case == "saved_lost":  # e.g. blown up after it had been opened and filled
        saved = (1, 72, 1)
        monkeypatch.setattr(observed, "lost", {saved}, raising=False)
    record = state.custom_data["mining_storage"] = {"chest": list(saved)}
    if case == "saved_lost":
        record["pending_full"] = list(saved)
    for pos in (first, second, refused):
        blocks[pos] = "minecraft:chest"
        observed.rows.append(dict(zip("xyz", pos), purpose="mining_overflow",
                                  dimension="minecraft:overworld", container_type="minecraft:chest"))
    if case == "private":
        observed.rows[1]["metadata_json"] = {"player_owned": True}
    if case == "wrong_category":
        observed.rows[1]["purpose"] = "quartermaster:food"
    if case != "no_stand":
        blocks[4, 70, 1] = "minecraft:polished_andesite"
    if case == "adjacent":
        blocks[5, 71, 2] = "minecraft:chest"
    stock["minecraft:chest"] = 1
    original = client.transport.dispatch

    def read(route, payload):
        result = original(route, payload)
        pos = tuple(payload[a] for a in "xyz")
        side = "right" if case == "paired" and pos == second else "single"
        return dict(result, state={"type": side, "facing": "south"})

    client.transport.dispatch = read
    monkeypatch.setattr(container_reads, "approach_container", lambda *a, **kw: False)
    monkeypatch.setattr(storage, "_full", lambda c, pos: pos != target and case != "partial")

    def deposit(c, pos, **kw):
        if pos == refused or (pos == second and case == "double_refusal"):
            if case == "unsafe":
                c._storage_survival_abort = True
            if case != "unknown":
                assert container_reads.open_verified_container(
                    c, pos, attempts=1, allow_recovery_access=False) is None
            return -1
        return 0

    monkeypatch.setattr(inventory, "deposit_excess_to_chest", deposit)
    if case == "unverified":
        monkeypatch.setattr(container_reads, "approach_container", lambda *a, **kw: True)
        monkeypatch.setattr(container_reads, "_stand_block", lambda *_: "minecraft:air")
    assert not bank(home)  # no room gained yet
    assert [a for a in actions if a[0] == "place"] == (
        [("place", target)] if case in ("safe", "saved_lost") else [])
    if case == "safe":
        assert record["pending_full"] == list(target)
        blocks.pop(target)  # missing landmark must not allow a second speculative chest
        blocks.pop(refused)
        assert not bank(home)
        assert sum(a[0] == "place" for a in actions) == 1


@pytest.mark.parametrize("case", ["safe", "uncertain", "abort", "same", "partial"])
def test_only_clean_approach_refusal_uses_another_plank_source(monkeypatch, case):
    from baritone_client.automator import machine_materials, pack_supplies
    from baritone_client.common import chest_pairs
    from tests.test_pack_departure import client, pack, state, HOME

    raw = pack(8)
    oak, birch = "minecraft:oak_planks", "minecraft:birch_planks"
    raw["inventory"][0].update(id=oak, count=8, plain_for_feed=True)
    a, b = (2, HOME[1], 0), (3, HOME[1], 0)
    calls = []

    def stock(*args, exclude=()):
        return {oak: (50, a)} if not exclude else {birch: (7, a if case == "same" else b)}

    def withdraw(c, pos, items, **kwargs):
        calls.append(pos)
        if pos == a:
            c._storage_survival_abort = case == "abort"
            outcome = "open_refused" if case == "uncertain" else "approach_refused"
            container_reads._access_attempt.get().append((a, outcome))
            if case == "partial":
                raw["inventory"][0]["count"] += 1
            return -1
        assert items == [birch] and kwargs["target_total"] == 4
        raw["inventory"][1].update(id=birch, count=4, plain_for_feed=True)
        return 4

    monkeypatch.setattr(machine_materials, "_sources", stock)
    monkeypatch.setattr(pack_supplies, "withdraw_bounded_items", withdraw)
    monkeypatch.setattr(pack_supplies, "_near", lambda *_: True)
    monkeypatch.setattr(chest_pairs, "chest_partner", lambda *_: None)
    assert pack_supplies.supply_capacity(client(raw), state(), HOME) is (case == "safe")
    assert calls == ([a, b] if case == "safe" else [a])


@pytest.mark.parametrize("nested", [True, False])
def test_unloaded_stand_cannot_authorize_placement_or_access(nested):
    from types import SimpleNamespace

    response = {"data": {"id": "minecraft:polished_andesite"}}
    (response["data"] if nested else response)["loaded"] = False
    client = SimpleNamespace(transport=SimpleNamespace(dispatch=lambda *_: response))
    assert not container_reads._stand_block(client, 1, 2, 3)
    with pytest.raises(ValueError):
        storage._block(client, (1, 2, 3))
