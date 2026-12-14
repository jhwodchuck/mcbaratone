"""Guarded operations for signs, bookshelves, pots and small displays."""

from __future__ import annotations

import time
from typing import Any

from .utility_blocks import resolve_block
from .utility_interactions import (
    _call,
    bind_compass,
    cycle_statue_pose,
    deposit_in_pot,
    edit_sign,
    ring_bell,
    use_bookshelf_slot,
    use_jukebox,
)
from .utility_menus import get_screen, workstation_action
from .utility_redstone import step_note_pitch


def _held(client, item):
    """Select and verify the requested hand item or an empty hotbar slot."""
    if item:
        from .inventory import select_item

        if not select_item(client, item, allow_swap=False):
            raise ValueError("Requested item is not in a hotbar slot")
    else:
        raw = _call(client, "get_inventory")
        inventory = raw.get("inventory", [])
        empty = next(
            (
                s["slot"]
                for s in inventory[:9]
                if s.get("id") == "minecraft:air" and s.get("count") == 0
            ),
            None,
        )
        if empty is None:
            raise ValueError("No empty hotbar slot for empty-hand use")
        client.transport.dispatch("select_slot", {"slot": empty})
    raw = _call(client, "get_inventory")
    entries = raw.get("inventory", [])
    selected = raw.get("selected_slot")
    entry = next((s for s in entries if s.get("slot") == selected), None)
    if type(selected) is not int or not 0 <= selected <= 8 or not entry:
        raise ValueError("Selected hand is not verifiable")
    if item:
        if entry.get("id") != item or entry.get("count", 0) <= 0:
            raise ValueError("Requested item selection did not verify")
    elif entry.get("id") != "minecraft:air" or entry.get("count") != 0:
        raise ValueError("Empty hand selection did not verify")


def _block(client, job, accepted):
    family = job.get("family")
    resolved = resolve_block(family) if isinstance(family, str) else None
    if not resolved or not (set(resolved.ids) & accepted):
        raise ValueError("Family is not supported for this display operation")
    pos = job.get("position")
    if (
        not isinstance(pos, (list, tuple))
        or len(pos) != 3
        or any(type(axis) is not int for axis in pos)
    ):
        raise ValueError("Expected exact integer block coordinates")
    row = _call(client, "get_block", **dict(zip(("x", "y", "z"), pos)))
    if (
        row.get("loaded") is not True
        or row.get("id") not in resolved.ids
        or row.get("id") not in accepted
    ):
        raise ValueError("Selected loaded block does not match the requested family")
    return tuple(pos), row


def _open_menu(client, pos, block, *, sign_front=None):
    before = _call(client, "get_screen")
    if (
        before.get("sync_id") != 0
        or before.get("type") != "InventoryMenu"
        or before.get("cursor_empty") is not True
        or before.get("sign_editor")
    ):
        raise ValueError("Close other screens and empty the cursor before opening this display")
    p = dict(zip(("x", "y", "z"), pos))
    interaction = _call(
        client,
        "interact_block",
        **p,
        expected_block=block["id"],
        expected_state=block.get("state", {}),
        expected_item="minecraft:air",
    )
    if interaction.get("accepted") is not True:
        raise RuntimeError("Display interaction was not accepted")
    for _ in range(25):
        screen = _call(client, "get_screen")
        if sign_front is not None:
            draft = screen.get("sign_editor")
            if (
                isinstance(draft, dict)
                and draft.get("x") == pos[0]
                and draft.get("y") == pos[1]
                and draft.get("z") == pos[2]
                and draft.get("front") is sign_front
            ):
                return draft
        elif screen.get("type") == "LecternMenu" and screen.get("sync_id", 0) > 0:
            return get_screen(client)
        time.sleep(0.08)
    raise TimeoutError("Requested display editor/menu did not open")


def _close_display_menu(client):
    client.transport.dispatch("close_screen", {})
    screen = _call(client, "get_screen")
    if screen.get("sync_id") != 0 or screen.get("cursor_empty") is not True:
        raise RuntimeError("Display menu did not close with an empty cursor")


def run_display(client: Any, job: dict, *, guard) -> dict:
    """Perform one explicit `use` or sign `edit` operation.

    The job selects a registered ``family``, exact ``position``, an ``action``
    and an operation ``kind``. Items are selected and verified before interaction.
    """
    if not isinstance(job, dict):
        raise ValueError("Job must be an object")
    action, kind = job.get("action"), job.get("kind")
    position = job.get("position")
    if action not in ("use", "edit"):
        raise ValueError("Action must be use or edit")
    operations = {
        "bookshelf": ({"minecraft:chiseled_bookshelf"}, None),
        "pot": ({"minecraft:decorated_pot"}, None),
        "compass": ({"minecraft:lodestone"}, "minecraft:compass"),
        "jukebox": ({"minecraft:jukebox"}, None),
        "bell": ({"minecraft:bell"}, None),
        "lectern": ({"minecraft:lectern"}, None),
        "statue": ({i for i in resolve_block("copper_golem_statue").ids}, None),
        "note_pitch": ({"minecraft:note_block"}, None),
        "sign": ({i for i in resolve_block("oak_sign").ids}, None),
        "hanging_sign": ({i for i in resolve_block("oak_hanging_sign").ids}, None),
    }
    if kind not in operations:
        raise ValueError("Unsupported display operation")
    accepted, required_item = operations[kind]
    if action == "edit" and kind not in {"sign", "hanging_sign"}:
        raise ValueError("Only signs can be edited")
    if kind in {"sign", "hanging_sign", "lectern"} and job.get("item") is not None:
        raise ValueError("This screen operation requires an empty hand")
    item = job.get("item")
    if required_item and item != required_item:
        raise ValueError("Operation requires its exact held item")
    if kind == "compass" and item != "minecraft:compass":
        raise ValueError("Binding requires a compass")
    if kind == "jukebox" and job.get("disc") is not None and item != job.get("disc"):
        raise ValueError("Selected disc must match the requested record")
    if kind == "bookshelf" and job.get("book") is not None and item != job.get("book"):
        raise ValueError("Selected book must match the requested book")
    pos, block = _block(client, job, accepted)
    # Select only after the requested kind, family, coordinate and item contract pass.
    guard()
    _held(client, item)
    if action == "edit":
        front = job.get("front")
        if type(front) is not bool:
            raise ValueError("Sign edit requires front boolean")
        guard()
        _open_menu(client, pos, block, sign_front=front)
        receipt = edit_sign(
            client, pos, front=front, expected_lines=job["expected_lines"], lines=job["lines"]
        )
        closed = _call(client, "get_screen")
        if (
            closed.get("sync_id") != 0
            or "sign_editor" in closed
            or closed.get("cursor_empty") is not True
        ):
            raise RuntimeError("Sign editor closure unconfirmed")
        return {
            "verified": True,
            "kind": kind,
            "action": action,
            "position": list(pos),
            "evidence": receipt,
        }
    guard()
    if kind == "bookshelf":
        result = use_bookshelf_slot(client, pos, job.get("slot"), book=job.get("book"))
        return {
            "verified": True,
            "kind": kind,
            "action": action,
            "position": list(pos),
            "evidence": result,
        }
    if kind == "pot":
        result = deposit_in_pot(client, pos, item)
        return {
            "verified": True,
            "kind": kind,
            "action": action,
            "position": list(pos),
            "contents_verified": False,
            "evidence": result,
        }
    if kind == "compass":
        result = bind_compass(client, pos)
    elif kind == "jukebox":
        result = use_jukebox(client, pos, disc=job.get("disc"))
    elif kind == "bell":
        result = ring_bell(client, pos)
    elif kind == "statue":
        result = cycle_statue_pose(client, pos)
    elif kind == "note_pitch":
        result = step_note_pitch(client, *pos, job.get("semitones", 1))
        if not result or result.get("verified") is not True:
            raise RuntimeError("Note change unverified")
    elif kind == "lectern":
        guard()
        screen = _open_menu(client, pos, block)
        try:
            if (
                screen.get("book_present") is not True
                or type(screen.get("page_count")) is not int
                or screen["page_count"] <= 0
            ):
                raise ValueError("Lectern has no readable book or page count")
            page = job.get("page")
            if type(page) is not int or not 0 <= page < screen["page_count"]:
                raise ValueError("Requested page is outside the observed book")
            result = workstation_action(
                client,
                "lectern_set_page",
                sync_id=screen["sync_id"],
                workstation_token=screen["workstation_token"],
                page=page,
            )
            if result.get("page") != page:
                raise RuntimeError("Lectern page change did not verify")
        finally:
            _close_display_menu(client)
        return {
            "verified": True,
            "kind": kind,
            "action": action,
            "position": list(pos),
            "evidence": result,
            "page_change_verified": True,
        }
    else:
        raise ValueError("Unsupported display kind")
    return {"verified": True, "kind": kind, "action": action, "position": list(pos), "evidence": result}
