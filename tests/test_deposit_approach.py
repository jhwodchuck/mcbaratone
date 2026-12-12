"""Deposits must honor the storage travel decision before any interaction."""

from types import SimpleNamespace

from baritone_client.common import container_reads, harness_ops, inventory


def test_failed_approach_never_opens_or_clicks(monkeypatch):
    target = (3, 64, 0)
    approached = []
    routes = []

    def dispatch(route, payload):
        routes.append(route)
        if route == "get_state":
            return {"block_position": {"x": 0, "y": 64, "z": 0}, "health": 20, "food": 20}
        if route == "get_block":
            return {"id": "minecraft:chest"}
        assert route == "close_screen"
        return {}

    def refuse(_client, position, *, allow_recovery_access):
        assert not allow_recovery_access
        approached.append(position)
        return False

    monkeypatch.setattr(container_reads, "approach_container", refuse)
    monkeypatch.setattr(harness_ops, "open_container", lambda *_a, **_kw: routes.append("open"))
    client = SimpleNamespace(transport=SimpleNamespace(dispatch=dispatch))
    assert inventory.deposit_excess_to_chest(client, target) == -1
    assert approached == [target]
    assert set(routes) <= {"get_state", "get_block", "close_screen"}
