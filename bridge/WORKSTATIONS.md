# Workstations in bridge 1.0.42

Start with an authorized controller and an already open menu. Use
`interact_block` on a reachable workstation and confirm `get_screen` if
the controller must open it. The examples assume a connected Python
`client` with TCP transport and one writer. They spend actual resources.

```python
from baritone_client.common import workstations as ws

version = client.transport.dispatch("get_version", {})
flags = version["capabilities"]
for name in ("brewing_v1", "enchanting_v1", "workstation_click_guard_v1"):
    if flags.get(name) is not True:
        raise RuntimeError(f"Missing bridge capability {name}")
```

## Menu identity and movement

`get_screen` exposes `sync_id`, `state_id`, `cursor_empty`, `total_slots`
and `slots`. Use the menu's slot numbers even for items in the backpack.
For brewing and enchanting, pass the opaque `workstation_token` from that
same read. It fingerprints the menu, items and cursor, plus enchanting
offers and seed where applicable. It is a stale-state check, not a lock.
Read fuel, progress and XP separately. Refresh after every click.

`ws.click(client, screen, slot)` requests a guarded quick move.
For exact placement, use `action="PICKUP", button=0` on the source, inspect
the cursor and target, then use the fresh screen to click the destination.
Button 1 is a right click. Return any remainder to a verified free slot.
Stop if an unexpected stack moves, the cursor is unclear or the menu changes.
Inspect the result before closing. Never blindly repeat a timed-out click.

## Brew one batch

A brewing stand has bottle slots 0 through 2, ingredient 3, fuel 4 and
player slots 5 through 40. Place water bottles and supply blaze powder for
fuel. Wait until `brewing.fuel` is positive and `ticks_remaining` is zero.
Leave slot 3 empty and isolate one nether wart in the pack for this example.

```python
stand = ws.inspect(client, "brewing")
slot = next(i for i in stand["brewing"]["ingredient_candidates"]
            if stand["slots"][i]["id"] == "minecraft:nether_wart"
            and stand["slots"][i]["count"] == 1)
outputs = ws.brew_once(client, stand, slot)
for stack in outputs:
    print(stack["components"]["minecraft:potion_contents"])
```

The game starts a valid mix automatically. The bridge asks the client's
potion recipe engine which player slots can change at least one bottle.
Once loaded, each entry in `brewing.bottles` has a `slot`, `can_mix` and,
when compatible, a `preview`. Check each bottle for mixed batches. The
helper waits for every predicted identity, completed timer and consumption
of the single ingredient. It returns changed stacks still in the stand.
Check `components["minecraft:potion_contents"]` as well as item ID to
distinguish potions sharing a container type.

For blaze powder as an ingredient, explicitly place it into slot 3 because
quick move can refuel the stand. Immediately read the loaded stand and call
`ws.wait_for_brew(client, loaded)` while previews are available. This path
also accepts a glass bottle remainder from dragon breath. Default timeout
is 35 seconds. If the menu closes or the timer expires, recheck progress,
ingredients and bottles before taking any other action.

## Enchant one item

Place one enchantable item or ordinary book in slot 0 and lapis in slot 1.
The remaining slots 2 through 37 belong to the player. Inspect first.

```python
table = ws.inspect(client, "enchanting")
info = table["enchanting"]
print(info["player_level"], info["lapis"])
for offer in info["offers"]:
    print(offer)
```

Each zero-based offer has `index`, `required_level`, `level_cost`,
`lapis_cost`, `clue_level`, `available` and a `clue` when resolved.
The level requirement can exceed the cost. Extra enchantments are unknown
until completion. Choose a specific clue and budget explicitly. For example,
with an eligible tool and approval to spend one level and one lapis,

```python
offer = info["offers"][0]
if (offer["available"] and offer.get("clue") == "minecraft:efficiency"
        and offer["level_cost"] == offer["lapis_cost"] == 1):
    output = ws.select_enchantment(client, table, 0)
    print(output)
```

The wire command `select_enchantment` requires `sync_id`, `workstation_token`
and integer `index` from 0 through 2. Creative and spectator are excluded.
The bridge checks the offer again, sends one native selection and waits
for matching XP and lapis decreases and the hinted enchantment. Check
`enchanted`, `postcondition_verified`, `offer`, `before`, `after` and the
level and lapis readings. The helper rereads slot 0, checking `enchantments`
or an enchanted book's `stored_enchantments`. Transfer the result separately.
A missing confirmation can mean an actual spend. Reconcile before proceeding.

## Crafting and other menus

With `crafting_displays_v1`, send `get_recipes` with
`{"filter":"minecraft:oak_planks","limit":10}`. The exact output filter
is optional. Limit defaults to 250 and ranges from 1 through 2000.
`recipes` contains unlocked shaped and shapeless crafting displays with
`id` (output), `yield`, `display_id`, `type`, ingredient choices by slot
and shaped width and height. Empty choices can represent empty cells.
This is a session-specific view of the recipe book. Special recipes,
locked recipes and other workstations may be absent.

Open an empty crafting grid with empty cursor. Send `click_recipe` with
`recipe` equal to the output ID, the chosen `display_id` and current
`sync_id`. Confirm the output slot before taking it separately. Check
inventory afterward. Discard display IDs on reload or reconnect.

Furnace menus expose `lit`, `cooking_progress` and `fuel_progress`.
Anvils expose `anvil_level_cost`. These readings do not implement renaming,
automatic gear selection or a policy for spending levels. The controller
uses the policy below for enchanting and brewing.

## Autonomous home visits

[station_jobs.py](../src/baritone_client/automator/station_jobs.py) competes
with other local work after bootstrap. It scans within 32 blocks of the
home anchor during safe Overworld daylight. It needs a clear
inventory menu and two empty pack slots. It checks the actual block, uses
the supervised approach, requires the bridge capabilities and takes the
shared input lock. It only loads an empty station. If supplies are missing, it checks eligible home storage. Each acquisition
plan has a four-visit limit and reserves ten free mining slots when fetching.
A catalog entry for a potion cannot establish its contents. The open chest
must show a suitable base bottle before transfer.

After a complete scan confirms a missing station, a separate lower-priority
job (155) can retrieve one or craft it at an existing crafting table and
place it on clear ground. This requires a useful recipe or item to enchant.
Crafting a table leaves three diamonds and ten obsidian. A stand protects
the twelve-eye reserve. Placement requires utility block support, a verified
block and inventory change. If raw materials are unavailable, other work
continues. These jobs do not drink potions or command expeditions.

* Brewing scores 173. Maintain one carried fire resistance potion first,
  then one healing potion. Long or strong variants satisfy the target.
  Use an ordinary awkward potion or start from water with nether wart.
  Finish with magma cream or a glistering melon slice respectively. A
  single visit loads one bottle. Refuel only with spare powder after
  reserving twelve Eyes of Ender equivalents across eyes, rods and powder.
* Enchanting scores 168. Prefer pickaxes, boots, chestplates, leggings
  and helmets in that order. For each prefer netherite, diamond, then iron.
  Only consider plain unequipped gear with at least two thirds durability.
  Skip a type already carried enchanted. Favor Fortune, Efficiency and
  Unbreaking on picks. Favor Feather Falling on boots and Protection on
  other armor. See the ordered lists in the policy for fallback clues.
  Within a clue prefer higher levels then lower cost. Keep at least 30
  levels and three lapis after the spend. Leave unsuitable offers alone.
* The shared five-minute base cooldown and existing retry policy bound
  attempts. After failed brewing, try eligible enchanting first next time.
  No success credit until the resulting stack is back in the pack.

Inspect scheduler decision gates named `brewing` and `enchanting` in
`job_history.jsonl`. A `workstation_visit` diagnostic and job outcome
distinguish deferred and verified work. If interrupted, reconcile the stand
before reusing it. The bot leaves unfamiliar contents in place. A server
can finish an already started brew after the controller stops waiting.

## In-game acceptance checklist

Only use a separately authorized test world and driver. Record the loaded
digest and initial inventory, XP, lapis, fuel and screen. Verify that an
invalid ingredient yields no candidate and that water plus wart produces
awkward potions. Test an ordinary book and an eligible tool separately.
Compare their final enchantments and actual spend. Change a slot before
submitting an old token and verify refusal with no spend. Verify crafting
grid placement separately from collecting the output. Finish with an empty
cursor and reconcile all inventory changes. Offline fixtures cannot prove
server synchronization, recipe modifications or latency behavior.
