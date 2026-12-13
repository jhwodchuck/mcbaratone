"""Refine raw stone into polished blocks for everything the base builds.

The wall, the storehouse and the stone re-clad are built only from polished
stone. Polished stone never generates in the world, so Baritone can be told
to avoid breaking exactly what the bot built and nothing else: protecting
plain cobblestone made every route anywhere avoid breaking it.

Each polished block is a 2x2 crafting recipe of its raw stone, four in, four
out, with no fuel: cobbled deepslate, andesite, diorite and granite. The
bridge's ``craft`` command has no recipe for them, so they are clicked into
the crafting-table grid by the shared harness. Cobblestone would need
smelting into stone first and is left out.
"""

from __future__ import annotations

import math
from typing import Any, Dict, Mapping

#: (polished block, the raw stone it is crafted from), in using order.
RECIPES = (
    ("minecraft:polished_deepslate", "minecraft:cobbled_deepslate"),
    ("minecraft:polished_andesite", "minecraft:andesite"),
    ("minecraft:polished_diorite", "minecraft:diorite"),
    ("minecraft:polished_granite", "minecraft:granite"),
)
REFINED = tuple(polished for polished, _raw in RECIPES)
RAW = tuple(raw for _polished, raw in RECIPES)
#: The 2x2 top-left corner of the crafting-table grid.
GRID = (1, 2, 4, 5)
PER_CRAFT = 4


def _carried(counts: Mapping[str, Any], item: str) -> int:
    value = counts.get(item, 0) if isinstance(counts, Mapping) else 0
    return max(0, value) if type(value) is int else 0


def refined_counts(counts: Mapping[str, Any]) -> Dict[str, int]:
    """Carried polished stone ready to place, by block, in using order."""
    found = {item: _carried(counts, item) for item in REFINED}
    return {item: n for item, n in found.items() if n > 0}


def usable_stone(counts: Mapping[str, Any]) -> int:
    """Polished stone plus raw stone that refines one for one."""
    return sum(_carried(counts, item) for item in REFINED + RAW)


def _inventory(client: Any) -> Dict[str, int]:
    from ..common.inventory import get_inventory

    try:
        counts = get_inventory(client)
    except Exception:
        return {}
    return counts if isinstance(counts, dict) else {}


def refine(client: Any, wanted: int) -> int:
    """Craft carried raw stone until ``wanted`` polished are carried; return how many are."""
    from ..common import harness_ops

    have = sum(refined_counts(_inventory(client)).values())
    for polished, raw in RECIPES:
        short = wanted - have
        if short <= 0:
            break
        crafts = min(_carried(_inventory(client), raw) // PER_CRAFT, math.ceil(short / PER_CRAFT))
        if crafts <= 0:
            continue
        try:
            if harness_ops.ensure_crafting_table_open(client):
                harness_ops.craft_recipe_manual(
                    client, polished, [(raw, slot) for slot in GRID],
                    crafts=crafts, output_per_recipe=PER_CRAFT,
                )
            else:
                print("REFINED STONE: no crafting table to refine stone at")
                break
        except Exception as exc:
            print(f"REFINED STONE: crafting {polished} failed ({exc})")
        finally:
            try:  # a screen left open swallows the next use_item click
                client.transport.dispatch("close_screen", {})
            except Exception:
                pass
        after = sum(refined_counts(_inventory(client)).values())
        if after <= have:
            print(f"REFINED STONE: crafting {polished} from {raw} made nothing")
        have = after
    return have


def fetch_refined(client: Any, state: Any, wanted: int) -> int:
    """Carry ``wanted`` polished stone: banked polished first, then raw refined here."""
    from ..common.food_supply import _base_anchor
    from ..common.home_respawn import withdraw_from_home_containers
    from .spent_gear import HOME_RADIUS, HOME_VERTICAL

    def have() -> int:
        return sum(refined_counts(_inventory(client)).values())

    if have() >= wanted:
        return have()
    anchor = _base_anchor(state)
    if anchor is not None:
        for item in REFINED + RAW:
            counts = _inventory(client)
            short = wanted - sum(refined_counts(counts).values()) - sum(_carried(counts, r) for r in RAW)
            if short <= 0:
                break
            if item in RAW:
                short = PER_CRAFT * math.ceil(short / PER_CRAFT)
            try:
                withdraw_from_home_containers(
                    client, state, item, _carried(counts, item) + short,
                    origin=anchor, radius=HOME_RADIUS, max_vertical=HOME_VERTICAL, recovery=True,
                )
            except Exception as exc:
                print(f"REFINED STONE: could not fetch {item} ({exc})")
    return refine(client, wanted)


__all__ = ["RAW", "RECIPES", "REFINED", "fetch_refined", "refine", "refined_counts", "usable_stone"]
