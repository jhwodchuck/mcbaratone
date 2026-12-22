"""Old transient exhaustion earns just one supported retrace, never a fresh budget."""

import pytest

from baritone_client.common import tunnel_miner, tunnel_return
from tests.test_pearl_mine_exit import HOME, ROUTE, recovery, world  # noqa: F401


@pytest.fixture
def stalled(recovery):
    recovery.record.update(return_pending=False, return_attempts=5, return_best_index=len(ROUTE))
    recovery.client.pos = ROUTE[8]
    return recovery


def test_exhausted_ascent_uses_saved_route(stalled):
    assert stalled.go()
    assert stalled.moves == list(reversed(ROUTE[:8]))
    assert stalled.client.pos == HOME and not stalled.client.dug
    assert not stalled.run.custom_data.get("pearl_ascent_pending")
    assert stalled.record["return_attempts"] == 0


def test_consume_before_retreat_even_on_interrupt(stalled, monkeypatch):
    def interrupt(miner):
        assert not tunnel_return.legacy_return_due(stalled.run)
        raise tunnel_miner.MineAbort("hostile mob")

    monkeypatch.setattr(tunnel_miner.TunnelMiner, "retreat", interrupt)
    assert not stalled.go()
    assert tunnel_return.resume_return(stalled.client, stalled.run) is None


def test_new_transient_exhaustion_never_rearms(stalled, monkeypatch):
    stalled.record.update(return_attempts=4, return_pending=True)

    def blocked(miner):
        miner.stats.retreat_reason = "hostile mob"
        return False

    monkeypatch.setattr(tunnel_miner.TunnelMiner, "retreat", blocked)
    assert not stalled.go()
    assert stalled.record["return_attempts"] == 5
    assert stalled.events[-1]["reason"] == "tunnel_exhausted"
    assert tunnel_return.resume_return(stalled.client, stalled.run) is None


@pytest.mark.parametrize("case", ["off_route", "moving", "no_floor", "no_ascent", "partial",
                                  "missing_flag", "advanced", "malformed"])
def test_unrelated_or_unsafe_returns_do_not_rearm(stalled, case):
    if case == "off_route":
        stalled.client.pos = (18, 52, 1)
    elif case == "moving":
        stalled.client.pathing = True
    elif case == "no_floor":
        x, y, z = stalled.client.pos
        stalled.client.blocks.pop((x, y - 1, z))
    elif case == "no_ascent":
        stalled.run.custom_data.pop("pearl_ascent_pending")
    elif case == "partial":
        stalled.record["return_attempts"] = 4
    elif case == "missing_flag":
        stalled.record.pop("return_pending")
    elif case == "advanced":
        stalled.record["return_best_index"] = 8
    else:
        stalled.record["return_attempts"] = 5.0
    assert tunnel_return.resume_return(stalled.client, stalled.run) is None
    assert not stalled.moves


def test_invalid_route_cannot_starve_local_work(stalled):
    stalled.record["spine"][1] = [999, 100, 0]
    assert "invalid" in tunnel_return.resume_return(stalled.client, stalled.run)
    assert tunnel_return.resume_return(stalled.client, stalled.run) is None
    assert not stalled.moves
