from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from baritone_client.common import utility_interactions as ui

CAPS = {"capabilities": {"utility_blocks_v1": True, "sign_editor_v1": True}}
POS = (3, 65, -2)
POINT = dict(zip("xyz", POS))
ACCEPT = {"accepted": True, "postcondition_verified": False}


def client(*responses):
    return SimpleNamespace(transport=SimpleNamespace(dispatch=Mock(side_effect=[CAPS, *responses])))


@pytest.mark.parametrize("face", ["east", "west", "north", "south"])
@pytest.mark.parametrize("index", range(6))
def test_target_each_bookshelf_slot_on_every_face(face, index):
    key = f"slot_{index}_occupied"
    before = {
        "id": "minecraft:chiseled_bookshelf",
        "loaded": True,
        "state": {"facing": face, key: "false"},
    }
    c = client(before, ACCEPT, {**before, "state": {"facing": face, key: "true"}})
    assert ui.use_bookshelf_slot(c, POS, index, book="minecraft:book")["state"][key] == "true"
    p = c.transport.dispatch.call_args_list[2].args[1]
    u = {"north": 1 - p["hit_x"], "south": p["hit_x"], "west": p["hit_z"], "east": 1 - p["hit_z"]}[face]
    assert int(3 * u) + (0 if p["hit_y"] > 0.5 else 3) == index
    assert p["expected_state"] == before["state"] and p["face"] == face


def test_wrong_slot_and_unavailable_guard_never_send():
    c = client(
        {"id": "minecraft:chiseled_bookshelf", "state": {"facing": "north", "slot_3_occupied": "true"}}
    )
    with pytest.raises(ValueError):
        ui.use_bookshelf_slot(c, POS, 3, book="minecraft:book")
    assert c.transport.dispatch.call_count == 2
    c.transport.dispatch.side_effect = [{"capabilities": {}}]
    with pytest.raises(RuntimeError):
        ui.use_jukebox(c, POS)


@pytest.mark.parametrize("front", [True, False])
def test_sign_requires_same_editor_position_side_and_draft(front):
    draft = {**POINT, "front": front, "lines": ["old", "", "", ""]}
    args = {"front": front, "lines": ["new", "", "", ""], "expected_lines": draft["lines"]}
    c = client({"sign_editor": draft}, {"edited": True, "postcondition_verified": True})
    assert ui.edit_sign(c, POS, **args)["edited"]
    assert c.transport.dispatch.call_args.args == ("edit_sign", {**POINT, **args})
    c = client({"sign_editor": {**draft, "front": not front}})
    with pytest.raises(ValueError):
        ui.edit_sign(c, POS, **args)
    assert c.transport.dispatch.call_count == 2


@pytest.mark.parametrize(
    "kind,initial,final,action",
    [
        (
            "bell",
            {"block_entity": {"shaking": False}},
            {"block_entity": {"shaking": True}},
            ui.ring_bell,
        ),
        (
            "jukebox",
            {"state": {"has_record": "true"}},
            {"state": {"has_record": "false"}},
            ui.use_jukebox,
        ),
        (
            "waxed_copper_golem_statue",
            {"state": {"copper_golem_pose": "standing"}},
            {"state": {"copper_golem_pose": "sitting"}},
            ui.cycle_statue_pose,
        ),
    ],
)
def test_use_waits_for_observation(monkeypatch, kind, initial, final, action):
    monkeypatch.setattr(ui.time, "sleep", lambda _: None)
    base = {"id": "minecraft:" + kind, "loaded": True, "state": {}}
    c = client({**base, **initial}, ACCEPT, {**base, **initial}, {**base, **final})
    assert action(c, POS) == {**base, **final}
    assert [a.args[0] for a in c.transport.dispatch.call_args_list].count("interact_block") == 1


def inventory(item, count, components):
    slots = [{"id": "minecraft:air", "count": 0, "slot": i} for i in range(36)]
    slots[0].update(id=item, count=count, components=components)
    return {"snapshot_valid": True, "inventory": slots}


def test_lodestone_requires_new_matching_dimension_and_target():
    target = {**POINT, "dimension": "minecraft:overworld"}
    c = client(
        {"id": "minecraft:lodestone", "state": {}},
        {"dimension": target["dimension"]},
        inventory("minecraft:compass", 1, {}),
        ACCEPT,
        inventory("minecraft:compass", 1, {"minecraft:lodestone_tracker": target}),
    )
    assert ui.bind_compass(c, POS) == target


def test_pot_deposit_reports_only_inventory_delta():
    block = {"id": "minecraft:decorated_pot", "state": {}}
    c = client(
        block, inventory("minecraft:carrot", 3, {}), ACCEPT, inventory("minecraft:carrot", 2, {}), block
    )
    assert ui.deposit_in_pot(c, POS, "minecraft:carrot") == {
        "inventory_decrease": 1,
        "contents_verified": False,
    }


def test_rail_placement_requires_shape_readback():
    rail = {"id": "minecraft:rail", "loaded": True, "state": {"shape": "east_west"}}
    c = client({"status": "Success", "placed": True, "postcondition_verified": True}, rail)
    assert ui.place_on_face(c, POS, rail["id"], "up", expected_state=rail["state"]) == rail
    assert c.transport.dispatch.call_args_list[1].args[1]["support_face"] == "up"


def test_unloaded_air_cannot_prove_clearance():
    c = SimpleNamespace(
        transport=SimpleNamespace(dispatch=Mock(return_value={"id": "minecraft:air", "loaded": False}))
    )
    with pytest.raises(ValueError, match="invalid get_block"):
        ui.wait_for_block(c, POS, "minecraft:air", polls=1)


@pytest.mark.parametrize(
    "item,face,wet,result",
    [
        ("oak_sign", "east", False, "oak_wall_sign"),
        ("spruce_hanging_sign", "west", False, "spruce_wall_hanging_sign"),
        ("spruce_hanging_sign", "down", False, "spruce_hanging_sign"),
        ("redstone_torch", "south", False, "redstone_wall_torch"),
        ("sponge", "up", True, "wet_sponge"),
    ],
)
def test_variant_placement(item, face, wet, result):
    result = "minecraft:" + result
    c = client({"placed": True, "postcondition_verified": True}, {"loaded": True, "id": result})
    assert ui.place_on_face(c, POS, "minecraft:" + item, face, expect_wet=wet)["id"] == result
    payload = c.transport.dispatch.call_args_list[1].args[1]
    assert payload["expected_placed_block"] == result
    assert payload["expected_item"] == "minecraft:" + item
