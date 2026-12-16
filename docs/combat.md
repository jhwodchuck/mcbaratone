# Combat policy and evidence

The controller uses one shared defense policy (`common/defense.py`) with
supervised execution in `common/combat.py`, `combat_melee.py`, and
`ranged_defense.py`. Navigation, foreground work, and ambient survival use
that policy rather than implementing separate combat engines. Combat actions
must preserve the physical input session's ownership and must not substitute
command dispatch for observed effects.

## Strategy and recovery

The policy assesses fresh player and entity observations, checks health,
armor, weapon readiness, distance, hostility, and incoming projectiles, then
chooses clear, alert, evade, engage, or recover. Escapes require a verified
postcondition. A repeated unsuccessful melee engagement with no
verified escape changes the subsequent defense decision to evasion; the
existing ranged and cornered-defense options remain available. It does not
weaken the critical-health or multiple-threat rules. A successful escape or
resolved target clears that failure memory. The shielded-blaze exception
uses the same failure memory and selects an eligible nearby blaze.

Defensive archery distinguishes released attacks from subsequently observed
target health loss, no progress, disappearance, and unknown evidence. A missing
target is not proof of a kill. Consecutive ineffective shots are bounded; the
normal escape policy remains available. Nether departure uses observed equipment
readiness rather than treating a carried, nearly exhausted shield as sufficient.

Combat is a foreground interruption, not an objective completion. A worker
must verify its position and task-specific postconditions before resuming.
Ownership and conservative fallback reduce accidental displacement; they do
not guarantee that every terrain, hostile group, or objective is safe.

## Offline report and validation

Run against a copied event journal and optional death blackboxes, with no client
connection:

```sh
python -m baritone_client.common.combat_report path/to/events.jsonl path/to/death_blackbox_example.jsonl
```

Use `--since` and `--until` for a Unix-time window in seconds. Include rotated
journals when needed. Retained event windows may contain incomplete encounters;
unknown evidence must remain unknown. The report separates encounter outcomes,
observed health changes, individual action outcomes, and open encounters.
A same-session recent open encounter can be associated with a death as a
heuristic, not proof of its cause. A target health decrease is observation,
not proof of damage attribution in a
multi-entity encounter. Death blackboxes are bounded historical windows, not
an exhaustive death ledger.

Use synthetic fixtures for offline regression scenarios. Live functional combat
acceptance requires a disposable, explicitly authorized test world; see the
[functional-test safety instructions](../tests/functional/README.md). Compare
verified survival, task resumptions, actual loot or objective progress, and
encounter outcomes before accepting a tactical change. Offline tests do not
establish a live combat win rate.

## Tactical action selection

The tactical director builds on the shared defense decision; it does not
replace its threat classifier or authorize offensive objectives. It records
strategy selection, attempted actions, and their outcomes separately. A mob
profile orders candidate interventions; each action independently checks
fresh evidence and may decline. A clean pre-action refusal permits fallback;
an uncertain action ends the tick so subsequent tactics use a new observation. Unknown, boss, or otherwise unsupported
threats retain the established conservative evasion and recovery behavior.

- **Melee and shielded approach:** retain supervised targeting, cooldowns,
  retreat thresholds, and the isolated-blaze exception. The latter is bounded
  by live health, equipment and additional-threat checks during the fight.
- **Ranged:** ordinary ranged defense retains its range, armor, health and
  arrow budgets. An isolated flying target (blaze or ghast) may be shot from
  range, but the bot does not pursue its drops through unverified terrain.
- **Shield guard:** a short, exclusive offhand hold is available only for
  qualified blockable threats. It requires measured equipment, safe footing,
  fresh threat evidence and post-intervention observation; it does not
  establish that projectile damage was blocked.
- **Cover:** a one-block same-level step behind observed full terrain is
  available for an isolated visible ranged attacker. The route uses restricted
  movement settings (no breaking, placing, sprinting, parkour or falling),
  requires safe support and clear foot/head space, and verifies arrival and
  lost line of sight. This is not general terrain planning or a shelter builder.
- **Escape and cornered defense:** preserve the existing conservative fallback
  when an intervention is ineligible, unsuccessful, or unverified. A successful
  short intervention is not proof that the encounter ended.

Equipment upkeep favors durable carried combat equipment; an emergency melee
weapon can still be used when no durable alternative exists. Shield replacement
uses verified carried ingredients and observes the resulting shield. Bow upkeep
uses measured durability rather than merely counting bows.

### Interrupted routes

A supervised three-dimensional coordinate route or Nether travel route can
replan its original goal once after a canonical defense interruption and only while its original
deadline remains open. A fresh, complete observation must establish the same
world/player scope, healthy and fed grounded footing, bounded displacement,
no active path or nearby assessed threats, and applicable route guards.
Column-only chat goals and custom defense callbacks remain abort-only. Fortress
travel also requires confirmed cancellation of the previous path under its
exclusive input owner. A resumed
dispatch requires an acknowledged new goal identity; it is not arrival or
objective completion, and never resumes arbitrary mining, crafting, building,
or inventory mutations. Those callers still own their task postconditions.

### Measuring tactics

The offline report exposes `tactical_strategy_outcomes`,
`observed_tactical_strategy_switches`, and the observed route interruption
transitions and lifecycles. Selections, attempts, handled actions, verified
outcomes and failures are distinct; do not infer kills or prevented damage
from a handled action. An interruption may be abandoned, resumed, or open in
a partial journal. A resume is evidence that a route was replanned, not that
it ultimately reached its goal. This report supports before/after comparisons
without interpreting missing data as success.
