# Scheduling utility block jobs

The [adaptive scheduler](../src/baritone_client/automator/utility_jobs.py) can
run a local work order for a specific world and player. It is dormant until
the operator supplies `utility_jobs.json` in that controller's checkpoint
directory. Use one authorized driver and keep plans and receipts out of Git.
Changes to the public source do not enable these jobs in any game.

## Example work order

This example supplies a stonecutter stock target and a separate storage
transfer. The coordinates are illustrative. Replace both identity placeholders
before use. On an authorized connection, read `get_state`, unwrap the successful
data payload and use `WorldIdentity.from_state(data).stable_hash` from
`baritone_client.world_identity` and `data["entity_uuid"]`. Check world
identity independently if the server provides only a name or address. A
replacement world can reuse that address.

```json
{
  "version": 1,
  "world_signature": "<world signature>",
  "player_uuid": "<player UUID>",
  "jobs": [
    {
      "id": "slabs",
      "action": "craft",
      "family": "stonecutter",
      "inputs": [{"slot": 0, "item_id": "minecraft:stone", "count": 1}],
      "expected": {"item_id": "minecraft:stone_slab", "count": 2},
      "stock_target": 8,
      "max_runs": 4
    },
    {
      "id": "supply-hopper",
      "action": "route",
      "family": "chest",
      "position": [2, 64, 1],
      "destination_family": "hopper",
      "destination_position": [3, 64, 1],
      "item_id": "minecraft:coal",
      "quantity": 2
    }
  ]
}
```

Use 1 to 64 jobs in a file of at most 256 KiB. Each `id` must be unique
and use 1 to 64 letters, digits, periods, underscores or hyphens. Choose a
canonical [family](../src/baritone_client/common/utility_blocks.py) and
integer `position` in X, Y, Z order. Only `craft` and `process` allow the
nearest loaded matching block in place of explicit coordinates. The
scheduler considers the first eligible job within five blocks. It does
not walk to remote stations. Keep all interactions within reach. Other
scheduler priorities can defer the job.

Jobs normally run once. For a workstation recipe or campfire batch,
`stock_target` (1 to 256) checks the current player inventory before each
run. `max_runs` (1 to 64) bounds attempts even if stock is consumed
elsewhere. A batch can overshoot the target. The utility cooldown is
15 seconds. Jobs are independent, so list order does not guarantee a
dependency between two jobs.

## Actions and required evidence

Use namespaced item and block IDs. State properties have string values
such as `{"lit":"true"}`. The [workflow dispatcher](../src/baritone_client/common/utility_workflows.py)
only accepts supported combinations. The controller's existing crafting,
smelting, brewing, enchanting, sleeping and portal routines remain separate.

| Action | Inputs and behavior |
| --- | --- |
| `inspect` | Any of the 73 families. Require `block_id` and optionally `expected_state`. Loaded ID and properties are checked. TNT is inspection only. |
| `observe_transition` | Supply `expected_before` and `expected_after` with `id` and optional `state`. Both states must be seen. |
| `place` | Place one hotbar `item` against `support_face` into observed air. Optionally check `expected_state`. Verify final block and one item consumed. Excludes signs, sponge, End portal frames and TNT. |
| `craft` | Stonecutter, loom, smithing table, anvil, grindstone or cartography table. Use explicit menu input slots, item IDs and counts as above. Keep each ingredient in one unambiguous stack. Check `expected.components` for trim, map or banner identity. Loom needs a namespaced `pattern`. Anvils require `budget.max_levels` and accept `operation` of `repair` or `rename` with `name`. Optional `max_damage` and `enchantments` constrain results. |
| `route`, `sort` | Use the nine storage families in [the block guide](UTILITY_BLOCKS.md). Route one item type as shown, optionally pinning `source_slot` and `destination_slot`. Sort takes 1 to 8 such `rules` from one source. Leave a free main pack slot. Capacity is checked before moving items and both ends are read after each transfer. |
| `observe_hopper` | Snapshot the five slots. With `item_id`, wait for its count to change. The destination remains unknown. |
| `process`, `collect` | Both campfires take `item_id`, `expected_output` and optional `quantity` from 1 to 16. Stay near enough to pick up food. Composter processing takes `item_id` and stops on an unobserved level change. Collect one bone meal. Cauldrons take `content` of `water`, `lava` or `powder_snow` and the corresponding hotbar bucket `item_id`. Use an empty bucket to collect. |
| `assign`, `trade`, `lock` | All 13 job-site families take an adult `villager_uuid` and site position. Assignment can place the workstation into air or observe a new profession at an existing site. Trade and lock each purchase once. Require `offer_index`, `expected_result_id`, `expected_payment_ids` and `payment_caps` keyed by item ID. Compare the current offer, usage, cost and acquired inventory. Profession and trade evidence cannot prove server-side job-site ownership. |
| `use`, `edit` | Use a lectern `page` (zero-based), bookshelf `slot` with optional `book`, jukebox with optional `disc`, pot, lodestone, bell, statue or note block. Supply `item` for a held book, disc, pot deposit or compass. Note pitch advances one semitone. Edit signs and hanging signs with `front`, four `expected_lines` and four new `lines`. |
| `configure`, `diagnose` | Set lever `powered`, repeater `delay`, comparator `mode`, daylight detector `inverted` or pulse a button. Diagnose reads up to eight `targets` by position. Short pulses may be missed. |
| `switch_assert`, `switch_sequence` | A lever needs `powered`, a `target` and its `expected_state`. Verify the output change on a supported piston, lamp, bulb or rail. A sequence takes up to eight `steps`. |
| `place_blueprint`, `crafter_cycle` | Specify up to eight circuit `blocks` with `item`, `position`, `support_face` and optional `expected_state`. Start with the named family at the requested position. Wire uses `minecraft:redstone_wire` and consumes dust. A preloaded crafter needs an adjacent off lever at `switch` and an `output_item`. Verify trigger and inventory gain before resetting the lever. |
| `validate`, `build`, `mount`, `ride`, `dismount`, `travel` | Specify a contiguous `route` of 2 to 64 rail positions from the origin, optionally with per-cell `families`. Build at most 32 supported cells. Rider actions require an existing ordinary cart's `minecart_uuid`. Travel checks the track and seat, mounts once, monitors motion and dismounts after arrival. Rails supply motion. Use hold-to-crouch controls. A ride timeout of 1 to 120 seconds can leave the player aboard. |
| `build_frame`, `activate`, `check_power` | Beacon or conduit. List 1 to 64 frame `blocks` with `position`, `item`, `hotbar_slot` and `support_face`, plus exact `costs` by item. Check power separately. Beacon activation takes `payment`, `source_slot`, `primary_effect` and optional `secondary_effect`. Conduit activation is automatic. Check the active block and player effect. |
| `absorb`, `hydrate`, `observe_growth`, `charge` | Specify water `cells` for a sponge with `support_face` or a dried ghast. Only hydration may place water at an explicit adjacent `water_position`. Growth requires block disappearance and a new nearby baby happy ghast. Use `polls` (1 to 15000) for long transitions. Anchor charging requires the Nether and glowstone. A saved spawn point is unconfirmed. |

## Interruption and recovery

Use bridge 1.0.44 with `utility_blocks_v1`. Rider jobs additionally require
`minecart_rider_v1` and purchases require `guarded_trade_v1`. Start with a
closed menu, empty cursor and a free hotbar slot. Work requires fresh safety
observations, at least 16 health and 14 food, no pathing, and daylight in the
Overworld. Only anchor charging runs in the Nether. Recheck the identity,
workspace and nearby hazards before enabling a plan.

Before dispatch, the scheduler exclusively creates a pending file under
`utility_receipts/` for the world, player, job ID and run number. A verified
result replaces the pending file with a record containing the job and outcome
hashes. An unreadable receipt, changed job under an existing ID or uncertain
attempt halts selection at that entry. Moving items, placing blocks, spending
levels and purchases can have partial effects. There is no rollback.

If a job stops, preserve the plan and receipts. Inspect the actual menu,
cursor, inventory, equipment, relevant entities and target blocks. Account
for all partial changes before retiring an entry and authorizing any new ID.
Do not clear a receipt to retry. A successful check describes the evidence
observed by the client. It cannot establish hidden contents, causal links
between nearby events or persistent server state. The
[read-only probe](../tests/functional/README.md#utility-block-observation)
can check a specific block independently.
