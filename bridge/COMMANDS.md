# Fabric bridge command reference

Use the exact command in the first column with the [wire envelope](README.md).
Inputs below are key fields. For defaults, validation and complete response
fields, follow the handler class in [the registry](src/main/java/com/minecraftbot/baritone/CommandHandlerFactory.java).
[Mission routing](src/main/java/com/minecraftbot/baritone/MissionController.java),
[upload registration](src/main/java/com/minecraftbot/baritone/BaritoneAPIBridge.java)
and [request processing](src/main/java/com/minecraftbot/baritone/RequestProcessor.java)
supply the remaining routes. The offline contract test checks this index against source.

An accepted task can still fail during execution. Read the actual inventory,
menu, world or goal afterward. Commands that start Baritone or use chat are
particularly dependent on client configuration. See [workstations](WORKSTATIONS.md)
for brewing, enchanting, crafting, and validation examples.

## Inspection

| Command | Inputs and outcome |
|---|---|
| `get_version` | Read mod and protocol versions, artifact digest, process identity, registered_handlers and capability flags. |
| `get_state` | Read position, health, hunger, experience, effects, path state and world identity. With `sleep_v1`, `is_sleeping` reports the player state. `can_sleep_here` checks the local environmental bed rule only, excluding bed access and hostile checks. `is_raining` and `is_thundering` describe weather. `world_time` is the Overworld clock in ticks. |
| `get_entities` | Survey nearby entities within radius. Use a fresh entity ID before interaction. |
| `get_combat_snapshot` | Read player and nearby entity evidence together, optionally set radius. |
| `get_player_pos` | Read player coordinates. |
| `get_dimension` | Read dimension separately from player position. |
| `get_death_location` | Read last client-tracked death when present. |
| `get_events` | Poll by after_seq, optional type and limit. Omitting after_seq drains the legacy buffer. |
| `get_block` | Inspect x,y,z and block state. Missing block_light means unknown. |
| `find_blocks` | Search loaded blocks by blocks, optional center, radius and limit. |
| `get_view` | Inspect nearby voxels within radius. Air lighting needs get_block. |
| `scan_biomes` | Sample loaded biomes with radius and step. |
| `inspect_build_site` | Survey nearby build conditions within radius. |
| `screenshot` | Capture client image. Review filename, format, subdirectory and include_metadata before use. |

## Navigation and mining

| Command | Inputs and outcome |
|---|---|
| `goto` | Start movement to x,y,z with optional radius. Track the goal and confirm arrival. |
| `come` | Use the movement handler's come action. Check the resulting position. |
| `follow` | Request following entity through Baritone chat. Verify path activity. |
| `look` | Set yaw and pitch. |
| `look_at` | Turn toward x,y,z. |
| `goal` | Configure a goal by type and value. |
| `advanced_goal` | Choose action and matching goal fields. Chains use chain_id and steps. |
| `path` | Select action with waypoints or path_name. Check actual path progress. |
| `explore` | Explore from x,z. |
| `mine` | Request block_type or blocks with quantity. Verify inventory gains. |
| `axis` | Send the Baritone axis chat command. Verify that the client intercepts it. |
| `strip` | Send the Baritone strip chat command. Verify that the client intercepts it. |
| `quarry` | Request excavation by size and depth. |
| `tunnel` | Request a tunnel with optional width and target coordinates. Uses chat. |
| `tunnel_wide` | Aim toward x,z and request width and height through chat. |
| `cancel` | Cancel current work. Verify pathing stops. |
| `pause` | Request Baritone pause. |
| `stop` | Request Baritone stop. |
| `settings` | Read with get or change with set and value. Verify by reading back. |

## World interaction

| Command | Inputs and outcome |
|---|---|
| `interact_block` | Use a reachable block at x,y,z with hand. Verify the resulting screen or block. |
| `place_block` | Place block at position and inspect observed placement evidence. |
| `place_fire` | Attempt supported ignition at a validated position and inspect resulting block. |
| `use_bucket` | Choose operation pickup or place at the target. Verify fluid and inventory. |
| `break_block` | Start clearing one position via the builder. Verify the block changed. |
| `set_fast_break` | Set the client breaking mode with mode. Confirm settings before digging. |
| `dig_block` | Attempt bounded digging at x,y,z with optional face and max_ticks. |
| `attack_block` | Start a block interaction at x,y,z. Check resulting state. |
| `place_torches` | Try placing a hotbar torch at x,y,z. Verify block and light. |
| `farm` | Start farming with crop, range and replant options. Verify crop changes. |
| `use_item` | Use hand for duration_ms. Inspect actual consumption or effect. |
| `swing_hand` | Animate hand. No block or inventory effect implied. |
| `attack_entity` | Interact with entity_id subject to min_cooldown. |
| `entity_interact` | Use action, entity_id, entity_type and max_distance. Read entity state afterward. |
| `minecart_rider` | Use status, mount or dismount with minecart_uuid. Check riding, player_riding, occupied and position. Powered rails supply motion. |
| `entity_transport` | Use action with entity_id, vehicle_type or vehicle_id and destination as applicable. |
| `respawn` | Request respawn and verify survival state before moving. |
| `chat` | Send message. This can communicate externally or execute a command. |

## Inventory and workstations

| Command | Inputs and outcome |
|---|---|
| `get_inventory` | Read 36 main slots, armor, offhand, selected_slot, snapshot_valid and observed_tick. |
| `get_screen` | Read active menu, cursor, slots, merchant offers and workstation evidence. |
| `inventory_click` | Click a menu slot with type, button and sync_id. Supply workstation_token at supported stations. |
| `workstation_action` | Choose a menu action with sync_id and workstation_token. Read back before continuing. See [utility blocks](UTILITY_BLOCKS.md). |
| `edit_sign` | Submit four lines in the matching open sign editor using x,y,z, front, expected_lines and lines. Wait for observed text. |
| `select_enchantment` | Spend on one observed offer using index, sync_id and workstation_token. |
| `select_trade` | Choose merchant index. For a purchase pass count, sync_id and the full expected_offer from get_screen to reject a changed offer before spending. |
| `wake_up` | No arguments. Request departure from bed only while asleep. Check a fresh `get_state.is_sleeping` for wake confirmation. |
| `close_screen` | Close the current interface. Check cursor and inputs first. |
| `select_slot` | Select hotbar slot 0 through 8. |
| `equip` | Request item and slot. Inspect equipped slots afterward. |
| `throw_item` | Discard slot, optionally all. Irreversible once items are lost. |
| `get_recipes` | Read unlocked shaped and shapeless crafting displays. Optional exact output filter and limit. |
| `click_recipe` | Place one display_id matching recipe output into an empty crafting grid using sync_id. |
| `place_recipe` | Provide exact ingredient placements, expected_output, expected_count and up to three crafts. See recipe execution below. |
| `craft` | Request item and count or recipe identifier. Confirm the inventory delta. |
| `auto_craft` | Use craft, discover, queue, status or clear. Craft runs a direct catalog recipe using item or recipe_id and quantity. |
| `craft_advanced` | Run one direct catalog recipe using item, quantity and optional use_workbench. The request can include up to three craft batches. |
| `smelt_items` | Use current furnace sync_id, input_slot, fuel_slot and expected_output. |

### Recipe execution

Python owns dependency planning and dispatches each step in order. The
`auto_craft` optimize action estimates direct costs and returns
`needs_python_plan` when it cannot meet the requested quantity directly.
`craft_advanced` can open a reachable crafting table for a direct recipe when
`use_workbench` is true. Its result reports one completed step after collection
is verified and includes the actual count when the bridge observed a partial craft.

`place_recipe` requires an empty grid and cursor. It can use an unlocked
recipe display that matches the expected output, per-craft yield, and exact
allocation of plain ingredients. Matching customized stacks disable native
placement, and individual slot clicks select only plain ingredients. The
bridge verifies the placed ingredients and output before collecting a native
result. If a dispatched placement cannot be verified, read the grid and
inventory before retrying.

## Building and uploads

| Command | Inputs and outcome |
|---|---|
| `build` | Start a saved schematic at x,y,z with schematic. Verify the placed structure separately. |
| `sel` | Default status. Set via action set and x1,y1,z1,x2,y2,z2. Use clear or expand, contract, shift with direction and blocks. |
| `schematic_init` | Reserve a new name with size in bytes and optional priority. |
| `schematic_chunk` | Append base64 data to name once on the owning socket. Check received bytes. |
| `schematic_commit` | Publish name after size and optional sha256 verification. Check saved. |
| `upload_progress` | Read received_bytes and progress_percentage for an active name. |
| `upload_list` | List active uploads on the bridge. |
| `upload_cancel` | Abandon the owning connection's unfinished name. |
| `upload_stats` | Read aggregate upload counts and limits. |

## Mission and operations

| Command | Inputs and outcome |
|---|---|
| `mission` | Compatibility entry for action status, queue or checkpoint. |
| `mission_status` | Read the in-memory mission snapshot. |
| `mission_queue` | Read queue or modify with actions or clear. |
| `mission_checkpoint` | Set bridge phase and optional note. Separate from a controller checkpoint file. |
| `mission_macro` | Run name with params or dequeue a queued macro. |
| `mission_advance` | Request next mission phase. |
| `mission_retry` | Request a retry of the current mission phase. |
| `mission_reset` | Reset mission state. Confirm ownership and intent first. |
| `sequence` | Run sequence or commands. Rollback is partial and cannot guarantee restoring consumed resources. |
| `debug_reset_circuit` | Operator action that resets the dispatcher circuit breaker. |

## Preventive sleep

The controller offers preventive_sleep near a recorded Overworld home bed
when the bridge reports a legal sleep window. A thunderstorm also qualifies.
It checks ground threats first and approaches within one block. It waits
at least ten minutes after verified rest and a minute after a failed walk
or bed use. A busy controller retries after five seconds. Nearby phantoms
or an unreadable local scan defer mining without charging a failed trip.

Inspect job_history.jsonl by attempt_id. sleep_status reports the window,
reason and seconds since verified sleep (null if unknown) on changes or
after five minutes. sleep_mining_hold records blocked departures.
sleep_attempt, bed_entered, bed_exited and sleep_outcome distinguish
intent, actual player state, waking and final result. Success needs two
one-second sleeping samples followed by an awake observation. After eight
seconds the client can request waking even if other players stayed awake.
This confirms individual rest, not that the whole world skipped the night.
