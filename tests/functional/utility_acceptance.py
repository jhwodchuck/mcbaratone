"""Read-only, identity-gated observation of one utility block.

`--list` is offline. A probe connects only after all target expectations are
provided and verifies the bridge's server identity before reading the target.
It never interacts with blocks or claims processing that was not observed.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any, Mapping

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT), str(ROOT / "src"), str(ROOT / "tests" / "functional")]

from baritone_client.common.utility_blocks import FAMILIES, response_data  # noqa: E402
from baritone_client import TcpTransport  # noqa: E402
from world_safety import normalize_server_address  # noqa: E402

_MEANINGFUL_STATE = {
    "activator_rail": {"powered", "shape"},
    "anvil": set(),
    "barrel": {"open"},
    "beacon": set(),
    "bed": {"part", "occupied"},
    "bell": {"powered", "attachment"},
    "blast_furnace": {"lit"},
    "bookshelf": set(),
    "brewing_stand": {"has_bottle_0", "has_bottle_1", "has_bottle_2"},
    "button": {"powered", "face"},
    "calibrated_sculk_sensor": {"sculk_sensor_phase"},
    "campfire": {"lit", "signal_fire", "waterlogged"},
    "cartography_table": set(),
    "cauldron": {"level"},
    "chest": {"open"},
    "chiseled_bookshelf": {
        "slot_0_occupied",
        "slot_1_occupied",
        "slot_2_occupied",
        "slot_3_occupied",
        "slot_4_occupied",
        "slot_5_occupied",
    },
    "comparator": {"powered", "mode"},
    "composter": {"level"},
    "conduit": set(),
    "copper_bulb": {"lit", "powered"},
    "copper_chest": {"open"},
    "copper_golem_statue": {"copper_golem_pose"},
    "crafter": {"crafting", "triggered"},
    "crafting_table": set(),
    "daylight_detector": {"inverted"},
    "decorated_pot": {"facing", "waterlogged"},
    "detector_rail": {"powered", "shape"},
    "dispenser": {"triggered", "facing"},
    "dried_ghast": {"hydration", "waterlogged"},
    "dropper": {"triggered", "facing"},
    "enchanting_table": set(),
    "end_portal_frame": {"eye"},
    "ender_chest": {"open"},
    "fletching_table": set(),
    "furnace": {"lit"},
    "grindstone": {"face", "orientation"},
    "hanging_sign": {"rotation", "attached"},
    "honey_block": set(),
    "hopper": {"enabled"},
    "jukebox": {"has_record"},
    "ladder": {"facing", "waterlogged"},
    "lectern": {"has_book", "powered"},
    "lever": {"powered", "face"},
    "lightning_rod": {"powered", "facing"},
    "lodestone": set(),
    "loom": set(),
    "note_block": {"instrument", "note"},
    "observer": {"powered", "facing"},
    "piston": {"extended", "facing"},
    "powered_rail": {"powered", "shape"},
    "pressure_plate": {"powered"},
    "rail": {"shape"},
    "redstone_block": set(),
    "redstone_lamp": {"lit"},
    "redstone_torch": {"lit"},
    "repeater": {"delay", "powered", "locked"},
    "respawn_anchor": {"charges"},
    "scaffolding": {"distance", "bottom"},
    "sculk_sensor": {"sculk_sensor_phase", "power"},
    "shulker_box": {"facing"},
    "sign": {"rotation", "waterlogged"},
    "slime_block": set(),
    "smithing_table": set(),
    "smoker": {"lit"},
    "soul_campfire": {"lit", "signal_fire", "waterlogged"},
    "sponge": set(),
    "sticky_piston": {"extended", "facing"},
    "stonecutter": set(),
    "target": {"power"},
    "tnt": {"unstable"},
    "trapped_chest": {"open"},
    "tripwire_hook": {"powered", "attached"},
    "weighted_pressure_plate": {"powered"},
}


def parse_expected_state(values: list[str]) -> dict[str, str]:
    result: dict[str, str] = {}
    for raw in values:
        key, separator, value = raw.partition("=")
        if not separator or not key or key in result:
            raise ValueError("expected state must use unique key=value entries")
        result[key] = value
    if not result:
        raise ValueError("at least one expected state property is required")
    return result


def assess_observation(
    family: str,
    block: Mapping[str, Any],
    expected_id: str,
    expected_state: Mapping[str, str],
    *,
    identify_only: bool = False,
    expect_signal: int | None = None,
    expect_active: bool = False,
) -> dict[str, Any]:
    """Compare observed state exactly; award effect credit only for a family property."""
    state = block.get("state")
    if block.get("loaded") is not True:
        raise ValueError("get_block did not confirm the target chunk is loaded")
    if not isinstance(state, Mapping):
        raise ValueError("block state evidence is unavailable")
    if block.get("id") != expected_id:
        raise ValueError("observed block ID did not match the requested ID")
    mismatches = {
        key: {"expected": value, "observed": state.get(key)}
        for key, value in expected_state.items()
        if state.get(key) != value
    }
    if mismatches:
        raise ValueError(f"requested block state mismatch: {mismatches}")
    if expect_signal is not None and block.get("redstone_signal") != expect_signal:
        raise ValueError("observed redstone signal did not match --expect-signal")
    if expect_active and not (
        family == "conduit"
        and isinstance(block.get("block_entity"), Mapping)
        and block["block_entity"].get("active") is True
    ):
        raise ValueError("active conduit evidence was not observed")
    effect_keys = _MEANINGFUL_STATE.get(family, set())
    evidenced = (
        {}
        if identify_only
        else {key: state[key] for key in expected_state if key in effect_keys and key in state}
    )
    signal = block.get("redstone_signal_by_face")
    if isinstance(signal, Mapping) and any(
        type(value) is int and value > 0 for value in signal.values()
    ):
        evidenced["redstone_signal_by_face"] = dict(signal)
    if expect_signal is not None:
        evidenced["redstone_signal"] = block["redstone_signal"]
    entity = block.get("block_entity")
    if isinstance(entity, Mapping):
        if expect_active:
            evidenced["active"] = entity["active"]
        if family in {"campfire", "soul_campfire"} and isinstance(entity.get("cooking"), list):
            rows = entity["cooking"]
            if len(rows) == 4 and any(
                isinstance(row, Mapping) and type(row.get("count")) is int and row["count"] > 0
                for row in rows
            ):
                evidenced["cooking"] = rows
        elif family == "sign" and isinstance(entity.get("front_text"), list):
            if any(isinstance(line, str) and line for line in entity["front_text"]):
                evidenced["front_text"] = entity["front_text"]
        elif family == "hanging_sign" and isinstance(entity.get("front_text"), list):
            if any(isinstance(line, str) and line for line in entity["front_text"]):
                evidenced["front_text"] = entity["front_text"]
    if identify_only:
        evidenced = {}
    return {
        "observed_id": expected_id,
        "observed_state": dict(state),
        "effect_credit": bool(evidenced),
        "effect_evidence": evidenced,
        "verification_contract": FAMILIES[family].verification,
    }


def probe(
    transport: Any,
    *,
    expected_server: str,
    family: str,
    position: tuple[int, int, int],
    expected_id: str,
    expected_state: Mapping[str, str] | None = None,
    identify_only: bool = False,
    expect_signal: int | None = None,
    expect_active: bool = False,
) -> dict[str, Any]:
    if family not in FAMILIES:
        raise ValueError("unknown utility family")
    if expected_id not in FAMILIES[family].ids:
        raise ValueError("expected ID is not a member of the selected family")
    if (
        not isinstance(position, (tuple, list))
        or len(position) != 3
        or any(type(v) is not int for v in position)
    ):
        raise ValueError("position must contain three integer coordinates")
    expected_state = expected_state or {}
    if type(identify_only) is not bool or type(expect_active) is not bool:
        raise ValueError("identify/evidence flags must be booleans")
    if expect_signal is not None and (
        type(expect_signal) is not int or expect_signal < 0 or expect_signal > 15
    ):
        raise ValueError("expected redstone signal must be an integer from 0 to 15")
    if identify_only and (expected_state or expect_signal is not None or expect_active):
        raise ValueError("identify-only cannot be combined with effect expectations")
    if not identify_only and not expected_state and expect_signal is None and not expect_active:
        raise ValueError("provide expected state/effect evidence or identify_only=True")
    if expect_active and family != "conduit":
        raise ValueError("--expect-active is only supported for conduits")
    state = response_data(transport.dispatch("get_state", {}))
    identity = (state or {}).get("world_identity")
    actual_server = normalize_server_address(
        identity.get("server_address") if isinstance(identity, Mapping) else ""
    )
    expected = normalize_server_address(expected_server)
    if not expected or actual_server != expected:
        raise ValueError(f"server identity mismatch: observed {actual_server or 'unknown'}")
    position_obj = dict(zip(("x", "y", "z"), position))
    scan = response_data(
        transport.dispatch(
            "find_blocks",
            {
                "blocks": [expected_id],
                "radius": 0,
                "limit": 1,
                "center": position_obj,
            },
        )
    )
    found = scan.get("found") if isinstance(scan, Mapping) else None
    if not isinstance(found, list) or not any(
        isinstance(row, Mapping)
        and row.get("block") == expected_id
        and all(row.get(axis) == position_obj[axis] for axis in position_obj)
        for row in found
    ):
        raise ValueError("target was not observed in loaded chunks")
    block = response_data(transport.dispatch("get_block", position_obj))
    if not isinstance(block, Mapping):
        raise ValueError("get_block observation unavailable")
    if block.get("loaded") is not True:
        raise ValueError("get_block did not confirm the target chunk is loaded")
    assessment = assess_observation(
        family,
        block,
        expected_id,
        expected_state,
        identify_only=identify_only,
        expect_signal=expect_signal,
        expect_active=expect_active,
    )
    final_state = response_data(transport.dispatch("get_state", {}))
    final_identity = (final_state or {}).get("world_identity")
    final_server = normalize_server_address(
        final_identity.get("server_address") if isinstance(final_identity, Mapping) else ""
    )
    if final_server != actual_server:
        raise ValueError("server identity changed during the read-only probe")
    return {
        "server": actual_server,
        "dimension": (state or {}).get("dimension"),
        "position": position_obj,
        "family": family,
        **assessment,
        "read_only": True,
        "automation_claimed": False,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--list", action="store_true", help="List all registered utility families offline"
    )
    parser.add_argument("--host", default="localhost")
    parser.add_argument("--port", type=int, default=5555)
    parser.add_argument("--expect-server")
    parser.add_argument("--family", choices=sorted(FAMILIES))
    parser.add_argument("--position", nargs=3, type=int)
    parser.add_argument("--expected-id")
    parser.add_argument("--expected-state", action="append", default=[], metavar="KEY=VALUE")
    parser.add_argument(
        "--identify-only", action="store_true", help="Identify a stateless block without effect credit"
    )
    parser.add_argument("--expect-signal", type=int, help="Require observed redstone signal 0..15")
    parser.add_argument(
        "--expect-active", action="store_true", help="Require client-observed active conduit"
    )
    args = parser.parse_args(argv)
    if args.list:
        print(
            json.dumps(
                {
                    "families": [
                        {"name": name, "verification": FAMILIES[name].verification}
                        for name in sorted(FAMILIES)
                    ],
                    "count": len(FAMILIES),
                },
                indent=2,
            )
        )
        return 0
    if not all((args.expect_server, args.family, args.position, args.expected_id)):
        parser.error("probe requires --expect-server, --family, --position, and --expected-id")
    try:
        expected_state = parse_expected_state(args.expected_state) if args.expected_state else {}
        if not expected_state and not (
            args.identify_only or args.expect_signal is not None or args.expect_active
        ):
            parser.error(
                "provide --expected-state, --expect-signal, --expect-active, or --identify-only"
            )
        transport = TcpTransport(host=args.host, port=args.port, timeout=8.0)
        try:
            result = probe(
                transport,
                expected_server=args.expect_server,
                family=args.family,
                position=tuple(args.position),
                expected_id=args.expected_id,
                expected_state=expected_state,
                identify_only=args.identify_only,
                expect_signal=args.expect_signal,
                expect_active=args.expect_active,
            )
        finally:
            transport.shutdown()
    except Exception as exc:
        print(json.dumps({"ok": False, "error": str(exc)}))
        return 1
    print(json.dumps({"ok": True, **result}, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
