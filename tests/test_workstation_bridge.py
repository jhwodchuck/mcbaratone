"""Offline contracts for the Fabric workstation and schematic routes."""

import base64
import hashlib
import re
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from baritone_client.common import workstations as ws
from baritone_client.core.exceptions import TransportError
from baritone_client.core.facades.schematics import SchematicManager
from baritone_client.transport.tcp_protocol import READ_ONLY_ROUTES, is_traced_command, translate_route


def menu(kind):
    n = 41 if kind == "brewing" else 38
    return {"sync_id": 5, "workstation_token": "token", "total_slots": n, "cursor_empty": True,
            "slots": [dict(slot=i, id="minecraft:air", count=0) for i in range(n)], kind: {}}


def client(*responses):
    return SimpleNamespace(transport=SimpleNamespace(dispatch=Mock(side_effect=responses)))


def potion(slot, name):
    return dict(slot=slot, id="minecraft:potion", count=1,
                components={"minecraft:potion_contents": {"id": "minecraft:" + name, "effects": []}})


def stand():
    before = menu("brewing")
    before["slots"][0] = potion(0, "water")
    before["slots"][5].update(id="minecraft:nether_wart", count=1)
    before["brewing"].update(fuel=8, ticks_remaining=0, ingredient_candidates=[5])
    running = deepcopy(before)
    running["slots"][5].update(id="minecraft:air", count=0)
    running["slots"][3].update(id="minecraft:nether_wart", count=1)
    running["brewing"].update(ticks_remaining=399, bottles=[
        dict(slot=0, can_mix=True, preview=potion(-1, "awkward")),
        dict(slot=1, can_mix=False), dict(slot=2, can_mix=False)])
    done = deepcopy(running)
    done["slots"][0] = potion(0, "awkward")
    done["slots"][3].update(id="minecraft:air", count=0)
    done["brewing"]["ticks_remaining"] = 0
    return before, running, done


def test_brew_dispatches_once_then_observes_output(monkeypatch):
    before, running, done = stand()
    c = client({"clicked": True, "postcondition_verified": True}, running, running, done)
    monkeypatch.setattr(ws.time, "sleep", lambda _: None)
    assert ws.brew_once(c, before, 5) == [potion(0, "awkward")]
    assert c.transport.dispatch.call_args_list[0].args == ("inventory_click", {
        "workstation_token": "token", "sync_id": 5, "slot": 5, "type": "QUICK_MOVE", "button": 0})
    assert all(call.args[0] == "get_screen" for call in c.transport.dispatch.call_args_list[1:])


@pytest.mark.parametrize("problem", ["cursor", "fuel", "multiple", "incompatible", "powder"])
def test_no_unintended_brew(problem):
    before, _, _ = stand()
    if problem == "cursor":
        before["cursor_empty"] = False
    if problem == "fuel":
        before["brewing"]["fuel"] = 0
    if problem == "multiple":
        before["slots"][5]["count"] = 2
    if problem == "incompatible":
        before["brewing"]["ingredient_candidates"] = []
    if problem == "powder":
        before["slots"][5]["id"] = "minecraft:blaze_powder"
    c = client()
    with pytest.raises(ValueError):
        ws.brew_once(c, before, 5)
    c.transport.dispatch.assert_not_called()


def test_brew_rejects_stale_screen_missing_slots_and_unchanged_bottle(monkeypatch):
    _, running, done = stand()
    with pytest.raises(RuntimeError):
        ws.wait_for_brew(client(dict(done, sync_id=6)), running)
    with pytest.raises(ValueError):
        ws.inspect(client(dict(done, slots=[])), "brewing")
    done["slots"][0] = potion(0, "water")
    monkeypatch.setattr(ws.time, "monotonic", Mock(side_effect=[0, 0, 2]))
    monkeypatch.setattr(ws.time, "sleep", lambda _: None)
    with pytest.raises(TimeoutError):
        ws.wait_for_brew(client(done), running, timeout=1)


@pytest.mark.parametrize("book", [True, False])
def test_select_requires_verified_real_enchantment_and_never_replays(book):
    before = menu("enchanting")
    before["slots"][0].update(id="minecraft:book" if book else "minecraft:diamond_pickaxe", count=1)
    offer = dict(index=0, available=True, clue="minecraft:efficiency", clue_level=1)
    before["enchanting"]["offers"] = [offer]
    result = dict(sync_id=5, offer=offer, enchanted=True, postcondition_verified=True)
    after = deepcopy(before)
    if book:
        after["slots"][0]["id"] = "minecraft:enchanted_book"
    after["slots"][0]["stored_enchantments" if book else "enchantments"] = [
        dict(id=offer["clue"], level=1)]
    c = client(result, after)
    assert ws.select_enchantment(c, before, 0) == after["slots"][0]
    assert c.transport.dispatch.call_args_list[0].args == ("select_enchantment", {
        "index": 0, "sync_id": 5, "workstation_token": "token"})
    assert "select_enchantment" not in READ_ONLY_ROUTES and is_traced_command("select_enchantment")
    with pytest.raises(RuntimeError):
        ws.select_enchantment(client(result, before), before, 0)
    uncertain = client(dict(result, postcondition_verified=False))
    with pytest.raises(RuntimeError):
        ws.select_enchantment(uncertain, before, 0)
    assert uncertain.transport.dispatch.call_count == 1


def test_schematic_manager_uses_named_chunks_and_verified_commit(tmp_path):
    file = tmp_path / "test.schem"
    file.write_bytes(b"abc")
    transport = Mock()
    transport.dispatch.side_effect = [{"ready": True}, {"received": 3}, {"saved": True}]
    assert SchematicManager(transport).upload(str(file)) == file.name
    assert [call.args for call in transport.dispatch.call_args_list] == [
        ("schematic_init", {"name": file.name, "size": 3, "priority": "normal"}),
        ("schematic_chunk", {"name": file.name, "data": base64.b64encode(b"abc").decode()}),
        ("schematic_commit", {"name": file.name, "sha256": hashlib.sha256(b"abc").hexdigest()})]
    transport.dispatch.reset_mock()
    transport.dispatch.side_effect = [{"ready": True}, TransportError("lost receipt")]
    with pytest.raises(TransportError):
        SchematicManager(transport).upload(str(file))
    assert transport.dispatch.call_count == 2
    assert translate_route("schematics.upload.typo", {})["command"] != "schematic_init"


def test_documented_wire_routes_match_registrations():
    root = Path(__file__).resolve().parents[1] / "bridge"
    java = root / "src/main/java/com/minecraftbot/baritone"
    sources = " ".join((java / name).read_text(encoding="utf-8") for name in (
        "CommandHandlerFactory.java", "BaritoneAPIBridge.java", "MissionController.java"))
    routes = set(re.findall(r'(?:registerHandler(?:Instance)?|handlers[.]put)[(]\s*"([a-z_]+)"', sources))
    routes.add("debug_reset_circuit")
    docs = (root / "COMMANDS.md").read_text(encoding="utf-8")
    assert routes == set(re.findall(r"^[|] `([a-z_]+)` [|]", docs, re.MULTILINE))


def test_live_recipe_yield_and_unwrapped_tcp_payload():
    from baritone_client.common.inventory import get_recipes_for
    from baritone_client.automator.resource_manager import ResourceManager

    row = {"id": "example:planks", "type": "minecraft:crafting_shapeless",
           "ingredients": [["example:log"]], "yield": 4}
    c = client({"recipes": [row]}, {"recipes": [row]})
    assert get_recipes_for(c, row["id"]) == [row]
    manager = ResourceManager(c)
    manager.initialize_recipes()
    assert manager.recipes[row["id"]]["yield"] == 4
