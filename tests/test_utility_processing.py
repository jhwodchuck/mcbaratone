from baritone_client.common.utility_processing import (
    add_campfire_item,
    charge_respawn_anchor,
    compost_item,
    empty_cauldron,
    extract_compost,
    poll_campfire_completion,
    use_cauldron_bucket,
    use_respawn_anchor,
)


class Client:
    def __init__(self, blocks=(), dimension="minecraft:the_nether", capable=True, accepted=True):
        self.blocks = list(blocks)
        self.dimension = dimension
        self.capable = capable
        self.accepted = accepted
        self.calls = []

        def dispatch(route, payload):
            self.calls.append((route, payload))
            if route == "get_version":
                return {"capabilities": {"utility_blocks_v1": self.capable}}
            if route == "get_dimension":
                return {"dimension": self.dimension}
            if route == "get_block":
                return (
                    self.blocks.pop(0)
                    if len(self.blocks) > 1
                    else (self.blocks[0] if self.blocks else None)
                )
            if route == "interact_block":
                return {"accepted": self.accepted}
            raise AssertionError(route)

        self.transport = type("Transport", (), {"dispatch": staticmethod(dispatch)})()


def block(block_id, **state):
    return {"id": block_id, "state": state}


def cooking_block(item_counts=(0, 0, 0, 0), *, lit="true", block_id="minecraft:campfire"):
    items = ["minecraft:beef" if count else "minecraft:air" for count in item_counts]
    return {
        "id": block_id,
        "state": {"lit": lit},
        "block_entity": {
            "cooking": [{"item": item, "count": count} for item, count in zip(items, item_counts)]
        },
    }


def test_campfire_requires_lit_state_and_exact_guarded_item_then_reports_cooking():
    client = Client([cooking_block((1, 1, 0, 0)), cooking_block((1, 1, 1, 0))])
    result = add_campfire_item(client, (1, 2, 3), "minecraft:beef")
    assert result == {"ok": True, "status": "cooking", "placed": True, "output_collected": False}
    interaction = next(payload for route, payload in client.calls if route == "interact_block")
    assert interaction["expected_item"] == "minecraft:beef"
    assert interaction["expected_state"] == {"lit": "true"}
    assert interaction["expected_block"] == "minecraft:campfire"


def test_capability_and_lit_guards_fail_closed_without_mutation():
    old = Client([block("minecraft:campfire", lit="true")], capable=False)
    assert add_campfire_item(old, (0, 0, 0), "minecraft:beef")["status"] == "unsupported_capability"
    assert all(route != "interact_block" for route, _ in old.calls)
    unlit = Client([cooking_block(lit="false", block_id="minecraft:soul_campfire")])
    assert add_campfire_item(unlit, (0, 0, 0), "minecraft:beef")["status"] == "campfire_unlit"


def test_campfire_requires_complete_slots_and_reports_replacement_or_extinguish():
    malformed = Client(
        [
            {
                "id": "minecraft:campfire",
                "state": {"lit": "true"},
                "block_entity": {"cooking": [{"item": "minecraft:air", "count": 0}]},
            }
        ]
    )
    assert (
        add_campfire_item(malformed, (0, 0, 0), "minecraft:beef")["status"]
        == "cooking_slots_unavailable"
    )
    replaced = Client(
        [cooking_block((0, 0, 0, 0)), cooking_block(lit="false", block_id="minecraft:soul_campfire")]
    )
    assert (
        add_campfire_item(replaced, (0, 0, 0), "minecraft:beef")["status"]
        == "campfire_changed_or_unavailable"
    )


def test_campfire_completion_is_separate_and_never_claims_pickup():
    client = Client([cooking_block((1, 0, 0, 0)), cooking_block((0, 0, 0, 0))])
    result = poll_campfire_completion(client, (0, 0, 0), "minecraft:beef", timeout=0)
    assert result["cooking_complete"] is True
    assert result["output_collected"] is False
    bad = Client([cooking_block((1, 0, 0, 0)), cooking_block((0, 0, 0, 0), lit="false")])
    assert (
        poll_campfire_completion(bad, (0, 0, 0), "minecraft:beef", timeout=0)["status"]
        == "campfire_changed_or_unavailable"
    )


def test_composter_reports_level_change_and_ready_extraction_separately():
    compost = Client([block("minecraft:composter", level="2"), block("minecraft:composter", level="3")])
    result = compost_item(compost, (0, 0, 0), "minecraft:wheat_seeds")
    assert result["compost_success"] is True and result["level"] == 3
    payload = next(p for r, p in compost.calls if r == "interact_block")
    assert payload["expected_state"] == {"level": "2"}
    assert (
        compost_item(
            Client([block("minecraft:composter", level="7")]), (0, 0, 0), "minecraft:wheat_seeds"
        )["status"]
        == "needs_maturation"
    )
    assert (
        compost_item(Client([block("minecraft:composter")]), (0, 0, 0), "minecraft:wheat_seeds")[
            "status"
        ]
        == "level_unavailable"
    )

    extract = Client([block("minecraft:composter", level="8"), block("minecraft:composter", level="0")])
    result = extract_compost(extract, (0, 0, 0))
    assert result["extraction_attempted"] is True and result["output_observed"] is False
    payload = next(p for r, p in extract.calls if r == "interact_block")
    assert payload["expected_item"] == "minecraft:air"


def test_cauldron_fill_and_empty_use_guarded_bucket_and_verify_block_state():
    fill = Client([block("minecraft:cauldron"), block("minecraft:lava_cauldron")])
    assert use_cauldron_bucket(fill, (1, 2, 3), "minecraft:lava_bucket")["cauldron_state_changed"]
    payload = next(p for r, p in fill.calls if r == "interact_block")
    assert payload["expected_item"] == "minecraft:lava_bucket"
    assert payload["expected_block"] == "minecraft:cauldron"

    empty = Client([block("minecraft:water_cauldron", level="3"), block("minecraft:cauldron")])
    result = empty_cauldron(empty, (1, 2, 3), "water")
    assert result["cauldron_emptied"] and result["bucket_result_observed"] is False
    payload = next(p for r, p in empty.calls if r == "interact_block")
    assert payload["expected_item"] == "minecraft:bucket"
    assert payload["expected_state"] == {"level": "3"}
    not_full = Client([block("minecraft:water_cauldron", level="2")])
    assert empty_cauldron(not_full, (1, 2, 3), "water")["status"] == "cauldron_not_full"


def test_anchor_requires_dimension_and_distinguishes_charge_from_spawn_proof():
    wrong = Client([block("minecraft:respawn_anchor", charges="0")], dimension="minecraft:overworld")
    assert charge_respawn_anchor(wrong, (0, 0, 0))["status"] == "not_in_nether"
    assert all(route != "interact_block" for route, _ in wrong.calls)

    charge = Client(
        [block("minecraft:respawn_anchor", charges="2"), block("minecraft:respawn_anchor", charges="3")]
    )
    result = charge_respawn_anchor(charge, (4, 5, 6))
    assert result["status"] == "charged" and result["spawn_established"] is False
    payload = next(p for r, p in charge.calls if r == "interact_block")
    assert payload["expected_dimension"] == "minecraft:the_nether"
    assert payload["expected_item"] == "minecraft:glowstone"
    assert payload["expected_state"] == {"charges": "2"}

    use = Client([block("minecraft:respawn_anchor", charges="1")])
    result = use_respawn_anchor(use, (4, 5, 6))
    assert result["status"] == "use_accepted" and result["spawn_established"] is False
    payload = next(p for r, p in use.calls if r == "interact_block")
    assert payload["expected_item"] == "minecraft:air"


def test_malformed_error_envelopes_and_noninteger_positions_fail_before_mutation():
    error = Client([block("minecraft:composter", level="0")])
    original = error.transport.dispatch
    error.transport.dispatch = lambda route, payload: (
        {"status": "error", "data": {}} if route == "get_version" else original(route, payload)
    )
    assert compost_item(error, (0, 0, 0), "minecraft:wheat_seeds")["ok"] is False
    invalid = Client([block("minecraft:campfire", lit="true")])
    assert add_campfire_item(invalid, (1, True, 3), "minecraft:beef")["status"] == "invalid_input"
    assert not invalid.calls
