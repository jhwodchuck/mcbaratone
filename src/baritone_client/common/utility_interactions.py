"""Targeted world operations. No action is repeated on lost confirmation."""

import time

from .utility_blocks import resolve_block, response_data

_AIR = "minecraft:air"


def _pos(position):
    if len(position) != 3 or any(type(v) is not int for v in position):
        raise ValueError("Expected three integer block coordinates")
    return dict(zip(("x", "y", "z"), position))


def _call(client, command, **params):
    data = response_data(client.transport.dispatch(command, params))
    if data is None or (command == "get_block" and data.get("loaded") is False):
        raise ValueError(f"Missing or invalid {command} evidence")
    return data


def _require(client, capability="utility_blocks_v1"):
    if _call(client, "get_version").get("capabilities", {}).get(capability) is not True:
        raise RuntimeError("Missing " + capability)


def _use(client, pos, block, item, **target):
    if not isinstance(block.get("state"), dict):
        raise ValueError("Missing block state")
    reply = _call(
        client,
        "interact_block",
        **pos,
        expected_block=block["id"],
        expected_state=block["state"],
        expected_item=item,
        **target,
    )
    if reply.get("accepted") is not True:
        raise RuntimeError("Interaction unconfirmed")
    return reply


def wait_for_block(client, position, block_id, *, state=None, polls=25):
    """Observe an exact ID and optional properties, including orientation or rail shape."""
    if type(polls) is not int or not 1 <= polls <= 1200 or not block_id.startswith("minecraft:"):
        raise ValueError("Invalid block or polling bound")
    pos = _pos(position)
    for _ in range(polls):
        row = _call(client, "get_block", **pos)
        if (
            row.get("loaded") is True
            and row.get("id") == block_id
            and all(row.get("state", {}).get(k) == v for k, v in (state or {}).items())
        ):
            return row
        time.sleep(0.08)
    raise TimeoutError("Requested block state not observed")


def place_on_face(client, position, item, support_face, *, expected_state=None, expect_wet=False):
    """Use a visible support face and verify the held block and optional final properties."""
    _require(client)
    family = resolve_block(item)
    if (
        not family
        or item not in family.ids
        or family.name == "end_portal_frame"
        or support_face not in {"up", "down", "north", "east", "south", "west"}
    ):
        raise ValueError("Expected a placeable utility block and a support face")
    if type(expect_wet) is not bool or (expect_wet and family.name != "sponge"):
        raise ValueError("Wet placement requires a sponge")
    if "_wall_" in item or (family.name == "cauldron" and item != "minecraft:cauldron"):
        raise ValueError("Pass the held item ID, not a block-only variant")
    expected = "minecraft:wet_sponge" if expect_wet else item
    if support_face in {"north", "east", "south", "west"}:
        if family.name in {"sign", "hanging_sign"}:
            expected = item.removesuffix(family.name) + "wall_" + family.name
        elif family.name == "redstone_torch":
            expected = "minecraft:redstone_wall_torch"
    pos = _pos(position)
    reply = _call(
        client,
        "place_block",
        **pos,
        block=item,
        expected_item=item,
        support_face=support_face,
        expected_placed_block=expected,
    )
    if reply.get("placed") is not True or reply.get("postcondition_verified") is not True:
        raise RuntimeError("Placement not verified")
    return wait_for_block(client, position, expected, state=expected_state)


def edit_sign(client, position, *, front, expected_lines, lines):
    """Submit only the specified side of a matching open sign or hanging-sign editor."""
    _require(client, "sign_editor_v1")
    if type(front) is not bool or any(
        not isinstance(value, (tuple, list))
        or len(value) != 4
        or any(not isinstance(line, str) for line in value)
        for value in (lines, expected_lines)
    ):
        raise ValueError("Expected a sign side and two sets of four lines")
    pos = _pos(position)
    draft = _call(client, "get_screen").get("sign_editor")
    if draft != dict(**pos, front=front, lines=list(expected_lines)):
        raise ValueError("Sign editor changed or wrong side")
    receipt = _call(
        client, "edit_sign", **pos, front=front, expected_lines=list(expected_lines), lines=list(lines)
    )
    if receipt.get("edited") is not True or receipt.get("postcondition_verified") is not True:
        raise RuntimeError("Sign update unconfirmed")
    return receipt


def use_bookshelf_slot(client, position, slot, *, book=None):
    """Insert a held book, or use an empty hand to remove one. Slot 0 is top left."""
    if (
        type(slot) is not int
        or not 0 <= slot < 6
        or book
        not in (
            None,
            "minecraft:book",
            "minecraft:enchanted_book",
            "minecraft:written_book",
            "minecraft:writable_book",
            "minecraft:knowledge_book",
        )
    ):
        raise ValueError("Expected a bookshelf slot and a valid book")
    _require(client)
    pos = _pos(position)
    block = _call(client, "get_block", **pos)
    state = block.get("state", {})
    key = f"slot_{slot}_occupied"
    face = state.get("facing")
    if (
        block.get("id") != "minecraft:chiseled_bookshelf"
        or face not in {"north", "south", "west", "east"}
        or state.get(key) != ("true" if book is None else "false")
    ):
        raise ValueError("Shelf face or slot occupancy does not match")
    u = (slot % 3 + 0.5) / 3
    x, z = {"north": (1 - u, 0), "south": (u, 1), "west": (0, u), "east": (1, 1 - u)}[face]
    _use(
        client, pos, block, book or _AIR, face=face, hit_x=x, hit_y=0.75 if slot < 3 else 0.25, hit_z=z
    )
    return wait_for_block(
        client, position, block["id"], state={"facing": face, key: "false" if book is None else "true"}
    )


def use_jukebox(client, position, *, disc=None):
    """Observe insertion or ejection. Ejection does not establish pickup."""
    if disc is not None and not disc.startswith("minecraft:music_disc_"):
        raise ValueError("Expected a music disc")
    _require(client)
    pos = _pos(position)
    block = _call(client, "get_block", **pos)
    if block.get("id") != "minecraft:jukebox" or block.get("state", {}).get("has_record") != (
        "true" if disc is None else "false"
    ):
        raise ValueError("Jukebox occupancy changed")
    _use(client, pos, block, disc or _AIR)
    return wait_for_block(
        client, position, block["id"], state={"has_record": "false" if disc is None else "true"}
    )


def _inventory(client):
    data = _call(client, "get_inventory")
    slots = data.get("inventory")
    if (
        data.get("snapshot_valid") is not True
        or not isinstance(slots, list)
        or len(slots) != 36
        or any(
            s.get("slot") != i
            or type(s.get("count")) is not int
            or s["count"] < 0
            or not isinstance(s.get("id"), str)
            for i, s in enumerate(slots)
        )
    ):
        raise ValueError("Missing inventory evidence")
    return slots


def deposit_in_pot(client, position, item):
    """Observe one item leaving inventory. Pot contents are server-side."""
    _require(client)
    pos = _pos(position)
    block = _call(client, "get_block", **pos)
    if (
        block.get("id") != "minecraft:decorated_pot"
        or not item.startswith("minecraft:")
        or item == _AIR
    ):
        raise ValueError("Expected a decorated pot and held item")

    def total():
        return sum(s["count"] for s in _inventory(client) if s["id"] == item)

    before = total()
    if not before:
        raise ValueError("Missing item")
    _use(client, pos, block, item)
    for _ in range(25):
        if total() == before - 1 and _call(client, "get_block", **pos).get("id") == block["id"]:
            return {"inventory_decrease": 1, "contents_verified": False}
        time.sleep(0.08)
    raise TimeoutError("Pot deposit unconfirmed")


def bind_compass(client, position):
    """Confirm that one additional compass points at this lodestone in this dimension."""
    _require(client)
    pos = _pos(position)
    block = _call(client, "get_block", **pos)
    if block.get("id") != "minecraft:lodestone":
        raise ValueError("Expected a lodestone")
    dimension = _call(client, "get_dimension")["dimension"]
    target = {**pos, "dimension": dimension}

    def bound():
        return sum(
            s["count"]
            for s in _inventory(client)
            if s["id"] == "minecraft:compass"
            and s.get("components", {}).get("minecraft:lodestone_tracker") == target
        )

    before = bound()
    _use(client, pos, block, "minecraft:compass", expected_dimension=dimension)
    for _ in range(25):
        if bound() > before:
            return target
        time.sleep(0.08)
    raise TimeoutError("Compass binding unconfirmed")


def ring_bell(client, position):
    """Confirm a new client animation, without assuming nearby villagers responded."""
    _require(client)
    pos = _pos(position)
    block = _call(client, "get_block", **pos)
    if block.get("id") != "minecraft:bell" or block.get("block_entity", {}).get("shaking") is not False:
        raise ValueError("Expected an idle bell")
    _use(client, pos, block, _AIR)
    for _ in range(20):
        after = _call(client, "get_block", **pos)
        if after.get("id") == block["id"] and after.get("block_entity", {}).get("shaking") is True:
            return after
        time.sleep(0.08)
    raise TimeoutError("No bell animation observed")


def cycle_statue_pose(client, position):
    """Advance one pose and confirm it on the same statue type."""
    _require(client)
    pos = _pos(position)
    block = _call(client, "get_block", **pos)
    family = resolve_block(block.get("id"))
    pose = block.get("state", {}).get("copper_golem_pose")
    if not family or family.name != "copper_golem_statue" or not pose:
        raise ValueError("Expected a copper golem statue with a pose")
    _use(client, pos, block, _AIR)
    for _ in range(20):
        after = _call(client, "get_block", **pos)
        changed = after.get("state", {}).get("copper_golem_pose")
        if after.get("id") == block["id"] and changed and changed != pose:
            return after
        time.sleep(0.08)
    raise TimeoutError("Statue pose unchanged")
