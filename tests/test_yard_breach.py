from types import SimpleNamespace

import pytest

from baritone_client.automator import yard_breach as deck


@pytest.fixture
def site(monkeypatch):
    state = SimpleNamespace(custom_data={"animal_pen": {"origin": [0, 60, 0]}})
    events = []
    monkeypatch.setattr(deck, "emit_diagnostic", lambda event, **fields: events.append(fields))
    rows = [dict(x=x, y=64, z=z, block=deck.PAVING) for x in range(-5, 12) for z in range(-5, 12)
            if not ((x, z) == (-2, 2) or (0 <= x <= 6 and 0 <= z <= 6))]
    scan = dict(center=dict(x=3, y=64, z=3), dimension="minecraft:overworld", requested_chunks=4,
                scanned_chunks=4, complete=True, found=rows, count=len(rows))
    blocks = {}

    def read(client, route, **kw):
        if route == "find_blocks":
            assert kw["center"] == scan["center"] and kw["blocks"] == [deck.PAVING]
            return scan
        assert route == "get_block"
        if (kw["x"], kw["z"]) != (-2, 2) or kw["y"] < 62:
            return dict(loaded=True, id="minecraft:stone")
        return blocks.get(kw["y"], dict(loaded=True, id="minecraft:air", block_light=int(kw["y"] >= 63)))

    monkeypatch.setattr(deck, "_read", read)
    return state, events, scan, blocks


def test_daylit_paving_can_hide_a_dark_drop(site):
    state, events, _, _ = site
    deck.inspect_deck(None, state, 65)
    assert events[0]["position"] == (-2, 64, 2)
    assert events[0]["reason"] == "open_drop" and events[0]["depth"] == 3 and events[0]["lower_dark"]
    deck.inspect_deck(None, state, 65)
    assert events[1]["reason"] == "sampled"
    assert events[1]["checked"] == deck.BATCH


@pytest.mark.parametrize("case", ["partial", "unloaded", "stairs", "no_light", "shallow", "rail"])
def test_paving_gap_requires_positive_loaded_air_evidence(site, case):
    state, events, scan, blocks = site
    if case == "partial":
        scan["scanned_chunks"] = 2
    if case == "unloaded":
        blocks[64] = dict(loaded=False, id="minecraft:air")
    if case == "no_light":
        blocks[63] = dict(loaded=True, id="minecraft:air")
    if case == "stairs":
        blocks[64] = dict(loaded=True, id="minecraft:stone_stairs")
    if case == "shallow":
        blocks[63] = dict(loaded=True, id="minecraft:stone")
    if case == "rail":
        blocks[65] = dict(loaded=True, id="minecraft:oak_fence")
    deck.inspect_deck(None, state, 65)
    expected = "sampled" if case in {"stairs", "shallow", "rail"} else "unverified"
    assert events[0]["reason"] == expected


def test_control_interrupt_not_swallowed(site, monkeypatch):
    def interrupt(*args):
        raise deck.INTERRUPTS[0]("interrupted")

    monkeypatch.setattr(deck, "_edges", interrupt)
    with pytest.raises(deck.INTERRUPTS[0]):
        deck.inspect_deck(None, site[0], 65)
