"""Cross-check the shipped recipe catalog against the versioned audit ledger."""
from collections import Counter
import csv
from pathlib import Path

from baritone_client.common.crafting_engine import RECIPES, manual_spec, table_slots


def test_coverage_and_resolve_every_grid():
    root = Path(__file__).resolve().parents[1]
    with (root / "docs/crafting-coverage.csv").open(encoding="utf-8") as stream:
        rows = list(csv.DictReader(stream))
    assert len({row["recipe"] for row in rows}) == len(rows) == 1585
    expected = Counter((row["result"], int(row["count"])) for row in rows
                       if row["coverage"] in ("primary", "variant"))
    actual = Counter()
    for item, primary in RECIPES.items():
        for recipe in (primary, *primary.get("variants", [])):
            assert len(recipe["grid"]) in (4, 9)
            assert recipe["output"] > 0
            actual[item, recipe["output"]] += 1
            slots = list(table_slots(recipe))
            assert slots
            assert all(choice.startswith("minecraft:") for _, choices in slots for choice in choices)
            counts = Counter(choices[0] for _, choices in slots)
            spec = manual_spec(item, counts)
            assert spec and not (Counter(i for i, _ in spec["placements"]) - counts)
    assert expected == actual
    assert len(RECIPES) == 912
    assert "minecraft:suspicious_stew" not in RECIPES


def test_wood_family_and_composter():
    assert manual_spec("minecraft:birch_slab", {"minecraft:oak_planks": 3}) is None
    assert manual_spec("minecraft:birch_planks", {"minecraft:oak_log": 1}) is None
    slab = manual_spec("minecraft:birch_slab", {"minecraft:birch_planks": 3})
    assert slab == {"output": 6, "placements": [("minecraft:birch_planks", i) for i in (1, 2, 3)]}
    pack = {"minecraft:oak_slab": 1, "minecraft:birch_slab": 6}
    spec = manual_spec("minecraft:composter", pack)
    assert [i for _, i in spec["placements"]] == [1, 3, 4, 6, 7, 8, 9]
    assert Counter(item for item, _ in spec["placements"]) == pack
    assert manual_spec("minecraft:composter", {"minecraft:birch_slab": 6}) is None


def test_variant_yield_and_table_alignment():
    assert manual_spec("minecraft:stick", {"minecraft:bamboo": 2})["output"] == 1
    sticks = manual_spec("minecraft:stick", {"minecraft:oak_planks": 2})
    assert sticks["output"] == 4
    assert [slot for _, slot in sticks["placements"]] == [1, 4]
    assert manual_spec("minecraft:torch", {"minecraft:charcoal": 1, "minecraft:stick": 1})["output"] == 4


def test_overlapping_selectors_reserve_exact_ingredients(monkeypatch):
    monkeypatch.setitem(RECIPES, "test", {"grid": ["a|b", "a", None, None], "output": 1})
    assert manual_spec("test", {"a": 1, "b": 1})["placements"] == [("b", 1), ("a", 2)]
    assert manual_spec("test", {"a": 1}) is None
