"""Load-and-leave furnace visits against a fake furnace menu."""

from types import SimpleNamespace

from baritone_client.common import furnace_tending, harness_ops

RAW, INGOT, COAL = "minecraft:raw_iron", "minecraft:iron_ingot", "minecraft:coal"
GOLD = "minecraft:raw_gold"
POS = (10, 65, 12)  # placeholder furnace


class Kitchen:
    """Furnaces, a 36-slot pack, a cursor, and the clicks a furnace menu takes."""

    def __init__(self, monkeypatch, pack=(), furnaces=None, pack_slots=36):
        self.pack = {3 + i: None for i in range(pack_slots)}
        for slot, (item, count) in zip(self.pack, pack):
            self.pack[slot] = [item, count]
        self.furnaces = {pos: {i: list(v) if v else None for i, v in contents.items()}
                         for pos, contents in (furnaces or {POS: {0: None, 1: None, 2: None}}).items()}
        self.open = None
        self.cursor = None
        self.sync = 7
        self.calls = []
        self.burn = {pos: 0 for pos in self.furnaces}
        from baritone_client.common import container_reads

        monkeypatch.setattr(container_reads, "approach_container", lambda _client, pos: pos in self.furnaces)
        monkeypatch.setattr(container_reads, "_stand_block", lambda *_: "minecraft:furnace")
        monkeypatch.setattr(harness_ops, "open_container", self.open_at)
        self.client = SimpleNamespace(transport=SimpleNamespace(dispatch=self.dispatch))

    def open_at(self, _client, pos, **_k):
        if pos not in self.furnaces:
            return False
        self.open = pos
        return True

    def _slots(self):
        furnace = self.furnaces[self.open]
        return {**{i: furnace[i] for i in (0, 1, 2)}, **self.pack}

    def _set(self, slot, value):
        value = value if value and value[1] > 0 else None
        if slot < 3:
            self.furnaces[self.open][slot] = value
        else:
            self.pack[slot] = value

    def carried(self, item):
        return sum(v[1] for v in self.pack.values() if v and v[0] == item)

    def dispatch(self, route, payload=None):
        payload = payload or {}
        self.calls.append(route)
        if route == "get_screen":
            if self.open is None:
                return {"type": "InventoryMenu"}
            return {"type": "FurnaceMenu", "sync_id": self.sync, "slots": [
                {"slot": i, "id": v[0], "count": v[1], "plain_for_crafting": True} if v else {"slot": i, "id": "minecraft:air", "count": 0}
                for i, v in self._slots().items()]}
        if route == "close_screen":
            if self.cursor:
                self._stow(self.cursor)
                self.cursor = None
            self.open = None
            return {}
        assert self.open is not None and payload.get("sync_id") == self.sync
        try:
            return self._change(route, payload)
        finally:
            self._light()

    def _light(self):
        """A cold furnace with input and fuel lights at once, burning its first coal."""
        pos, furnace = self.open, self.furnaces[self.open]
        if furnace[0] and furnace[1] and self.burn[pos] == 0:
            furnace[1][1] -= 1
            furnace[1] = furnace[1] if furnace[1][1] else None
            self.burn[pos] = 8

    def _change(self, route, payload):
        slots = self._slots()
        if route == "inventory_click" and payload["type"] == "QUICK_MOVE":
            item = slots[payload["slot"]]
            left = self._stow(list(item))
            self._set(payload["slot"], [item[0], left] if left else None)
        elif route == "inventory_click":
            self._click(payload["slot"], payload["button"], slots)
        elif route == "smelt_items":
            source, target = payload["input_slot"], slots[0]
            item = slots[source]
            if target and target[0] != item[0]:
                return {"success": False}
            moved = min(item[1], 64 - (target[1] if target else 0))
            self._set(0, [item[0], (target[1] if target else 0) + moved])
            self._set(source, [item[0], item[1] - moved])
            return {"data": {"moved": True, "postcondition_verified": True}}
        return {}

    def _click(self, slot, button, slots):
        held = slots[slot]
        if self.cursor is None:
            if held:
                take = held[1] if button == 0 else (held[1] + 1) // 2
                self.cursor = [held[0], take]
                self._set(slot, [held[0], held[1] - take])
            return
        if slot == 2:
            return  # nothing is put into the output
        if held and held[0] != self.cursor[0]:
            if button == 0:
                self._set(slot, self.cursor)
                self.cursor = held
            return
        put = self.cursor[1] if button == 0 else 1
        put = min(put, 64 - (held[1] if held else 0))
        self._set(slot, [self.cursor[0], (held[1] if held else 0) + put])
        self.cursor = [self.cursor[0], self.cursor[1] - put] if self.cursor[1] > put else None

    def _stow(self, stack):
        item, count = stack
        for slot, value in self.pack.items():
            if value and value[0] == item and value[1] < 64:
                room = min(64 - value[1], count)
                value[1] += room
                count -= room
        for slot, value in self.pack.items():
            if count and value is None:
                self.pack[slot] = [item, count]
                count = 0
        return count

    def smelt(self, seconds):
        """Run every furnace for ``seconds``: an item per ten, a coal per eight items."""
        for pos, furnace in self.furnaces.items():
            for _ in range(int(seconds // 10)):
                if not furnace[0]:
                    break
                if self.burn[pos] == 0:
                    if not furnace[1]:
                        break
                    furnace[1][1] -= 1
                    furnace[1] = furnace[1] if furnace[1][1] else None
                    self.burn[pos] = 8
                self.burn[pos] -= 1
                product = {RAW: INGOT, GOLD: "minecraft:gold_ingot",
                           "minecraft:porkchop": "minecraft:cooked_porkchop",
                           "minecraft:raw_copper": "minecraft:copper_ingot"}[furnace[0][0]]
                furnace[0][1] -= 1
                furnace[0] = furnace[0] if furnace[0][1] else None
                furnace[2] = [product, (furnace[2][1] if furnace[2] else 0) + 1]


def _tend(kitchen, **kwargs):
    kwargs.setdefault("load", RAW)
    kwargs.setdefault("output", INGOT)
    kwargs.setdefault("fuel", COAL)
    return furnace_tending.tend_furnace(kitchen.client, POS, **kwargs)


def test_a_visit_loads_a_stack_with_just_the_coal_it_needs_and_leaves(monkeypatch):
    kitchen = Kitchen(monkeypatch, pack=[(RAW, 20), (COAL, 30)])
    visit = _tend(kitchen)
    # Three coal go in; the furnace lights on the first and burns it at once.
    assert (visit.loaded, visit.fuelled, visit.input_count, visit.fuel_count) == (20, 3, 20, 2)
    assert kitchen.carried(RAW) == 0 and kitchen.carried(COAL) == 27
    assert kitchen.open is None and kitchen.cursor is None
    assert visit.seconds_left == 200.0 and not visit.problem


def test_the_next_visit_collects_what_was_made_and_reloads(monkeypatch):
    kitchen = Kitchen(monkeypatch, pack=[(RAW, 20), (COAL, 30)])
    _tend(kitchen)
    kitchen.smelt(200)
    kitchen.pack[5] = [RAW, 8]
    visit = _tend(kitchen)
    assert visit.collected == {INGOT: 20}
    assert kitchen.carried(INGOT) == 20
    assert (visit.loaded, visit.input_count) == (8, 8)
    assert visit.fuel_count == 1  # eight more items need one more coal


def test_a_partly_smelted_batch_is_collected_and_topped_up_with_the_same_item(monkeypatch):
    kitchen = Kitchen(monkeypatch, pack=[(RAW, 30), (COAL, 10)],
                      furnaces={POS: {0: [RAW, 10], 1: [COAL, 1], 2: [INGOT, 6]}})
    visit = _tend(kitchen)
    assert visit.collected == {INGOT: 6}
    assert visit.input_count == 40
    assert visit.fuel_count == 5  # ceil(40 / 8)


def test_another_item_smelting_is_never_evicted(monkeypatch):
    kitchen = Kitchen(monkeypatch, pack=[(RAW, 20), (COAL, 10)],
                      furnaces={POS: {0: [GOLD, 5], 1: [COAL, 1], 2: None}})
    visit = _tend(kitchen)
    assert visit.loaded == 0 and visit.input_item == GOLD
    assert kitchen.carried(RAW) == 20
    assert "smelt_items" not in kitchen.calls  # never even asked: the bridge would refuse


def test_no_fuel_means_no_input_left_to_sit_there(monkeypatch):
    kitchen = Kitchen(monkeypatch, pack=[(RAW, 20)])
    visit = _tend(kitchen)
    assert visit.loaded == 0 and kitchen.carried(RAW) == 20
    assert "smelt_items" not in kitchen.calls


def test_fuel_already_in_the_slot_is_enough_to_load(monkeypatch):
    kitchen = Kitchen(monkeypatch, pack=[(RAW, 16)],
                      furnaces={POS: {0: None, 1: [COAL, 2], 2: None}})
    visit = _tend(kitchen)
    assert visit.loaded == 16 and visit.fuel_count == 1  # it lit, burning one; none carried to add


def test_an_empty_furnace_gets_no_fuel(monkeypatch):
    kitchen = Kitchen(monkeypatch, pack=[(COAL, 10)])
    visit = _tend(kitchen)
    assert visit.fuelled == 0 and kitchen.carried(COAL) == 10


def test_output_of_another_kind_left_in_the_furnace_blocks_a_new_load(monkeypatch):
    kitchen = Kitchen(monkeypatch, pack=[(RAW, 20), (COAL, 10)], pack_slots=2,
                      furnaces={POS: {0: None, 1: None, 2: ["minecraft:cooked_beef", 5]}})
    visit = _tend(kitchen)
    assert visit.problem == "no room in the pack for all the output"
    assert visit.loaded == 0 and visit.output_left == 5


def test_a_fuel_transfer_that_does_not_add_up_is_reported(monkeypatch):
    kitchen = Kitchen(monkeypatch, pack=[(RAW, 20), (COAL, 30)])
    clicks = []
    real = kitchen._click

    def drop_one(slot, button, slots):
        clicks.append(button)
        if button == 1 and len(clicks) == 3:
            return  # a lost click
        real(slot, button, slots)

    kitchen._click = drop_one
    visit = _tend(kitchen)
    assert visit.problem == "the fuel transfer was not verified"
    assert kitchen.cursor is None  # closing the furnace hands the stack back


def test_a_lost_click_at_a_burning_furnace_is_not_mistaken_for_lighting(monkeypatch):
    kitchen = Kitchen(monkeypatch, pack=[(RAW, 14), (COAL, 30)],
                      furnaces={POS: {0: [RAW, 10], 1: None, 2: None}})
    kitchen.burn[POS] = 5  # already alight: no coal burns as the fuel lands
    clicks = []
    real = kitchen._click

    def drop_one(slot, button, slots):
        clicks.append(button)
        if button == 1 and len(clicks) == 3:
            return
        real(slot, button, slots)

    kitchen._click = drop_one
    visit = _tend(kitchen)
    assert visit.fuel_count == 2  # one short of the three wanted: the same as a furnace lighting
    assert visit.problem == "the fuel transfer was not verified"


def test_coal_that_lands_outside_the_fuel_slot_is_reported(monkeypatch):
    kitchen = Kitchen(monkeypatch, pack=[(RAW, 20), (COAL, 30)])
    stray = max(kitchen.pack)  # an empty pack slot
    real = kitchen._click
    misses = []

    def misdirect(slot, button, slots):
        if button == 1 and slot == 1 and len(misses) < 2:
            misses.append(slot)
            slot, slots = stray, kitchen._slots()
        real(slot, button, slots)

    kitchen._click = misdirect
    visit = _tend(kitchen)
    assert kitchen.pack[stray] == [COAL, 2]
    assert visit.problem == "the fuel transfer was not verified"


def test_a_furnace_that_will_not_open_is_reported(monkeypatch):
    kitchen = Kitchen(monkeypatch, pack=[(RAW, 20), (COAL, 30)])
    visit = furnace_tending.tend_furnace(kitchen.client, (0, 0, 0), load=RAW, output=INGOT, fuel=COAL)
    assert not visit.opened and "could not open" in visit.problem


def test_missing_output_without_matching_pack_gain_is_not_production(monkeypatch):
    kitchen = Kitchen(monkeypatch, furnaces={POS: {0: None, 1: None, 2: [INGOT, 6]}})
    monkeypatch.setattr(kitchen, "_stow", lambda *a: None)
    visit = _tend(kitchen)
    assert not visit.collected and "not verified" in visit.problem


def test_changed_screen_during_loading_never_receives_fuel_or_credit(monkeypatch):
    kitchen = Kitchen(monkeypatch, pack=[(RAW, 8), (COAL, 1)])
    change = kitchen._change

    def switch(route, payload):
        result = change(route, payload)
        if route == "smelt_items":
            kitchen.sync += 1
        return result

    kitchen._change = switch
    visit = _tend(kitchen)
    assert not visit.loaded and not visit.fuelled and "screen changed" in visit.problem
    assert "inventory_click" not in kitchen.calls


def test_unverified_transfer_gets_no_loading_credit(monkeypatch):
    kitchen = Kitchen(monkeypatch, pack=[(RAW, 8), (COAL, 1)])
    change = kitchen._change

    def reject(route, payload):
        change(route, payload)
        return {"moved": False}

    kitchen._change = reject
    visit = _tend(kitchen)
    assert not visit.loaded and not visit.fuelled and "not verified" in visit.problem


def test_iron_plank_budget_keeps_emergency_boards(monkeypatch):
    wood = "minecraft:oak_planks"
    kitchen = Kitchen(monkeypatch, pack=[(RAW, 6), (wood, 8)])
    result = furnace_tending.tend_furnace(kitchen.client, POS, load=RAW, output=INGOT, fuel=wood,
                                          fuel_budget=4, fuel_floor=4)
    assert result.loaded == 6 and result.fuelled == 4
    assert kitchen.carried(wood) == 4


def test_iron_restock_refuses_a_larger_custom_fuel_stack(monkeypatch):
    wood = "minecraft:oak_planks"
    kitchen = Kitchen(monkeypatch, pack=[(RAW, 6), (wood, 8), (wood, 20)])

    def mixed(route, payload):
        result = kitchen.dispatch(route, payload)
        if route == "get_screen" and result.get("slots"):
            result["slots"][5]["plain_for_crafting"] = False
        return result

    kitchen.client.transport.dispatch = mixed
    result = furnace_tending.tend_furnace(kitchen.client, POS, load=RAW, output=INGOT, fuel=wood,
                                          fuel_budget=4, fuel_floor=4)
    assert result.problem == "iron ingredients unverified"
    assert not result.loaded and not result.fuelled
    assert kitchen.carried(wood) == 28 and kitchen.carried(RAW) == 6


def test_iron_restock_leaves_other_input_and_custom_existing_fuel_alone(monkeypatch):
    for slot, item in ((0, GOLD), (1, "minecraft:charcoal")):
        contents = {0: None, 1: None, 2: None}
        contents[slot] = [item, 1]
        kitchen = Kitchen(monkeypatch, pack=[(RAW, 4), (COAL, 1)], furnaces={POS: contents})

        def existing(route, payload):
            result = kitchen.dispatch(route, payload)
            if route == "get_screen" and slot == 1:
                result["slots"][1]["plain_for_crafting"] = False
            return result

        kitchen.client.transport.dispatch = existing
        visit = furnace_tending.tend_furnace(kitchen.client, POS, load=RAW, output=INGOT, fuel=COAL,
                                             fuel_budget=3, fuel_floor=4)
        assert visit.problem == "iron ingredients unverified"
        assert "smelt_items" not in kitchen.calls and "inventory_click" not in kitchen.calls
