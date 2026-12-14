import importlib.util
from pathlib import Path

import pytest

MODULE_PATH = Path(__file__).parent / "functional" / "utility_acceptance.py"
SPEC = importlib.util.spec_from_file_location("utility_acceptance", MODULE_PATH)
acceptance = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(acceptance)


class Transport:
    def __init__(self, responses):
        self.responses = responses
        self.calls = []

    def dispatch(self, route, payload):
        self.calls.append((route, payload))
        response = self.responses.get(route)
        if isinstance(response, list):
            return response.pop(0)
        if isinstance(response, Exception):
            raise response
        return response


def test_registry_exposes_all_73_families_and_family_contracts():
    assert len(acceptance.FAMILIES) == 73
    assert set(acceptance._MEANINGFUL_STATE) == set(acceptance.FAMILIES)


def test_list_is_offline_and_reports_full_registry(monkeypatch, capsys):
    def forbidden(**kwargs):
        raise AssertionError("--list must not connect")

    monkeypatch.setattr(acceptance, "TcpTransport", forbidden)
    assert acceptance.main(["--list"]) == 0
    assert '"count": 73' in capsys.readouterr().out


def test_probe_checks_identity_before_loaded_chunk_and_block_reads():
    pos = {"x": 4, "y": 70, "z": -2}
    transport = Transport(
        {
            "get_state": {
                "world_identity": {"server_address": "localhost:25580"},
                "dimension": "minecraft:overworld",
            },
            "find_blocks": {"found": [{"block": "minecraft:campfire", **pos}]},
            "get_block": {
                "id": "minecraft:campfire",
                "loaded": True,
                "state": {"lit": "true", "waterlogged": "false"},
                "block_entity": {"cooking": [{"item": "minecraft:beef", "count": 1}] * 4},
            },
        }
    )
    result = acceptance.probe(
        transport,
        expected_server="127.0.0.1:25580",
        family="campfire",
        position=(4, 70, -2),
        expected_id="minecraft:campfire",
        expected_state={"lit": "true"},
    )
    assert [route for route, _ in transport.calls] == [
        "get_state",
        "find_blocks",
        "get_block",
        "get_state",
    ]
    assert result["effect_credit"] is True
    assert result["effect_evidence"]["lit"] == "true"
    assert result["effect_evidence"]["cooking"][0]["count"] == 1
    assert result["automation_claimed"] is False


def test_identity_mismatch_stops_before_target_reads():
    transport = Transport({"get_state": {"world_identity": {"server_address": "localhost:25565"}}})
    with pytest.raises(ValueError, match="identity mismatch"):
        acceptance.probe(
            transport,
            expected_server="localhost:25580",
            family="composter",
            position=(0, 64, 0),
            expected_id="minecraft:composter",
            expected_state={"level": "3"},
        )
    assert [route for route, _ in transport.calls] == ["get_state"]


def test_loaded_chunk_absence_and_error_envelopes_fail_closed():
    identity = {"get_state": {"world_identity": {"server_address": "localhost:25580"}}}
    unloaded = Transport({**identity, "find_blocks": {"found": []}})
    with pytest.raises(ValueError, match="loaded chunks"):
        acceptance.probe(
            unloaded,
            expected_server="localhost:25580",
            family="cauldron",
            position=(0, 64, 0),
            expected_id="minecraft:water_cauldron",
            expected_state={"level": "3"},
        )
    error = Transport({"get_state": {"status": "error", "error": "offline"}})
    with pytest.raises(ValueError, match="identity mismatch"):
        acceptance.probe(
            error,
            expected_server="localhost:25580",
            family="campfire",
            position=(0, 64, 0),
            expected_id="minecraft:campfire",
            expected_state={"lit": "true"},
        )


def test_state_mismatch_fails_and_id_only_blocks_get_no_effect_credit():
    with pytest.raises(ValueError, match="state mismatch"):
        acceptance.assess_observation(
            "respawn_anchor",
            {"id": "minecraft:respawn_anchor", "loaded": True, "state": {"charges": "1"}},
            "minecraft:respawn_anchor",
            {"charges": "2"},
        )
    no_effect = acceptance.assess_observation(
        "crafting_table",
        {"id": "minecraft:crafting_table", "loaded": True, "state": {"facing": "north"}},
        "minecraft:crafting_table",
        {"facing": "north"},
    )
    assert no_effect["effect_credit"] is False


def test_identify_only_supports_stateless_blocks_but_never_grants_effect_credit():
    pos = {"x": 1, "y": 64, "z": 2}
    transport = Transport(
        {
            "get_state": {"world_identity": {"server_address": "localhost:25580"}},
            "find_blocks": {"found": [{"block": "minecraft:crafting_table", **pos}]},
            "get_block": {"id": "minecraft:crafting_table", "loaded": True, "state": {}},
        }
    )
    result = acceptance.probe(
        transport,
        expected_server="localhost:25580",
        family="crafting_table",
        position=(1, 64, 2),
        expected_id="minecraft:crafting_table",
        identify_only=True,
    )
    assert result["observed_state"] == {}
    assert result["effect_credit"] is False
    assert result["effect_evidence"] == {}


def test_requires_get_block_loaded_true_and_rechecks_identity_after_reads():
    pos = {"x": 0, "y": 64, "z": 0}
    base = {
        "find_blocks": {"found": [{"block": "minecraft:conduit", **pos}]},
        "get_block": {"id": "minecraft:conduit", "loaded": False, "state": {}},
    }
    transport = Transport(
        {"get_state": {"world_identity": {"server_address": "localhost:25580"}}, **base}
    )
    with pytest.raises(ValueError, match="loaded"):
        acceptance.probe(
            transport,
            expected_server="localhost:25580",
            family="conduit",
            position=(0, 64, 0),
            expected_id="minecraft:conduit",
            identify_only=True,
        )

    changing = Transport(
        {
            "get_state": [
                {"world_identity": {"server_address": "localhost:25580"}},
                {"world_identity": {"server_address": "localhost:25581"}},
            ],
            "find_blocks": base["find_blocks"],
            "get_block": {
                "id": "minecraft:conduit",
                "loaded": True,
                "state": {},
                "block_entity": {"active": True},
            },
        }
    )
    with pytest.raises(ValueError, match="identity changed"):
        acceptance.probe(
            changing,
            expected_server="localhost:25580",
            family="conduit",
            position=(0, 64, 0),
            expected_id="minecraft:conduit",
            expect_active=True,
        )


def test_explicit_signal_and_active_conduit_evidence_for_stateless_families():
    conduit = acceptance.assess_observation(
        "conduit",
        {"id": "minecraft:conduit", "loaded": True, "state": {}, "block_entity": {"active": True}},
        "minecraft:conduit",
        {},
        expect_active=True,
    )
    assert conduit["effect_credit"] is True and conduit["effect_evidence"]["active"] is True
    source = acceptance.assess_observation(
        "redstone_block",
        {"id": "minecraft:redstone_block", "loaded": True, "state": {}, "redstone_signal": 15},
        "minecraft:redstone_block",
        {},
        expect_signal=15,
    )
    assert source["effect_credit"] is True
