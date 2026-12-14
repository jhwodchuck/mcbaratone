# Utility blocks in Minecraft 26.2

Bridge 1.0.44 adds targeted block interactions and guarded menu controls.
Check `get_version.capabilities` on the connected client for
`utility_blocks_v1`, `workstation_actions_v1` and `sign_editor_v1` before
using the corresponding features. A build on disk cannot establish which
features a running game has loaded.

## Find and inspect

The Python [catalog](../src/baritone_client/common/utility_blocks.py) lists
73 families with 211 vanilla block IDs. Each family describes the operation
available and the evidence a controller can check. Some families share a
general placement or observation helper. For example, the catalog can find a
detector rail and sample its signal. The [scheduled jobs](UTILITY_JOBS.md)
also check complete tracks and follow a named cart from boarding to arrival.
Rails supply the motion. Check `minecart_rider_v1` for cart control and
`guarded_trade_v1` for purchases against a specific merchant offer.

```python
from baritone_client.common.utility_blocks import FAMILIES, find_blocks, inspect_block

for row in find_blocks(client, ["copper_chest", "blast_furnace"], radius=16):
    block = inspect_block(client, row["x"], row["y"], row["z"])
    if block is not None:
        print(block["id"], block.get("state"), block.get("observed_tick"))

print(FAMILIES["crafter"].operation)
```

Scans cover loaded chunks and may be truncated. An empty result cannot
establish absence. Use the raw `find_blocks` response for scan metadata.
Recheck the exact position before acting. Treat `loaded: false` as unknown.

| Read | Client evidence |
| --- | --- |
| `get_block` | ID, string-valued state, loaded flag, observation tick and neighbor signal. Signal sources also expose `redstone_signal` and `redstone_signal_by_face` using Minecraft's query directions. |
| `get_block.block_entity` | Type and applicable fields for sign text and wax, campfire items, bell animation and active conduits. |
| `get_screen` | Menu type, sync ID, indexed slots, carried stack and a token for supported menus. An open sign editor has its own position, side and draft. |
| Item stacks | Maximum count, damage, enchantments and selected components including trim, banner patterns, map ID, map processing and lodestone target. The component hash is a local comparison aid. |

## Operate an open menu

Use one authorized driver. Select the intended station, confirm its menu
and inspect the cursor before spending items or levels. Use menu indices
from the current snapshot. Re-read after every action. Treat any timeout,
closed menu, changed token or unexpected result as a reason to stop and
inspect the cursor, inputs, result and inventory before doing anything else.

[utility_menus.py](../src/baritone_client/common/utility_menus.py) provides
`get_screen`, `place_known_input`, `workstation_action` and
`collect_expected_output`. Inputs come from a specific player slot.
Collection checks a single preview, takes it, verifies consumption and
places it in an empty inventory slot. Supply expected components for
identity-sensitive results and an explicit `max_levels` for anvils.

The `workstation_action` route requires `action`, `sync_id` and the current
`workstation_token`. Its response confirms dispatch only. The Python helper
polls the same menu for the requested change.

| Action | Additional arguments | Inspect |
| --- | --- | --- |
| `stonecutter_select` | Zero-based `index` | `visible_recipes`, `selected_recipe_index` and result slot 1 |
| `loom_select` | Zero-based `index` | `selectable_patterns`, `selected_pattern_index` and banner layers in slot 3 |
| `anvil_rename` | Plain `name` | Name, damage, enchantments, level cost and result slot 2 |
| `crafter_set_slot` | Empty `slot` from 0 to 8 and boolean `disabled` | Nine `disabled_slots` flags and power |
| `lectern_set_page` | Zero-based `page` | `page` and `page_count` |
| `lectern_take_book` | None | `book_present`. Check inventory separately for pickup. |
| `beacon_effect` | `primary_effect` and optional `secondary_effect` as namespaced IDs | Level eligibility, payment consumption and effects selected |

For example, after a driver has opened a stonecutter and staged the input,
it can review the available results and select one without collecting it.

```python
from baritone_client.common import utility_menus as menus

screen = menus.get_screen(client)
if screen["type"] == "StonecutterMenu" and screen["cursor_empty"]:
    for index, option in enumerate(screen["visible_recipes"]):
        if option["id"] == "minecraft:stone_slab":
            if screen["selected_recipe_index"] != index:
                screen = menus.workstation_action(
                    client, "stonecutter_select", index=index,
                    sync_id=screen["sync_id"], workstation_token=screen["workstation_token"],
                )
            print(screen["slots"][1])
            break
```

Smithing uses slots 0 through 2 and result 3. Grindstone, anvil and
cartography use inputs 0 and 1 and result 2. Inspect the smithing trim or
upgrade, grindstone enchantments and repair damage as applicable. Map copies
preserve the map ID. For locking and scaling the helper checks the original
ID and ingredient, then waits for the processed map to receive a new ID.
See [workstations](WORKSTATIONS.md) for crafting, brewing and enchanting.

## Storage and world actions

- [Storage](../src/baritone_client/common/utility_storage.py) opens chests,
  trapped chests, copper chests, barrels, ender chests, shulker boxes,
  hoppers, dispensers and droppers. Start with an empty main hand and no
  open menu. `verified_transfer` requires source and target menu slots,
  item ID, exact quantity, sync ID and token. It checks both slots and the
  cursor after each click. Several blocks share a menu type, so prevent
  other drivers from opening a different container during a transfer.
- [World interactions](../src/baritone_client/common/utility_interactions.py)
  cover individual bookshelf slots, jukebox occupancy, bell animation,
  statue poses, compass binding and sign editing. A decorated pot deposit
  reports the inventory decrease. The server retains the actual contents.
- [Processing](../src/baritone_client/common/utility_processing.py) observes
  both campfires, compost levels and bucket changes to cauldrons. Item
  disappearance and level changes cannot establish pickup. Respawn anchor
  actions require the Nether. The client cannot confirm the saved spawn.
- [Redstone](../src/baritone_client/common/utility_redstone.py) operates
  levers, buttons, repeaters, comparators, daylight detectors and note
  blocks. Sampling can miss short pulses. `trigger_crafter` needs an
  adjacent unpowered lever and a caller-supplied observer returning
  `count` and `trigger_observed`. It checks both blocks and the output
  increase. The low-level helper leaves the lever on. The scheduled
  `crafter_cycle` also verifies a reset after a confirmed output.
- [Villagers](../src/baritone_client/common/villager.py) maps all 13
  job sites. `find_villager_workstation` includes filled cauldrons.
  `establish_villager_profession` requires a named adult villager UUID,
  an unoccupied position, a nearby unemployed target without another
  eligible candidate close to the site, and the correct block in hand.
  It attempts one placement and observes the profession on that UUID.
  Server job-site ownership remains unknown.

### Targeting and verification

`interact_block` accepts `expected_block`, `expected_state`, `expected_item`
and `expected_dimension`. For a specific hit supply `face` and all three
normalized coordinates `hit_x`, `hit_y`, `hit_z`. The real hit must be in
reach and on the requested block and face. Check the resulting state.

For `place_block`, `support_face` is the face clicked on a neighboring
support. The coordinates specify the destination. `expected_placed_block`
allows a matching wall sign, wall torch or wet sponge. Use
`place_on_face(..., expect_wet=True)` for immediate sponge absorption.
`wait_for_block` can check rail shape, powered or extended state, a lit lamp,
waterlogging or dried ghast hydration. Verify movement, water removal,
growth and other downstream effects independently.

### Directional placement

Check `get_version.capabilities.directional_placement_v1` before supplying
`facing` to `place_block`. Older clients can omit it to keep ordinary
placement. Provide top-level integer `x`, `y`, `z`, an explicit
`support_face`, and identical namespaced `block`, `expected_item` and
`expected_placed_block` values. Select the matching item before calling.

| Block | Allowed facing and support |
| --- | --- |
| Piston, sticky piston, crafter | Horizontal, opposite the player's look. Crafters must be upright. |
| Observer | Horizontal, along the player's look. |
| Hopper | Horizontal or down, opposite the clicked support face. |
| Stone button | Wall only, same direction as the horizontal support face. |

The player must be in survival, on foot on the ground with no open menu,
hold-to-crouch enabled and crouch released. The bridge crouches, aims at
the support, checks a real ray and vanilla placement prediction, and uses
the selected item once. It releases crouch when finished. The look direction
remains changed. Choose a standing position that allows the requested
orientation. A successful response includes `placed`, `postcondition_verified`,
`observed_block`, `facing` and `state` after matching client observations on
two distinct game ticks. Reconcile failures against the block and inventory
before another attempt.

With `crafter_feed_v1`, `get_screen` reports `crafter_disabled_slots` and
`crafter_powered` on a CrafterMenu. Inputs occupy slots 0 through 8, player
inventory 9 through 44 and the preview 45. The menu does not identify its
world position. Serialized stacks mark `plain_for_feed` true only for
nonempty stackable items matching their default components.

`edit_sign` requires the current vanilla editor, exact position, boolean
`front`, four matching `expected_lines` and four replacement `lines`.
The bridge checks the visible text, draft, wax state, reach and line width,
submits through that editor once and observes the resulting visible text.
