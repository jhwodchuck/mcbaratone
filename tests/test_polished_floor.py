"""Keep finished paving distinct from soil, loose fill and mine sites."""

from baritone_client.automator import (
    cane_machine, crafter_machine, iron_stockpile, machine_sites, wall_debris, wall_yard,
)
from baritone_client.common import base

POLISHED = "minecraft:polished_andesite"


def test_mixed_starter_floor_counts_all_tiles(monkeypatch):
    monkeypatch.setattr(base, "wait_for_chunk_loaded", lambda *args: True)
    monkeypatch.setattr(base, "_house_door_aligned", lambda *args: True)
    monkeypatch.setattr(base, "house_interior_clutter", lambda *args: [])
    materials = (POLISHED, "minecraft:cobblestone", "minecraft:cobbled_deepslate")
    monkeypatch.setattr(base, "_house_block_id", lambda client, x, y, z: materials[x % 3])
    progress = base.summarize_house_progress(None, 0, 64, 0)
    assert progress["floor"] == progress["floor_total"] == 49
    for invalid in ("", "minecraft:air", "minecraft:polished_andesite_slab", "minecraft:dirt"):
        assert not base._matches_house_role(invalid, "floor")


def test_paving_supports_maintenance_and_machines():
    for allowed in (wall_debris.GROUND, wall_yard.GROUND, machine_sites.CANE_FLOOR,
                    machine_sites.CRAFTER_FLOOR, cane_machine.FLOOR, crafter_machine.FLOOR):
        assert POLISHED in allowed
        assert POLISHED + "_slab" not in allowed
    for restricted in (cane_machine.SOIL, machine_sites.CANE_SOIL, iron_stockpile.GROUND,
                       wall_yard.FILL):
        assert POLISHED not in restricted
