from types import SimpleNamespace
import pytest
from baritone_client.common import utility_displays as displays


def test_held_item_requires_verified_hotbar_selection(monkeypatch):
    from baritone_client.common import inventory

    calls = []
    monkeypatch.setattr(
        inventory,
        "select_item",
        lambda c, item, allow_swap=False: calls.append((item, allow_swap)) or True,
    )
    c = SimpleNamespace(
        transport=SimpleNamespace(
            dispatch=lambda route, payload: {
                "inventory": [{"slot": 2, "id": "minecraft:bell", "count": 1}],
                "selected_slot": 2,
            }
        )
    )
    displays._held(c, "minecraft:bell")
    assert calls == [("minecraft:bell", False)]


def test_empty_hand_requires_an_empty_selected_hotbar_slot():
    inventory = [{"slot": i, "id": "minecraft:air", "count": 0} for i in range(9)]
    selected = []

    def dispatch(route, payload):
        if route == "get_inventory":
            return {"inventory": inventory, "selected_slot": selected[-1] if selected else 0}
        if route == "select_slot":
            selected.append(payload["slot"])
            return {"success": True}

    displays._held(SimpleNamespace(transport=SimpleNamespace(dispatch=dispatch)), None)
    assert selected == [0]


def test_use_checks_guard_and_does_not_overclaim_pot_contents(monkeypatch):
    monkeypatch.setattr(displays, "_held", lambda *_: None)
    monkeypatch.setattr(
        displays, "_block", lambda *_: ((1, 2, 3), {"id": "minecraft:decorated_pot", "state": {}})
    )
    seen = []
    monkeypatch.setattr(
        displays, "deposit_in_pot", lambda *_: {"inventory_decrease": 1, "contents_verified": False}
    )
    result = displays.run_display(
        SimpleNamespace(),
        {
            "action": "use",
            "kind": "pot",
            "family": "decorated_pot",
            "position": [1, 2, 3],
            "item": "minecraft:brick",
        },
        guard=lambda: seen.append(True),
    )
    assert result["verified"] and result["contents_verified"] is False and seen == [True, True]


def test_sign_edit_uses_expected_draft_and_returns_verified_receipt(monkeypatch):
    monkeypatch.setattr(displays, "_held", lambda *_: None)
    monkeypatch.setattr(
        displays, "_block", lambda *_: ((3, 4, 5), {"id": "minecraft:oak_sign", "state": {}})
    )
    reads = iter(
        [
            {"sync_id": 0, "type": "InventoryMenu", "cursor_empty": True},
            {"sign_editor": {"x": 3, "y": 4, "z": 5, "front": True}},
            {"sync_id": 0, "type": "InventoryMenu", "cursor_empty": True},
        ]
    )

    def read(_client, command, **_params):
        return {"accepted": True} if command == "interact_block" else next(reads)

    monkeypatch.setattr(displays, "_call", read)
    monkeypatch.setattr(
        displays, "edit_sign", lambda *_a, **_k: {"edited": True, "postcondition_verified": True}
    )
    client = SimpleNamespace(transport=SimpleNamespace(dispatch=lambda *_: None))
    result = displays.run_display(
        client,
        {
            "action": "edit",
            "kind": "sign",
            "family": "oak_sign",
            "position": [3, 4, 5],
            "front": True,
            "expected_lines": ["", "", "", ""],
            "lines": ["Hi", "", "", ""],
        },
        guard=lambda: None,
    )
    assert result["verified"] and result["evidence"]["edited"]


def test_lectern_opens_from_inventory_verifies_page_and_closes(monkeypatch):
    monkeypatch.setattr(displays, "_held", lambda *_: None)
    monkeypatch.setattr(
        displays, "_block", lambda *_: ((1, 2, 3), {"id": "minecraft:lectern", "state": {}})
    )
    reads = iter(
        [
            {"sync_id": 0, "type": "InventoryMenu", "cursor_empty": True},
            {"sync_id": 7, "type": "LecternMenu"},
            {"sync_id": 0, "type": "InventoryMenu", "cursor_empty": True},
        ]
    )

    def read(_client, command, **_params):
        return {"accepted": True} if command == "interact_block" else next(reads)

    monkeypatch.setattr(displays, "_call", read)
    monkeypatch.setattr(
        displays,
        "get_screen",
        lambda _c: {
            "type": "LecternMenu",
            "sync_id": 7,
            "workstation_token": "lectern-token",
            "book_present": True,
            "page_count": 8,
            "page": 2,
        },
    )
    monkeypatch.setattr(displays, "workstation_action", lambda *_a, **kw: {"page": kw["page"]})
    closed = []
    client = SimpleNamespace(transport=SimpleNamespace(dispatch=lambda r, p: closed.append(r)))
    result = displays.run_display(
        client,
        {"action": "use", "kind": "lectern", "family": "lectern", "position": [1, 2, 3], "page": 3},
        guard=lambda: None,
    )
    assert result["verified"] and result["page_change_verified"] and result["evidence"]["page"] == 3
    assert "close_screen" in closed


def test_lectern_rejects_page_outside_live_book_before_action(monkeypatch):
    monkeypatch.setattr(displays, "_held", lambda *_: None)
    monkeypatch.setattr(
        displays, "_block", lambda *_: ((1, 2, 3), {"id": "minecraft:lectern", "state": {}})
    )
    reads = iter(
        [
            {"sync_id": 0, "type": "InventoryMenu", "cursor_empty": True},
            {"sync_id": 7, "type": "LecternMenu"},
            {"sync_id": 0, "type": "InventoryMenu", "cursor_empty": True},
        ]
    )

    def read(_client, command, **_params):
        return {"accepted": True} if command == "interact_block" else next(reads)

    monkeypatch.setattr(displays, "_call", read)
    monkeypatch.setattr(
        displays,
        "get_screen",
        lambda _c: {
            "type": "LecternMenu",
            "sync_id": 7,
            "workstation_token": "t",
            "book_present": True,
            "page_count": 2,
            "page": 0,
        },
    )
    monkeypatch.setattr(
        displays, "workstation_action", lambda *_a, **_k: pytest.fail("invalid page dispatched")
    )
    client = SimpleNamespace(transport=SimpleNamespace(dispatch=lambda *_: None))
    with pytest.raises(ValueError, match="outside"):
        displays.run_display(
            client,
            {"action": "use", "kind": "lectern", "family": "lectern", "position": [1, 2, 3], "page": 5},
            guard=lambda: None,
        )


def test_rejects_family_mismatch_and_unknown_operation(monkeypatch):
    monkeypatch.setattr(displays, "_held", lambda *_: None)
    with pytest.raises(ValueError):
        displays.run_display(
            SimpleNamespace(),
            {"action": "use", "kind": "bell", "family": "oak_sign", "position": [0, 0, 0]},
            guard=lambda: None,
        )
    with pytest.raises(ValueError):
        displays.run_display(
            SimpleNamespace(),
            {"action": "wrong", "kind": "bell", "family": "bell", "position": [0, 0, 0]},
            guard=lambda: None,
        )


def test_unobserved_pitch_is_not_a_success(monkeypatch):
    monkeypatch.setattr(displays, "_held", lambda *_: None)
    monkeypatch.setattr(displays, "_block", lambda *_: ((1, 2, 3), {"id": "minecraft:note_block"}))
    monkeypatch.setattr(displays, "step_note_pitch", lambda *_: None)
    with pytest.raises(RuntimeError, match="Note change"):
        displays.run_display(
            SimpleNamespace(),
            {"family": "note_block", "action": "use", "kind": "note_pitch", "position": [1, 2, 3]},
            guard=lambda: None,
        )
