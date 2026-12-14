"""The grove keeps a fuel reserve: fell grown trunks, burn the logs to charcoal in the bank."""

from types import SimpleNamespace
import time

import pytest

from baritone_client.automator import charcoal_supply, charcoal_wood, furnace_bank, home_grove, home_works
from baritone_client.automator.local_opportunity import OpportunityKind
from baritone_client.common import inventory
from tests.test_furnace_bank import _signals, _state

OAK, BIRCH, COAL, CHARCOAL = "minecraft:oak_log", "minecraft:birch_log", "minecraft:coal", "minecraft:charcoal"
BANK = {furnace_bank.KEY: {"origin": [90, 64, 120], "finished": True}}


@pytest.fixture
def pack(monkeypatch):
    items = {}
    monkeypatch.setattr(inventory, "count_item", lambda _c, item: items.get(item, 0))
    return items


@pytest.fixture
def stored(monkeypatch):
    home = {}
    monkeypatch.setattr(furnace_bank, "_stored", lambda _state, item: home.get(item, 0))
    return home


class Grove:
    def __init__(self, monkeypatch, pack, trunks=(6, 5), planted=2):
        self.pack, self.trunks, self.tended, self.tries = pack, list(trunks), [], 0
        monkeypatch.setattr(home_grove, "plant_home_grove", lambda *_a, **_k: planted)
        monkeypatch.setattr(charcoal_wood, "gather_charcoal_logs", self.fell)
        monkeypatch.setattr(furnace_bank, "tend_bank", self.tend)
        self.client = SimpleNamespace()

    def fell(self, _client, _state, wanted, _anchor):
        assert wanted == charcoal_supply.LOGS_PER_TRUNK
        self.tries += 1
        logs = self.trunks.pop(0) if self.trunks else 0
        self.pack[OAK] = self.pack.get(OAK, 0) + logs
        return logs

    def tend(self, _client, _state, *, now=None, extra=()):
        self.tended.append(extra)
        loaded = self.pack.pop(OAK, 0)
        return bool(loaded), "furnace bank", 0, loaded


def test_grown_trunks_are_felled_and_their_logs_left_in_the_bank(monkeypatch, pack, stored):
    grove = Grove(monkeypatch, pack)
    state = _state(**BANK)
    ok, detail, _before, _after = charcoal_supply.run_charcoal_supply(grove.client, state, now=1000.0)
    assert ok and "felled 11 log(s)" in detail and "planted 2" in detail
    assert grove.tended and (OAK, CHARCOAL) in grove.tended[0] and (BIRCH, CHARCOAL) in grove.tended[0]
    assert state.custom_data[charcoal_supply.KEY]["next_check"] == 1000.0 + charcoal_supply.CHECK_SECONDS


def test_at_most_a_few_trunks_fall_per_pass(monkeypatch, pack, stored):
    grove = Grove(monkeypatch, pack, trunks=(6,) * 10)
    charcoal_supply.run_charcoal_supply(grove.client, _state(**BANK), now=1000.0)
    assert len(grove.trunks) == 10 - charcoal_supply.TRUNKS


def test_a_grove_with_nothing_grown_waits_hours(monkeypatch, pack, stored):
    grove = Grove(monkeypatch, pack, trunks=(), planted=0)
    state = _state(**BANK)
    ok, *_ = charcoal_supply.run_charcoal_supply(grove.client, state, now=1000.0)
    assert not ok and not grove.tended and grove.tries == 1  # the first empty search ends the pass
    assert state.custom_data[charcoal_supply.KEY]["next_check"] == 1000.0 + charcoal_supply.EMPTY_RETRY_SECONDS


def test_no_bank_no_charcoal(monkeypatch, pack, stored):
    grove = Grove(monkeypatch, pack)
    ok, detail, *_ = charcoal_supply.run_charcoal_supply(grove.client, _state(), now=1000.0)
    assert not ok and "no furnace bank" in detail and grove.trunks == [6, 5]


def test_logs_go_into_the_bank_only_when_a_visit_asks_for_charcoal(pack):
    pack[OAK] = 12
    assert furnace_bank._pick(SimpleNamespace(), "") is None
    assert furnace_bank._pick(SimpleNamespace(), "", charcoal_supply.charcoal_smelts()) == (OAK, CHARCOAL)
    pack["minecraft:raw_iron"] = 9
    assert furnace_bank._pick(SimpleNamespace(), "", charcoal_supply.charcoal_smelts())[0] == "minecraft:raw_iron"


# --- choosing a pass ---------------------------------------------------------------------

def test_offered_while_fuel_at_home_is_short(stored):
    stored[COAL] = 20
    pick = charcoal_supply.select_charcoal_supply(_state(**BANK), _signals(inventory={CHARCOAL: 8}), True, now=1000.0)
    assert pick.kind is OpportunityKind.CHARCOAL_SUPPLY and "28/64" in pick.reason


@pytest.mark.parametrize("custom, home, ready, signals", [
    ({}, {}, True, _signals()),  # no bank yet
    (BANK, {COAL: 50, CHARCOAL: 14}, True, _signals()),  # reserve is full
    (BANK, {COAL: 50}, True, _signals(inventory={CHARCOAL: 14})),  # carried fuel counts too
    (BANK, {}, False, _signals()),
    (BANK, {}, True, _signals(nearby_hostiles=2)),
    ({**BANK, charcoal_supply.KEY: {"next_check": time.time() + 600}}, {}, True, _signals()),
])
def test_not_offered(stored, custom, home, ready, signals):
    stored.update(home)
    assert charcoal_supply.select_charcoal_supply(_state(**custom), signals, ready) is None


def test_home_works_includes_the_charcoal_job():
    assert OpportunityKind.CHARCOAL_SUPPLY in home_works.KINDS
