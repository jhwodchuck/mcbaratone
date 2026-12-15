"""Failed storage hints must not permanently block mining or authorize departure."""

from types import SimpleNamespace

import pytest

from baritone_client.common import inventory, piglin_ward as ward, storage_catalog
from tests.test_piglin_ward import Bot, OVERWORLD, client_for


@pytest.mark.parametrize("item,count", [(ward.WARD, 1), (ward.GOLD, 5)])
@pytest.mark.parametrize("failure", ["unreachable", "spent", "exception"])
def test_failed_catalog_hint_reopens_gold_until_retry(tmp_path, monkeypatch, item, count, failure):
    st = SimpleNamespace(custom_data={"base_location": [0, 64, 0]}, checkpoint_dir=tmp_path)
    db = storage_catalog.StorageCatalog(tmp_path / "stock.db", "test")
    monkeypatch.setattr(storage_catalog, "catalog_for", lambda *_: db)
    db.observe_inventory((1, 64, 0), [{"slot": 0, "id": item, "count": count, "damage": 0}],
                         dimension=OVERWORLD, capacity_slots=27)
    bot = Bot(OVERWORLD)
    client = client_for(bot)
    now = [1000]
    monkeypatch.setattr(ward, "time", SimpleNamespace(time=lambda: now[0]))

    def withdraw(client, requirements, **kwargs):
        if failure == "exception":
            raise RuntimeError("unreachable")
        if failure == "spent" and ward.WARD in requirements:
            bot.put(20, ward.WARD, damage=76)
            return 1
        return -1

    monkeypatch.setattr(inventory, "withdraw_required_from_catalog", withdraw)
    assert not ward.gold_wanted(client, st)
    assert not ward.put_on_ward(client, st)
    assert ward.gold_wanted(client, st)
    assert ward._banked_near_home(st, (item,)) == 0
    bot.put(21, ward.GOLD, count=5)
    assert not ward.gold_wanted(client, st)
    bot.put(21, "minecraft:air", count=0)
    now[0] += ward._CATALOG_RETRY
    assert not ward.gold_wanted(client, st)


@pytest.mark.parametrize("nested", [True, False])
def test_invalid_snapshot_does_not_authorize_ward_or_provisioning(monkeypatch, nested):
    bot = Bot(OVERWORLD, helmet=ward.WARD)
    dispatch = bot.dispatch

    def invalid(route, payload):
        result = dispatch(route, payload)
        return ({"data": dict(result, snapshot_valid=False)} if nested
                else {"snapshot_valid": False, "data": result})

    monkeypatch.setattr(bot, "dispatch", invalid)
    monkeypatch.setattr(ward, "_provision", lambda *_: pytest.fail("invalid read"))
    client = client_for(bot)
    assert not ward.put_on_ward(client)
    assert not ward.gold_wanted(client, None)
    assert not ward.worn_golden(client)
    assert not bot.clicks
