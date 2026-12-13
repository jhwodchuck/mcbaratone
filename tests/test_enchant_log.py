"""Enchanted items in a scanned chest are reported once (live A1 2026-12-13)."""

from types import SimpleNamespace

from baritone_client.common import enchant_log

BOOK = {
    "slot": 4, "id": "minecraft:enchanted_book", "count": 1,
    "enchantments": [], "stored_enchantments": [
        {"id": "minecraft:unbreaking", "level": 3}, {"id": "minecraft:mending", "level": 1}],
}
SWORD = {
    "slot": 9, "id": "minecraft:iron_sword", "count": 1,
    "enchantments": [{"id": "minecraft:sharpness", "level": 2}], "stored_enchantments": [],
}
PLAIN = {"slot": 0, "id": "minecraft:book", "count": 3, "enchantments": [], "stored_enchantments": []}


def test_describe_names_stored_and_applied_enchantments():
    assert enchant_log.describe(BOOK) == "mending 1, unbreaking 3"
    assert enchant_log.describe(SWORD) == "sharpness 2"
    assert enchant_log.describe(PLAIN) == ""
    assert enchant_log.describe({"stored_enchantments": [{"id": ""}, "junk", {"id": "x:y", "level": "?"}]}) == "y"


def test_each_enchanted_slot_is_printed_once(capsys):
    client = SimpleNamespace()
    assert enchant_log.report_enchanted(client, (1, 70, -2), [PLAIN, BOOK, SWORD]) == 2
    out = capsys.readouterr().out
    assert "STORAGE: enchanted_book at (1, 70, -2) slot 4: mending 1, unbreaking 3" in out
    assert "STORAGE: iron_sword at (1, 70, -2) slot 9: sharpness 2" in out
    assert enchant_log.report_enchanted(client, (1, 70, -2), [BOOK, SWORD]) == 0
    assert capsys.readouterr().out == ""
    assert enchant_log.report_enchanted(client, (5, 70, -2), [BOOK]) == 1, "another chest is new"


def test_a_report_never_breaks_a_scan():
    class Frozen:
        __slots__ = ()

    assert enchant_log.report_enchanted(Frozen(), (1, 2, 3), [BOOK]) == 0
    assert enchant_log.report_enchanted(SimpleNamespace(), ("x",), [BOOK]) == 0


def test_container_scans_report_enchanted_slots(monkeypatch):
    from baritone_client.common import storage_catalog

    reported = []
    monkeypatch.setattr(enchant_log, "report_enchanted",
                        lambda _c, pos, slots: reported.append((pos, [s["slot"] for s in slots])))
    monkeypatch.setattr("baritone_client.common.chest_pairs.complete_screen",
                        lambda screen: {"slots": screen["slots"]})
    monkeypatch.setattr("baritone_client.common.chest_pairs.observed_dimension", lambda _c: "minecraft:overworld")
    monkeypatch.setattr(storage_catalog, "catalog_for",
                        lambda _c, _s: SimpleNamespace(observe_inventory=lambda *a, **k: {"ok": 1}))
    slots = [dict(PLAIN, slot=n) for n in range(63)]
    slots[4] = BOOK
    assert storage_catalog.observe_open_container(object(), (1, 70, -2), {"slots": slots}) == {"ok": 1}
    assert reported == [((1, 70, -2), list(range(27)))], "only the container's own 27 slots"
