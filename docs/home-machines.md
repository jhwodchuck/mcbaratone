# Home machine setup and verification

The controller can build a sugar cane harvester and a hopper-fed crafter,
run a charcoal kiln for XP, and collect from a working iron farm.
All four jobs are optional and disabled by default. The existing wheat
plot, charcoal supply, composter and furnace bank have separate policies.

## Enable a job

Use the regular survival controller's checkpoint directory. With the
controller stopped, put a private file named `home_machines.json` beside
its checkpoint. Copy the checkpoint's `world_signature` only after verifying
the intended world. Replace the illustrative coordinates below with surveyed,
dedicated locations. Omit jobs you don't want. Keep this file out of Git.

```json
{
  "world_signature": "<current world signature>",
  "cane_machine": {"enabled": true, "origin": [16, 64, 0]},
  "crafter_machine": {"enabled": true, "origin": [-16, 65, 0], "recipe": "gold_ingot"},
  "xp_farm": {"enabled": true, "target_level": 30},
  "iron_farm_work": {"enabled": true, "approved_output": [0, 65, 18]}
}
```

Leave `origin` out of `cane_machine` or `crafter_machine` to let the
controller choose the site. It searches within 22 m of home for ground it
can level with little digging and filling. It keeps clear of the house,
pen, storehouse, farm plots and other builds, and stays inside the base
wall. It then levels the floor, clears everything above it to air, and
pours the cane collector's source water. Finally it records the machine's
origin. A chosen origin persists across restarts, and naming a different
`origin` later is refused like any other move.

```json
{
  "world_signature": "<current world signature>",
  "cane_machine": {"enabled": true},
  "crafter_machine": {"enabled": true, "recipe": "gold_ingot"},
  "xp_farm": {"enabled": true}
}
```

The controller reads the file on resume. A seed and a world name or endpoint
must be available, with a matching signature. Duplicate keys, unsupported
settings, overlapping designated sites, or invalid permissions disable the
set. Look for `Home machines disabled` in the log. Removing the file or
setting a job's `enabled` to false pauses it on the next resume. Checkpoints
retain progress and store enabled flags as false. Never edit a checkpoint to
grant permission. A physically built redstone machine can still run when the
controller is paused.

Use [bridge 1.0.45 or later](../bridge/UTILITY_BLOCKS.md) with
`directional_placement_v1` and `utility_blocks_v1` for construction.
The crafter also requires `crafter_feed_v1`. Use hold-to-crouch, release
crouch, and keep one controller on the client. No command changes a block's
state directly. A placement requires the right held item, a visible support
face, the expected vanilla orientation and observed world state.

## Sites and materials

Each origin is an absolute integer XYZ block coordinate. East is +X and
south is +Z. Use unoccupied sites outside the house, paths, farm plots,
storehouse and pen. No relocation or adoption of existing machines is
supported. The controller can draw from managed home storage or craft
missing components at a nearby table with unlocked recipes. It keeps the
iron reserve when crafting. A single wood family and one eligible chest
per ingredient must suffice. It does not search the world for missing
quartz, redstone or other ingredients.

### Sugar cane

Choose a bare dirt, grass or sand block within 24 horizontal blocks and
three vertical blocks of home. Provide a source of water immediately east.
The level footprint extends one block west and east, two north and three
south. Clear the three blocks above the footprint and the space north of
the chest. Supply four cobblestone, a piston, observer, redstone dust,
chest, hopper and one sugar cane. When neither the pack nor a managed home
chest holds cane, the bot takes one stalk from a wild patch within 48
blocks of home, upper stalks first so the patch regrows. If none is in
reach it stops with `no starter cane` and retries on the next check.

The observer watches for the third stalk. The piston breaks the upper
stalks. A hopper to the north feeds the single chest two blocks north.
The bot checks the recorded construction steps before resuming. A later
increase in the chest count is evidence of yield. Growth needs active
random ticks and proximity. Drops can miss a single hopper. Compare chest
counts across growth cycles before assuming a collection rate.

### Hopper-fed crafter

The origin is the crafter itself, within 24 blocks of home and within two
blocks vertically. Provide a level 5 by 5 ground surface under three clear
layers of air. Supply a crafter, barrel, hopper and stone button.
The hopper feeds downward and the crafter ejects east into the barrel.
The controller presses a button on the north face once per eligible visit.

| Recipe | Carried input per output | Reserve |
| --- | --- | --- |
| `gold_ingot` | 9 gold nuggets | 0 |
| `iron_ingot` | 9 iron nuggets | 0 |
| `hay_block` | 9 wheat | 64 wheat |

The controller does not gather nuggets. Nether gold ore is avoided, so
`gold_ingot` and `iron_ingot` idle until nuggets reach a managed home chest.
`hay_block` uses surplus wheat from the home farm. The crafter is not
built until its feed is available.

The controller moves only a whole plain stack that fits the reserve.
It waits for the hopper to empty, checks all nine inputs and the recipe
preview, then requires one additional output and nine fewer inputs.
Leftovers stay queued. Do not change recipes or mix other items into these
containers. If a click or pulse is uncertain, leave the machine paused and
reconcile its physical inventory with the recorded queue before recovery.
The controller does not blindly repeat the action.

### Charcoal XP kiln

Choose a target level from 1 through 33. The default is 33. The job looks
for a level one-block kiln site. It can gather replenishable grove wood
and smelts three to eight logs per batch. It reserves four log equivalents,
eight fuel, prepared food and mining pack space. A fresh batch needs a
cold, empty furnace. Another smelting job can still discover this kiln.
Mismatched contents stop the job. Only an increase in total player XP
after collecting charcoal earns XP credit.

### Iron farm

The recurring job requires an existing farm. It uses a verified iron farm
phase record and an explicitly approved single output chest. To describe
an existing site instead, add `farm_location` and `structure_witnesses` to
`iron_farm_work`. Each location below is an XYZ array.

| Witness | Required evidence |
| --- | --- |
| `beds` | 3 to 8 bed positions, all the same half |
| `spawn_platform` | 9 to 128 distinct support positions |
| `water_source`, `lava_source` | One position each |
| `hopper`, `chest` | An enabled hopper feeding the exact approved chest |

All witnesses must be distinct and within 16 blocks of the farm anchor.
Keep the farm and collection point within 32 blocks of the starter house.
The job checks adult villagers, a screened zombie and safe access. It
takes at most one stack each of iron and poppies. The first visit
establishes stock. Later replenishment is measured separately from items
collected. Do not add items by hand when measuring production.

The older construction phase is separate. It now avoids transporting
entities into an unfinished structure. Its block witnesses cannot establish
fluid containment, villager separation or sustained golem production.
Do not treat a shell or a golem sighting as a commissioned farm.

## Acceptance checks

Inspect `telemetry/job_history.jsonl` and group entries by `attempt_id`.
Look for the selected job and its outcome, then verify the physical change.

| Event | What to check |
| --- | --- |
| `machine_materials` | Blocker before placement, such as missing ingredients or a locked recipe |
| `cane_machine` | Verified steps, output count and later gain |
| `crafter_machine` | Recipe, queue, pending action and confirmed barrel increase |
| `iron_farm_visit` | Population, blocker, stock, replenishment and collected quantities |
| `xp_farm` | Total XP before and after pickup, gain and next check |

Machine output reservations are local to the controller's records.
Other controllers must not share those inventories. Use an explicitly
authorized test world for physical acceptance. Confirm orientation,
growth, collection, a restart between visits and recovery from a blocked
site. Offline tests and a successful JAR build cannot prove these steps.

## Production report

Run `python -m baritone_client.production_report telemetry --hours 24` from
the controller run directory with the package installed. This reads only
retained job history segments. Check the first and last Unix timestamps
for coverage. Each job shows attempts, consecutive deferrals, last verified
work, last measured output and positive deltas by item. Empty output means
no positive observation in that window. An interrupted job or rotated log
can leave gaps. Never sum raw ore and its smelted products as separate ore.

Every five minutes of observed scheduling, `production_status` samples
assembly, permission, targets, next action and the earliest known retry.
Safety checks, cooldowns and higher priority work can delay a visit.
Crafter inputs reflect carried surplus after reserves. A managed chest
can cover up to one recipe's shortfall. A missing world-bound permission
leaves the relevant machine disabled. A structure or stocked chest alone
does not demonstrate production.

* `machine_materials` lists missing quantities and supply routes. Unfinished
  authorized machines raise the iron refill target and request redstone on
  eligible iron-tier trips. This does not launch a separate redstone trip.
  Starter cane comes from wild cane near home (`starter_cane`). Quartz
  still needs a source. The shared grid planner
  also makes wood slabs and composters with verified slot changes.
* `blueprint_site_search` explains rejected footprints by width. The farm
  tries 11, 9 and 7 blocks including the border and preserves the selected
  width for planting and repairs. An unsuccessful search retries hourly.
* `workstation_access` records furnace positions, chosen stands and verified
  access. Storage visits also include their stand. Failed stands lose
  priority on subsequent visits when another safe stand exists.
* `production_yield` counts confirmed furnace collections and bone meal.
  The report uses confirmed net gains for other machines, food and returned
  ore. A pen census is separate from gate completion. Inventory increases
  are observations, not proof of exclusive attribution in a shared world.

Gold work below the usual iron threshold requires a usable iron-tier pick
and the emergency ingot reserve in the pack. A recent, fuelled iron batch
can briefly defer redundant iron mining. Pending ingots are never spendable.
