"""Read-only sightline preferences and separation from completed shelters."""

from types import SimpleNamespace

import pytest

from baritone_client.common import pearl_sites as sites

ANCHOR = (0, 75, 0)
NEAR = (5, 75, 0)
FAR = (20, 75, 0)


class Survey:
    def __init__(self, monkeypatch, pads, trees=()):
        self.transport = self
        self.floors = {(x + i, y - 1, z + j) for x, y, z in pads for i, j in sites.PAD}
        self.trees = trees
        self.calls = []
        self.dark = True
        self._automation_state = SimpleNamespace(custom_data={})
        monkeypatch.setattr(sites, "_targets", lambda *args: [(5, 74, 0), (20, 74, 0)])

    def dispatch(self, route, params):
        self.calls.append(route)
        if route == "get_state":
            return {"dimension": sites.OVERWORLD, "position": dict(zip("xyz", ANCHOR))}
        if route == "get_block":
            floor = params["y"] == 74
            return dict(id="minecraft:grass_block" if floor else "minecraft:air",
                        block_light=0 if self.dark else 1, loaded=True)
        assert route == "find_blocks"
        center = params["center"]
        found = []
        for cells, block in ((self.floors, "minecraft:grass_block"), (self.trees, "minecraft:oak_leaves")):
            for point in cells:
                if all(abs(v - center[k]) <= sites.RADIUS for k, v in zip("xyz", point)):
                    found.append(dict(zip("xyz", point), block=block))
        return dict(found=found, center=center, dimension=sites.OVERWORLD, complete=True)


def test_clear_pad_before_closer_screened_pad_with_no_extra_reads(monkeypatch):
    trees = {(NEAR[0] + i * 6, 76, NEAR[2] + j * 6) for i, j in sites.BEARINGS}
    client = Survey(monkeypatch, [NEAR, FAR], trees)
    assert sites.sites(client, ANCHOR, set()) == [FAR, NEAR]
    assert client.calls.count("find_blocks") == 2
    assert client.calls.count("get_block") == 2 * 8


def test_screening_never_overrides_light_and_roof_checks(monkeypatch):
    client = Survey(monkeypatch, [NEAR, FAR], {(FAR[0], 77, 1), (1, 76, 0)})
    assert sites.sites(client, ANCHOR, set()) == [NEAR]
    client.dark = False
    assert sites.sites(client, ANCHOR, set()) == []


def test_sighting_still_prefers_lure_range(monkeypatch):
    client = Survey(monkeypatch, [NEAR, FAR], {(1, 76, 0)})
    assert sites.sites(client, ANCHOR, set(), target=(23, 75, 0))[0] == NEAR


@pytest.mark.parametrize("dx,dz,allowed", [(1, 0, False), (7, 7, False), (8, 0, True)])
def test_skip_overlapping_replacement_including_builder_shift(monkeypatch, dx, dz, allowed):
    old = (NEAR[0] - dx, 75, NEAR[2] - dz)
    client = Survey(monkeypatch, [NEAR, FAR])
    record = dict(alternate=list(old), alternate_complete=True)
    client._automation_state.custom_data["pearl_scout"] = record
    assert (NEAR in sites.sites(client, ANCHOR, {old})) is allowed
    assert record == dict(alternate=list(old), alternate_complete=True)
    record["alternate_complete"] = False
    assert NEAR in sites.sites(client, ANCHOR, {old})
