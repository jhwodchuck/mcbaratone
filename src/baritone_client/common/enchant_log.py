"""Say what enchanted items a scanned container holds, once per item.

The storage catalog keeps item ids and counts only. Live A1 on 2026-12-13 had
four enchanted books in its home chests and nothing anywhere recorded which
enchantments they carried, so whether an anvil was worth building could not
be judged without opening the chests by hand. The bridge already sends each
slot's ``enchantments`` and ``stored_enchantments`` on every container scan;
this prints them the first time each one is seen.
"""

from __future__ import annotations

from typing import Any, Iterable, List, Mapping, Sequence, Tuple

_SEEN_ATTR = "_enchant_log_seen"


def describe(item: Mapping[str, Any]) -> str:
    """'sharpness 3, unbreaking 2' for a slot record, or '' when unenchanted."""
    parts: List[str] = []
    for field in ("stored_enchantments", "enchantments"):
        entries = item.get(field)
        if not isinstance(entries, list):
            continue
        for entry in entries:
            if not isinstance(entry, Mapping) or not entry.get("id"):
                continue
            name = str(entry["id"]).split(":")[-1]
            try:
                level = int(entry.get("level") or 0)
            except (TypeError, ValueError):
                level = 0
            parts.append(f"{name} {level}" if level else name)
    return ", ".join(sorted(parts))


def report_enchanted(client: Any, position: Sequence[int], slots: Iterable[Mapping[str, Any]]) -> int:
    """Print each enchanted slot of one container not reported before.

    Returns how many lines were printed. Never raises: this is a report.
    """
    try:
        seen = getattr(client, _SEEN_ATTR, None)
        if not isinstance(seen, set):
            seen = set()
            setattr(client, _SEEN_ATTR, seen)
        where = tuple(int(value) for value in position)
        printed = 0
        for item in slots:
            text = describe(item)
            if not text:
                continue
            key: Tuple[Any, ...] = (where, item.get("slot"), item.get("id"), text)
            if key in seen:
                continue
            seen.add(key)
            item_id = str(item.get("id") or "item").split(":")[-1]
            print(f"STORAGE: {item_id} at {where} slot {item.get('slot')}: {text}")
            printed += 1
        return printed
    except Exception:
        return 0


__all__ = ["describe", "report_enchanted"]
