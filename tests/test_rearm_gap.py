"""One last retrace for an ascent stranded by the old floor handling."""

import pytest

from baritone_client.common import tunnel_miner, tunnel_return
from tests.test_pearl_mine_exit import HOME, ROUTE, recovery, world  # noqa: F401


@pytest.fixture
def exhausted(recovery):
    recovery.record.pop("return_pending")
    recovery.record.update(return_attempts=2, return_best_index=len(ROUTE))
    recovery.client.pos = ROUTE[8]
    return recovery


def test_legacy_ascent_dispatch_retraces_to_entrance(exhausted):
    assert exhausted.go()
    assert exhausted.client.pos == HOME
    assert exhausted.moves == list(reversed(ROUTE[:8]))
    assert exhausted.events[-1]["reason"] == "tunnel_verified"
    assert not exhausted.run.custom_data.get("pearl_ascent_pending")


@pytest.mark.parametrize("reason", ["unsupported", "controls busy"])
def test_one_extra_try_only(exhausted, monkeypatch, reason):
    def failed(miner):
        miner.stats.retreat_reason = reason
        return False

    monkeypatch.setattr(tunnel_miner.TunnelMiner, "retreat", failed)
    assert not exhausted.go()
    assert exhausted.events[-1]["reason"] == "tunnel_exhausted"
    assert tunnel_return.resume_return(exhausted.client, exhausted.run) is None


def test_real_progress_earns_normal_retries(exhausted, monkeypatch):
    def advanced(miner):
        exhausted.client.pos = ROUTE[4]
        miner.stats.retreat_reason = "interrupted"
        return False

    monkeypatch.setattr(tunnel_miner.TunnelMiner, "retreat", advanced)
    assert not exhausted.go()
    assert exhausted.record["return_best_index"] == 4
    assert exhausted.record["return_pending"] and exhausted.record["return_attempts"] == 0


@pytest.mark.parametrize("case", ["off_route", "new", "not_climbing", "moving", "already_advanced"])
def test_no_unrelated_rearm(exhausted, case):
    if case == "off_route":
        exhausted.client.pos = (18, 52, 1)
    elif case == "new":
        exhausted.record["return_pending"] = False
    elif case == "not_climbing":
        exhausted.run.custom_data.pop("pearl_ascent_pending")
    elif case == "moving":
        exhausted.client.pathing = True
    else:
        exhausted.record["return_best_index"] = 4
    assert tunnel_return.resume_return(exhausted.client, exhausted.run) is None
    assert not exhausted.moves
