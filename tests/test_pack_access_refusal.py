"""Isolate one pre-interaction refusal from confirmed full storage."""

import pytest

from baritone_client.automator import mining_storage as storage
from baritone_client.common import container_reads, inventory
from tests.test_mining_storage import bank, home  # noqa: F401


@pytest.mark.parametrize("case", [
    "safe", "paired", "private", "wrong_category", "unsafe", "double_refusal",
    "no_stand", "unknown", "unverified", "partial", "saved_inaccessible", "adjacent",
])
def test_one_access_refusal_requires_independent_capacity_and_a_safe_stand(home, monkeypatch, case):
    client, state, _, blocks, stock, actions, observed = home
    first, second, refused, target = (1, 71, 1), (1, 71, 5), (5, 71, 5), (5, 71, 1)
    saved = refused if case == "saved_inaccessible" else first
    record = state.custom_data["mining_storage"] = {"chest": list(saved)}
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
    assert [a for a in actions if a[0] == "place"] == ([("place", target)] if case == "safe" else [])
    if case == "safe":
        assert record["pending_full"] == list(target)
        blocks.pop(target)  # missing landmark must not allow a second speculative chest
        blocks.pop(refused)
        assert not bank(home)
        assert sum(a[0] == "place" for a in actions) == 1
