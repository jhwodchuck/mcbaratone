"""Refine raw stone into polished blocks for everything the base builds.

The wall, the storehouse and the stone re-clad are built only from polished
stone. Polished stone never generates in the world, so Baritone can be told
to avoid breaking exactly what the bot built and nothing else: protecting
plain cobblestone made every route anywhere avoid breaking it.

Each polished block is a 2x2 crafting recipe of its raw stone, four in, four
out, with no fuel: cobbled deepslate, andesite, diorite and granite. The shared harness
crafts them at a crafting table. Cobblestone would need
smelting into stone first and is left out.
"""

from __future__ import annotations

import math
from typing import Any, Dict, Mapping

from ..common.crafting_engine import manual_spec
from ..common.tasks import PlayerDeathDetected, SurvivalRecoveryRequired

#: (polished block, the raw stone it is crafted from), in using order.
RECIPES = (
    ("minecraft:polished_deepslate", "minecraft:cobbled_deepslate"),
    ("minecraft:polished_andesite", "minecraft:andesite"),
    ("minecraft:polished_diorite", "minecraft:diorite"),
    ("minecraft:polished_granite", "minecraft:granite"),
)
REFINED = tuple(polished for polished, _raw in RECIPES)
RAW = tuple(raw for _polished, raw in RECIPES)
PER_CRAFT = 4


def _carried(counts: Mapping[str, Any], item: str) -> int:
    value = counts.get(item, 0) if isinstance(counts, Mapping) else 0
    return max(0, value) if type(value) is int else 0


def refined_counts(counts: Mapping[str, Any]) -> Dict[str, int]:
    """Carried polished stone ready to place, by block, in using order."""
    found = {item: _carried(counts, item) for item in REFINED}
    return {item: n for item, n in found.items() if n > 0}


def usable_stone(counts: Mapping[str, Any]) -> int:
    """Each recipe requires four blocks of the same raw material."""
    return sum(refined_counts(counts).values()) + sum(
        _carried(counts, raw) // PER_CRAFT * PER_CRAFT for raw in RAW
    )


def home_counts(state: Any) -> Dict[str, int]:
    """Catalog hints only, limited to eligible home containers."""
    from ..common.food_supply import _base_anchor
    from ..common.storage_catalog import catalog_for
    from ..common.warehouse_planner import _player_sites
    from .spent_gear import HOME_RADIUS, HOME_VERTICAL

    anchor = _base_anchor(state)
    if anchor is None or not getattr(state, "checkpoint_dir", None):
        return {}
    counts = {}
    try:
        catalog = catalog_for(None, state)
        protected = _player_sites(catalog.list_containers())
        for item in REFINED + RAW:
            for row in catalog.find_item(item):
                pos = (row["x"], row["y"], row["z"])
                if (row["dimension"] == "minecraft:overworld"
                        and (row["dimension"], pos) not in protected
                        and abs(pos[1] - anchor[1]) <= HOME_VERTICAL
                        and math.hypot(pos[0] - anchor[0], pos[2] - anchor[2]) <= HOME_RADIUS):
                    counts[item] = counts.get(item, 0) + _carried(row, "count")
    except (PlayerDeathDetected, SurvivalRecoveryRequired):
        raise
    except Exception:
        return {}
    return counts


def material_available(state: Any, counts: Mapping[str, Any]) -> bool:
    """Only matching pack and home remainders can complete a batch."""
    if usable_stone(counts):
        return True
    home = home_counts(state)
    return usable_stone({item: _carried(counts, item) + n for item, n in home.items()}) > 0


def _inventory(client: Any) -> Dict[str, int]:
    from ..common.inventory import get_inventory

    try:
        counts = get_inventory(client)
    except (PlayerDeathDetected, SurvivalRecoveryRequired):
        raise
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
        counts = _inventory(client)
        crafts = min(_carried(counts, raw) // PER_CRAFT, math.ceil(short / PER_CRAFT))
        spec = manual_spec(polished, counts)
        if crafts <= 0 or spec is None:
            continue
        try:
            if harness_ops.ensure_crafting_table_open(client):
                if not harness_ops.craft_recipe_manual(
                    client, polished, spec["placements"],
                    crafts=crafts, output_per_recipe=spec["output"],
                ):
                    return sum(refined_counts(_inventory(client)).values())
            else:
                print("REFINED STONE: no crafting table to refine stone at")
                break
        except (PlayerDeathDetected, SurvivalRecoveryRequired):
            raise
        except Exception as exc:
            print(f"REFINED STONE: crafting {polished} failed ({exc})")
            break
        finally:
            try:  # a screen left open swallows the next use_item click
                client.transport.dispatch("close_screen", {})
            except (PlayerDeathDetected, SurvivalRecoveryRequired):
                raise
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

    counts = _inventory(client)
    if usable_stone(counts) >= wanted:
        return refine(client, wanted)
    anchor = _base_anchor(state)
    if anchor is not None:
        home = home_counts(state)
        for item in REFINED + RAW:
            short = wanted - usable_stone(counts)
            if short <= 0:
                break
            carried = _carried(counts, item)
            available = carried + _carried(home, item)
            if item in RAW:
                # Only withdraw up to a complete batch, including any carried remainder.
                available -= available % PER_CRAFT
                target = carried - carried % PER_CRAFT + PER_CRAFT * math.ceil(short / PER_CRAFT)
            else:
                target = carried + short
            target = min(target, available)
            if target <= carried:
                continue
            try:
                withdraw_from_home_containers(
                    client, state, item, target,
                    origin=anchor, radius=HOME_RADIUS, max_vertical=HOME_VERTICAL, recovery=True,
                )
            except (PlayerDeathDetected, SurvivalRecoveryRequired):
                raise
            except Exception as exc:
                print(f"REFINED STONE: could not fetch {item} ({exc})")
            if getattr(client, "_storage_survival_abort", False):
                raise SurvivalRecoveryRequired("stone withdrawal interrupted by survival recovery")
            counts = _inventory(client)
    return refine(client, wanted)


__all__ = ["RAW", "RECIPES", "REFINED", "fetch_refined", "home_counts", "material_available",
           "refine", "refined_counts", "usable_stone"]
