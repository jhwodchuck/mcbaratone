"""Exclude machine outputs from general storage without hiding ownership records."""


def machine_cells(client, state=None):
    """Paused machines still own outputs. Protect both possible halves of a chest."""
    cells = set()
    for context in (state, getattr(client, "_automation_state", None)):
        data = getattr(context, "custom_data", None)
        if not isinstance(data, dict):
            continue
        for key, field, dx, dy, dz in (
            ("cane_machine", "origin", 0, 1, -2),
            ("crafter_machine", "origin", 1, 0, 0),
            ("crafter_machine_runtime", "origin", 1, 0, 0),
            ("iron_farm_work", "approved_output", 0, 0, 0),
            ("iron_farm_work", "last_output", 0, 0, 0),
        ):
            record = data.get(key)
            at = record.get(field) if isinstance(record, dict) else None
            if not isinstance(at, (list, tuple)) or len(at) != 3 or not all(type(n) is int for n in at):
                continue
            x, y, z = at[0] + dx, at[1] + dy, at[2] + dz
            cells.add((x, y, z))
            if not key.startswith("crafter_machine"):  # A barrel cannot join another inventory.
                cells.update(((x - 1, y, z), (x + 1, y, z), (x, y, z - 1), (x, y, z + 1)))
    return cells


def reserved_sites(catalog):
    return {(dimension, pos) for pos in getattr(catalog, "machine_cells", ())
            for dimension in ("overworld", "minecraft:overworld")}


def general_rows(catalog, rows=None):
    """General jobs use this view. Protection checks need the complete catalog."""
    excluded = reserved_sites(catalog)
    for row in catalog.list_containers() if rows is None else rows:
        if not excluded or (row.get("dimension", "minecraft:overworld"), tuple(row.get(k) for k in "xyz")) not in excluded:
            yield row


def reserved_output(client, state, position, snapshot=None):
    if position not in machine_cells(client, state):
        return False
    if snapshot is None:
        snapshot = client.transport.dispatch("get_state", {})
    return not isinstance(snapshot, dict) or snapshot.get("dimension") in (None, "overworld", "minecraft:overworld")
