# Villager trading for Ender pearls

The End preparation phase can earn emeralds from surplus goods and buy
pearls from existing adult clerics. It uses the guarded trade route in
the Fabric bridge. The trading hall grows one workstation at a time in the
existing village. Villagers remain free to move. The controller does not
move or breed them, change professions or break workstations.

## Trading hall

After closing a verified merchant menu, the controller can record a lit,
covered aisle beside a brewing stand or composter. A later visit rechecks
the workstation, the aisle and the merchant's position. A roaming merchant
can still be approached outside the hall.

If the site needs cover, the controller looks for bare ground near the
workstation. One open bay takes 16 cobblestone and a torch. A raised farm
with a clear log walkway can instead use a narrow awning supported on the
lower verge. This needs ten cobblestone and one torch and leaves the logs,
crops, composter and irrigation untouched. The controller keeps eight
blocks and four torches for travel, loads trade goods first,
and can craft one batch of torches at home. Construction uses a separate
daylight allowance and a saved plan so a partial bay can resume. It never
starts a separate building expedition. An outstanding payment blocks work.
A crowded or uneven site can remain unbuilt.

The compact journal records `trading_hall` events with the merchant,
workstation, aisle, placements and outcome. Reusing existing cover and
finishing a new bay have distinct outcomes. A completed bay alone proves
neither a trade nor a villager promotion.

## When a trip starts

The controller first checks the pearl requirement for Eyes and gateway
travel, including available banked pearls. The normal hunt equipment check
must pass. After at least one empty watch, a clear daylight window can
be used for a village visit. An unfinished hunting shelter keeps priority.
Ordinary hunts remain available when a trip is ineligible.

A departure needs all of the following.

- A known home, a recorded Overworld village, a verified world identity
  and a bridge reporting `guarded_trade_v1`.
- A safe stationary start within 96 horizontal blocks of home. Loading
  prefers the largest managed stacks with a verified adjacent stand.
  Only rotten flesh may also come from a mining overflow chest. The
  chest must be a single, unreserved home chest before and after opening.
  Machine inventories, player chests and possible joined halves are excluded.
  An inventory recount must match each withdrawal. If the approach failed
  before a chest interaction, an unchanged pack, empty cursor and safe home
  stop allow another source. An uncertain interaction ends loading.
  For a boxed-in single chest the bot may stand on the dry single chest
  in front after checking clearance. It rechecks the grounded position,
  safety and inventory before opening only the intended chest.
- At least 18 health, 18 hunger, 32 bread-equivalent meals, a verified
  combat kit and six free pack slots after loading trade goods.
- Time for the outward and return walks before dusk. The initial village
  center must be within 256 horizontal blocks of home. Reaching a nearby
  village, observing a merchant and verifying a normal return unlocks
  known village centers up to 768 blocks away. The time check can still
  rule out a distant trip, especially after the first part of the morning.

The controller disables digging and placement during travel. It checks
the route and stops at intervals of about 64 blocks. A visit considers
up to five merchants near the recorded center. Conditions are rechecked
at each stop and before payment. The bot may stand on the edge of a
lowered path if its feet and the grounded observation agree on the same
block. A failed stop emits a `stop_check` with the reason, position
and return flag. The return follows verified outward
stops in reverse when available. If interrupted, the controller only
attempts the return on the next End preparation pass. A verified home
arrival starts a ten-minute cooldown. Nearby village markers share a
ten-minute visit cooldown.

## What the bot can pay

All prices come from the current menu. These ceilings apply to a single
trade. A second input, a sold-out offer, a modified payment stack or an
unverified menu disqualifies the payment.

| Villager | Goods sold for one emerald | Minimum left in the pack |
| --- | --- | --- |
| Farmer | 22 carrots | 54 carrots |
| Farmer | 15 beetroot | 1 beetroot |
| Farmer | 26 potatoes | 16 potatoes |
| Farmer | 20 wheat | 24 wheat |
| Fletcher | 32 sticks | 16 sticks |
| Cleric | 32 rotten flesh | 0 rotten flesh |

The food reserve also applies after a sale. An unknown village gets a
first visit with available carrots, rotten flesh and emeralds. A short
scouting trip can leave extra carrots at home when the bot already has
32 meals and enough rotten flesh for a sale. Later
loads use recorded offers. Merchant observations expire after six hours.
They guide packing and destinations only. Every payment needs fresh
evidence from the villager and the current screen.

An expert or master cleric can sell one pearl for up to five emeralds.
If no affordable pearl supplier is known, a lower-level cleric can gain
experience from sales of redstone, lapis lazuli or glowstone. The bot
pays at most one, one or four emeralds respectively. It stops buying
leveling goods when the next level has enough XP or the trip has spent
12 emeralds on leveling. Each trip allows at most 16 verified trades.
There is no guarantee that an expert cleric will offer pearls.

## Reading the evidence

The controller writes these events to telemetry and compact job history.

| Event | What it proves |
| --- | --- |
| `villager_offer` | Merchant identity, profession, level, XP, accepted goods and whether a qualifying pearl offer exists. An offer can be out of stock. |
| `villager_trade` | A one-use receipt matched the observed price and the inventory gained the result after the menu closed. The purpose is `earn`, `level` or `pearl`. |
| `villager_receipt` | Unexpected trade counter, XP and demand observations. A request to refresh a menu does not confirm the sale. |
| `villager_level` | A fresh observation of the same cleric after closing the menu confirmed a higher level. XP alone cannot prove promotion. |
| `village_trip` | Departure, verified loads, skipped sources, stop reason, recovery or verified home arrival. The home event gives net changes in carried emeralds and pearls and the count of confirmed trades. |

Use a confirmed pearl purchase and a home event with positive pearl
change to verify collection and return. A positive pack delta on its
own cannot explain where a pearl came from. When space is tight, the
controller tries to bank only surplus trade cargo, preserving the
pre-trip amounts, currency and pearls.

## Interrupted purchases

The checkpoint stores `custom_data.pearl_trading`, scoped to the world.
The controller saves a `pending` order before selecting the exact offer
with the screen ID and `select_trade` count zero. After checking both
inputs, the output and empty hotbar destination, it takes one result
with a single slot swap. Shift-clicking a merchant result can spend
multiple payments. The controller checks the
use counter and result, closes the matching merchant screen, then
checks the final payment and result counts. Closing first lets the
server return unused items from the merchant input slots.

A workstation restock may reset the offer use counter during a trade.
The controller checks the XP increase and the exact demand change caused
by the reset, along with the original terms and both inventory changes.
If the result slot still references an older offer, it closes the menu
and requests a fresh one from the same merchant. No second payment is sent.

An unresolved order blocks further payments and building across restarts.
For a single earned emerald with recent offer evidence, a separate daylight
visit can verify the original merchant, its unique matching offer, exact
XP gain and both inventory counts again. This visit skips cargo loading,
sale selection and construction. A `village_trip` with stage `reconcile`
and reason `earned_confirmed` resolves the earlier sale without counting
it as a new trade. Missing evidence or a conflicting observation leaves
the order pending. Purchases cannot be resolved by this path.

Older earned-emerald records lack offer evidence. After comparing the
pending order, inventory and merchant XP, an operator can authorize the
same verification for that one order by setting
`MCBARATONE_RECONCILE_EARNED_AT` to the exact decimal string of
`custom_data.pearl_trading.pending.at` for that controller. Remove the
setting after use. A restart alone never authorizes a replay.

## Recovering between trips

A crowded pack can stall iron collection and delay the next merchant
visit. At home during End preparation, plain diamonds, prismarine crystals
and cleric leveling goods can go to storage after a completed return.
An active trip, unresolved receipt or custom stack protects that cargo.
The controller checks the pack again after storage work. Mining still
requires ten empty slots. A local armor repair can start with three.

Copper can fill empty armor slots during resupply and temporarily cover
a worn iron piece during repair. It does not satisfy the hunt requirement.
Look for missing equipment in `pearl_armor` and chest attempts and free
slot counts in `pack_space`. After a defense interruption, a verified
`tunnel_waypoint` with reason `earlier_waypoint` records a single retry
from a previous safe step. The miner rechecks each intervening step.

Run the offline simulations with
`python -m pytest -q tests/test_village_trading.py`.
