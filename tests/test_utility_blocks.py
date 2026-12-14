from baritone_client.common.utility_blocks import (
    FAMILIES,
    detect_blocks,
    find_blocks,
    inspect_block,
    resolve_block,
)


class Transport:
    def __init__(self, response=None, error=False):
        self.response = response
        self.error = error
        self.calls = []

    def dispatch(self, route, payload):
        self.calls.append((route, payload))
        if self.error:
            raise RuntimeError("offline")
        return self.response


class Client:
    def __init__(self, transport):
        self.transport = transport


def test_named_families_and_exact_variant_ids_resolve():
    assert len(FAMILIES) == 73
    assert resolve_block("minecraft:orange_bed") is FAMILIES["bed"]
    assert resolve_block("minecraft:damaged_anvil") is FAMILIES["anvil"]
    assert resolve_block("minecraft:birch_wall_hanging_sign") is FAMILIES["hanging_sign"]
    assert (
        resolve_block("minecraft:heavy_weighted_pressure_plate") is FAMILIES["weighted_pressure_plate"]
    )
    assert resolve_block("minecraft:unknown_sign") is None


def test_added_variant_families_are_exact_and_nonoverlapping():
    families = (
        "cauldron",
        "redstone_torch",
        "lightning_rod",
        "weighted_pressure_plate",
    )
    expected = {
        "cauldron": {
            "minecraft:cauldron",
            "minecraft:water_cauldron",
            "minecraft:lava_cauldron",
            "minecraft:powder_snow_cauldron",
        },
        "redstone_torch": {"minecraft:redstone_torch", "minecraft:redstone_wall_torch"},
        "lightning_rod": {
            "minecraft:lightning_rod",
            "minecraft:exposed_lightning_rod",
            "minecraft:weathered_lightning_rod",
            "minecraft:oxidized_lightning_rod",
            "minecraft:waxed_lightning_rod",
            "minecraft:waxed_exposed_lightning_rod",
            "minecraft:waxed_weathered_lightning_rod",
            "minecraft:waxed_oxidized_lightning_rod",
        },
        "weighted_pressure_plate": {
            "minecraft:light_weighted_pressure_plate",
            "minecraft:heavy_weighted_pressure_plate",
        },
    }
    all_ids = [block_id for family in FAMILIES.values() for block_id in family.ids]
    assert len(all_ids) == len(set(all_ids)) == 211
    for name in families:
        assert set(FAMILIES[name].ids) == expected[name]
        assert all(resolve_block(block_id) is FAMILIES[name] for block_id in expected[name])


def test_detect_uses_real_find_blocks_wire_key_and_filters_bad_rows():
    transport = Transport(
        {
            "success": True,
            "data": {
                "found": [
                    {"block": "minecraft:orange_bed", "x": 1, "y": 2, "z": 3},
                    {"block": "minecraft:air", "x": 0, "y": 0, "z": 0},
                    {"block": "minecraft:white_bed", "x": float("nan"), "y": 0, "z": 0},
                    {"block": "minecraft:white_bed", "x": 0, "y": 0},
                ]
            },
        }
    )
    # Bridge transport's normalizer exposes data fields at the top level.
    transport.response = {"success": True, "found": transport.response["data"]["found"]}
    found = detect_blocks(Client(transport), "bed")
    assert len(found) == 1 and found[0]["block"] == "minecraft:orange_bed"
    assert transport.calls[0][0] == "find_blocks"
    assert "minecraft:orange_bed" in transport.calls[0][1]["blocks"]


def test_batch_lookup_is_single_call_and_unknown_family_fails_closed():
    transport = Transport({"found": [{"block": "minecraft:crafting_table", "x": 1, "y": 2, "z": 3}]})
    client = Client(transport)
    assert len(find_blocks(client, ["crafting_table", "bed"])) == 1
    assert len(transport.calls) == 1
    assert find_blocks(client, ["crafting_table", "unknown"]) == ()
    assert len(transport.calls) == 1


def test_errors_and_malformed_get_block_fail_closed():
    transport = Transport({"success": False, "error": "bad request"})
    client = Client(transport)
    assert detect_blocks(client, "bed") == ()
    assert inspect_block(client, 1, 2, 3) is None
    transport.response = {"id": "minecraft:crafting_table", "state": {}}
    assert inspect_block(client, 1, 2, 3)["id"] == "minecraft:crafting_table"


def test_invalid_wrappers_never_override_error_with_successful_data():
    from baritone_client.common.utility_blocks import response_data

    assert response_data({"success": False, "data": {"placed": True}}) is None
    assert response_data({"data": {"error": "stale", "placed": True}}) is None
    assert response_data({"status": "ok", "data": {"id": "minecraft:bell"}}) == {"id": "minecraft:bell"}
