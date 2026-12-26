"""Borrow an offhand for one verified action without changing the selected item."""

from __future__ import annotations

import math
import os
import time
from typing import Callable, Optional

from ..inventory_evidence import observed_free_slots, unwrap_inventory
from ..observability import emit_diagnostic
from .combat_action import exclusive_combat_action
from .tasks import PlayerDeathDetected, SurvivalRecoveryRequired

# Allow a brief holder to finish. Never interrupt combat or loop on the lock.
_PLACEMENT_WAIT_SECONDS = 0.35
_AIR = "minecraft:air"
_SHIELD = "minecraft:shield"
_INTERRUPTS = (PlayerDeathDetected, SurvivalRecoveryRequired)
_PASSIVE = {"minecraft:" + animal for animal in ("cow", "sheep", "chicken", "pig")}


def enabled() -> bool:
    return os.environ.get("MCBARATONE_CONTEXT_OFFHAND") == "1"


def _clear(client):
    frame = client.transport.dispatch("get_combat_snapshot", {"radius": 12})
    entities = frame.get("entities")
    if (frame.get("error") or frame.get("success", True) is not True
            or frame.get("snapshot_valid", True) is not True or frame.get("complete", True) is not True
            or frame.get("status") in ("error", "failed", "failure") or frame.get("skipped_count") != 0
            or frame.get("radius", 0) < 12 or not isinstance(entities, list)
            or frame.get("count") != len(entities) or frame.get("serialization_errors")):
        return False
    for entity in entities:
        if entity.get("type") in {"minecraft:item", "minecraft:experience_orb"}:
            continue
        if entity.get("type") not in _PASSIVE or entity.get("is_aggressive") is not False:
            return False
    player = frame["player"]
    velocity = player["velocity"]
    return (math.hypot(velocity["x"], velocity["z"]) <= 0.05
            and player.get("dimension") == "minecraft:overworld"
            and player.get("is_on_ground") is True and 16 <= player["health"] <= 20
            and 12 <= player["food_level"] <= 20 and player.get("screen") == "none"
            and all(player.get(k) is False for k in (
                "is_dead", "is_using_item", "is_pathing", "path_calculating", "has_gui", "on_fire", "eyes_in_water")))


def _stack(entry):
    return entry["id"], entry["count"], entry.get("component_hash")


def _read(client):
    menu = client.transport.dispatch("get_screen", {})
    if (menu.get("success") is False or menu.get("error") or menu.get("type") != "InventoryMenu"
            or menu.get("cursor_empty") is not True or menu.get("sync_id") != 0):
        raise ValueError("unsafe menu")
    data = unwrap_inventory(client.transport.dispatch("get_inventory", {}))
    if observed_free_slots(data) is None:
        raise ValueError("unverified inventory")
    selected = data["selected_slot"]
    off, = data["offhand"]
    if (type(selected) is not int or not 0 <= selected < 9 or off["slot"] != 40
            or (off["id"] == _AIR) != (off["count"] == 0)):
        raise ValueError("invalid hand")
    return selected, {e["slot"]: e for e in data["inventory"]}, off


def _swap(client, source):
    try:
        client.transport.dispatch("inventory_click", {
            "slot": source + 36 if source < 9 else source,
            "button": 40, "type": "SWAP", "sync_id": 0,
        })
    except _INTERRUPTS:
        raise
    except Exception:
        # An acknowledgement may be lost after execution. Read both slots
        # before deciding anything. Never repeat the click on a timeout.
        pass


def _reconcile(client):
    """One extra observation for a transient read error, never another click."""
    try:
        return _read(client)
    except _INTERRUPTS:
        raise
    except Exception:
        return _read(client)


def _restore(client, selected, main, source, borrowed, previous, *, recovery=False):
    """Return (restored, consumed), without overwriting a third-party change."""
    for _ in range(12):
        try:
            state = client.transport.dispatch("get_state", {})
        except _INTERRUPTS:
            raise
        except Exception:
            time.sleep(0.1)
            continue
        if (state.get("error") or state.get("success") is False or state.get("is_dead") is not False
                or state.get("dimension") != "minecraft:overworld" or state.get("screen") != "none"):
            return False, False
        if state.get("is_using_item") is False:
            break
        time.sleep(0.1)
    else:
        return False, False
    slot, inventory, off = _reconcile(client)
    main_ok = slot == selected and _stack(inventory[selected]) == main
    if not main_ok and (previous[0] != _SHIELD or slot == source):
        return False, False
    original, current = _stack(inventory[source]), _stack(off)
    if original == borrowed and current == previous:
        return True, False  # The first swap did not take effect.
    item, count, fingerprint = borrowed
    depleted = (item, count - 1, fingerprint) if count > 1 else (_AIR, 0, None)
    if original != previous or current not in (borrowed, depleted):
        return False, False
    if previous == current == (_AIR, 0, None):
        return True, True
    if recovery:
        emit_diagnostic("offhand_action", context="recovery", item=item, previous=previous[0],
                        outcome="attempted", reason="return_click")
    client.transport._offhand_pending = None  # retire before sending, even on timeout
    _swap(client, source)
    slot, inventory, off = _reconcile(client)
    restored = _stack(inventory[source]) == current and _stack(off) == previous
    return restored, current == depleted and main_ok and slot == selected and _stack(inventory[selected]) == main


def _startup_item():
    """Only reclaim a routine stack after the preceding controller reported a failed restore."""
    import json
    from ..observability import _event_path

    path = _event_path().with_name("job_history.jsonl")
    if not path.is_file():
        return None
    with path.open("rb") as stream:
        stream.seek(max(0, os.fstat(stream.fileno()).st_size - 262144))
        for line in reversed(stream.readlines()):
            if b'"offhand_action"' not in line:
                continue
            event = json.loads(line)
            if event.get("outcome") in ("skipped", "deferred"):
                continue
            if (event.get("event") == "offhand_action" and event.get("previous") == _SHIELD
                    and event.get("restored") is False and event.get("reason") == "restore_unverified"
                    and event.get("context") in ("food", "torch", "build")
                    and 0 <= time.time() - event["unix_time"] < 7200):
                return event.get("item")
            break
    return None


def _startup_plan(item, inventory, off):
    from .combat_loadout import EXPEDITION_SHIELD_MIN_USES
    from .offhand_place import _BULK, _TORCH
    from ..automator.end_readiness import CARROT, PREPARED_FOOD_ITEMS

    if (item == "minecraft:golden_apple" or item != off["id"] or off.get("plain_for_crafting") is not True
            or type(off.get("component_hash")) is not int
            or (item not in _BULK and item not in (_TORCH, CARROT) and item not in PREPARED_FOOD_ITEMS)):
        return None
    shields = []
    for i, stack in inventory.items():
        maximum, damage = stack.get("max_damage"), stack.get("damage")
        if (stack["id"] == _SHIELD and stack["count"] == 1 and type(stack.get("component_hash")) is int
                and type(maximum) is int and type(damage) is int and 0 <= damage < maximum
                and maximum - damage >= EXPEDITION_SHIELD_MIN_USES):
            shields.append(i)
    if len(shields) != 1:
        return None
    source = shields[0]
    return source, _stack(off), _stack(inventory[source])


def recover_shield(client, state):
    """Finish a deferred swap on an idle safety tick. Never repeat a sent return click."""
    if not enabled():
        return
    owner = client.transport
    with exclusive_combat_action(client, blocking=False) as acquired:
        if not acquired:
            return
        try:
            pending = getattr(owner, "_offhand_pending", None)
            if pending is None and getattr(owner, "_offhand_started", False):
                return
            if (state.get("screen") != "none" or state.get("is_using_item") is not False
                    or state.get("is_pathing") is not False or state.get("is_dead") is not False
                    or state.get("dimension") != "minecraft:overworld"):
                return
            if pending is None:
                item = _startup_item()
                if not item or item != state.get("off_hand"):
                    owner._offhand_started = True
                    return
            selected, inventory, off = _read(client)
            if pending is None:
                pending = _startup_plan(item, inventory, off)
                owner._offhand_started = True
                owner._offhand_pending = pending
                if not pending:
                    return
            source, borrowed, previous = pending
            item, count, fingerprint = borrowed
            depleted = (item, count - 1, fingerprint) if count > 1 else (_AIR, 0, None)
            if _stack(inventory[source]) != previous or _stack(off) not in (borrowed, depleted):
                owner._offhand_pending = None
                emit_diagnostic("offhand_action", context="recovery", item=item, previous=previous[0],
                                outcome="skipped_changed", reason="state_changed")
                return
            if source == selected:
                return
            live = client.transport.dispatch("get_state", {})
            if (live.get("has_gui") is not False or live.get("is_pathing") is not False or live.get("path_calculating") is not False
                    or live.get("screen") != "none" or live.get("is_dead") is not False
                    or live.get("is_using_item") is not False or live.get("dimension") != "minecraft:overworld"):
                return
            restored, _ = _restore(client, selected, _stack(inventory[selected]), source, borrowed, previous,
                                   recovery=True)
            if not restored and owner._offhand_pending is not None:
                return
            owner._offhand_pending = None
            emit_diagnostic("offhand_action", context="recovery", item=borrowed[0], previous=previous[0],
                            restored=restored, outcome="verified" if restored else "failed",
                            reason="shield_returned" if restored else "state_changed")
        except _INTERRUPTS:
            raise
        except Exception:
            return


def try_offhand(client, item: str, context: str, use: Callable[[], bool]) -> Optional[bool]:
    """Run one explicitly offhand action. Only None permits main-hand fallback.

    The callback must verify its own world effect and wait through any
    asynchronous key release. Both hands are guarded until restoration.
    """
    previous = None
    placement = context in ("torch", "build")

    def report(result, reason, restored=None, *, deferred=False):
        outcome = {None: "skipped", True: "verified", False: "failed"}[result]
        if deferred:
            outcome = "deferred"
        emit_diagnostic("offhand_action", context=context, item=item, previous=previous,
                        outcome=outcome, restored=restored, reason=reason)
        return result

    if not enabled():
        return report(None, "disabled")
    attempted = restored = False

    def unsafe(reason):
        # A skipped placement permits the caller to select a main-hand item.
        # During combat, menu transitions or incomplete reads, defer both hands.
        return report(False if placement else None, reason, deferred=placement)

    wait = _PLACEMENT_WAIT_SECONDS if placement else 0.0
    try:
        # try_place already routes non-Overworld and unsupported sites to
        # conventional placement. A dimension change here invalidates that
        # earlier target, just as a new threat invalidates the safe stop.
        with exclusive_combat_action(client, blocking=False, wait_seconds=wait) as acquired:
            if not acquired:
                return report(False, "controls_busy", deferred=True)
            if getattr(client.transport, "_offhand_pending", None) is not None:
                return unsafe("awaiting_restore")
            if context not in {"torch", "food", "build"} or not _clear(client):
                return unsafe("unsafe_or_unobserved")
            selected, inventory, off = _read(client)
            previous = off["id"]
            if previous != _AIR and not (
                previous == _SHIELD and off["count"] == 1 and type(off.get("component_hash")) is int
            ):
                return report(None, "occupied_offhand")
            source = next((i for i, e in inventory.items()
                           if i != selected and e["id"] == item and e["count"] > 0
                           and e.get("plain_for_crafting") is True and type(e.get("component_hash")) is int), None)
            if source is None:
                return report(None, "no_plain_spare")
            main, borrowed, prior = _stack(inventory[selected]), _stack(inventory[source]), _stack(off)
            verified = False
            reason = "swap_unverified"
            client.transport._offhand_started = True
            if previous == _SHIELD:
                client.transport._offhand_pending = source, borrowed, prior
            attempted = True
            try:
                _swap(client, source)
                slot, current, held = _read(client)
                if (slot == selected and _stack(current[selected]) == main
                        and _stack(current[source]) == prior and _stack(held) == borrowed):
                    reason = "safety_changed"
                    if _clear(client):
                        reason = "use_unverified"
                        verified = use() is True
            finally:
                try:
                    restored, consumed = _restore(client, selected, main, source, borrowed, prior)
                    if restored:
                        client.transport._offhand_pending = None
                except _INTERRUPTS:
                    raise
                except Exception:
                    restored = consumed = False
            if not restored:
                return report(False, "restore_unverified" if client.transport._offhand_pending
                              else "return_click_unverified", False)
            if not verified or not consumed:
                return report(False, reason if not verified else "consumption_unverified", True)
            return report(True, "verified", True)
    except _INTERRUPTS:
        report(False, "interrupted", restored if attempted else None)
        raise
    except Exception as exc:
        if not attempted:
            return unsafe(type(exc).__name__)
        return report(False, type(exc).__name__, restored)
