"""Use a dry farm border while retaining fresh crop and travel checks."""

from types import SimpleNamespace

import pytest

from baritone_client.common import farm_crop_identity, farming, food_workstation, wheat_recovery


@pytest.mark.parametrize("mode", ["clear", "changed", "unloaded", "missed", "fenced"])
def test_perimeter_requires_verified_arrival_and_support(monkeypatch, mode):
    trips = []
    client = SimpleNamespace()
    if mode == "fenced":
        monkeypatch.setattr("baritone_client.common.farm_site_travel.farm_position_fenced", lambda *_: True)

    def block(_client, pos):
        if pos != (0, 64, 5):
            return dict(id="minecraft:air", loaded=True)
        return dict(id="minecraft:air" if trips and mode == "changed" else "minecraft:cobblestone",
                    loaded=mode != "unloaded")

    monkeypatch.setattr("baritone_client.common.farm_plot_evidence._block_data", block)
    monkeypatch.setattr(food_workstation, "_fresh_safe_position",
                        lambda *a, **k: (0, 65, 12 if not trips or mode == "missed" else 5))
    monkeypatch.setattr(farming, "goto", lambda _, *pos, **kw: trips.append(pos) or True)
    assert farm_crop_identity._approach_bed(client, 0, 64, 0, 9) == (mode == "clear")
    assert trips == ([] if mode in ("unloaded", "fenced") else [(0, 65, 5)])


def test_home_reserve_scan_is_paced_and_rotates(monkeypatch):
    state = SimpleNamespace(custom_data={"farm_plot": {"origin": [-5, 64, -5]}})
    home, far = (0, 64, 0), (40, 64, 0)
    worker = {}
    def inspect(client, pos, **kw):
        crop = "minecraft:carrots" if pos == home else "minecraft:wheat"
        return SimpleNamespace(irrigated=True, crops={crop}, ripe={crop})
    monkeypatch.setattr(wheat_recovery, "inspect_plot", inspect)
    assert wheat_recovery.ripe_plots(None, state, worker, [far, home], 1)[0] == [home]
    assert wheat_recovery.ripe_plots(None, state, worker, [far, home], 1)[0] == [far]
