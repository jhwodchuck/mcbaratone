"""Hit Endermen trapped in a cave pit from a tunnel cell they cannot reach.

Endermen that carry a block never despawn, and in the dark they do not teleport
away. Groups of them collect in holes too deep to step out of. The miner digs a
two-high tunnel, too low for an Enderman, to a cell whose floor is two blocks
below the pit floor. From there the pit is within the player's reach, while a
mob's melee box starts at its own feet and so never touches the player's head.
Drops on the pit floor are close enough to be picked up through the opening.
"""

from collections import Counter
from dataclasses import dataclass
import math
import time
from typing import Tuple

from . import combat_loadout, combat_telemetry, tunnel_work
from .combat import ensure_alive
from .combat_action import exclusive_combat_action
from .defense import assess_threats
from .path_lighting import _read
from .pearl_combat import _END, _PEARL, _cell, _frame, _in_reach, _look
from .tunnel_miner import MIN_FREE_SLOTS, MINING_PICKAXES, OPEN_BLOCKS, PLAN_MOVES, MineAbort, TunnelMiner
from .tunnel_planner import (Cell, GRAVITY, STONE, coarse_waypoint, evaluate_move, is_ore, is_support, plan)

MIN_GROUP = 3
MIN_DEPTH = 16  # Shallower groups belong to the ordinary surface watch.
MAX_MOVES = 140
MAX_FALLS = 5
FIGHT_SECONDS = 300
QUIET_SECONDS = 6
CALM_SECONDS = 45  # Vanilla Endermen stay angry for up to 39 seconds.
MIN_HEALTH = 16
SIDES = ((1, 0), (-1, 0), (0, 1), (0, -1), (1, 1), (-1, -1), (1, -1), (-1, 1))


@dataclass(frozen=True)
class Strike:
    stand: Cell
    approach: Cell
    openings: Tuple[Cell, ...]


def groups(entities, below):
    """Cells holding several living Endermen well below ``below``, largest first."""
    found = Counter(_cell(e) for e in entities if e["type"] == _END and e["health"] > 0)
    return [(cell, n) for cell, n in found.most_common() if n >= MIN_GROUP and cell[1] <= below - MIN_DEPTH]


def in_pit(entity, pit):
    """An Enderman inside the pit or its opened side, whatever its mood."""
    if entity.get("type") != _END:
        return False
    x, y, z = _cell(entity)
    return abs(x - pit[0]) <= 1 and abs(z - pit[2]) <= 1 and 0 <= y - pit[1] <= 2


def strikes(view, pit):
    """Sealed attack cells around ``pit``, straight openings before corner ones."""
    px, py, pz = pit
    found = []

    def rock(cell):
        block = view.block(cell)
        return (block in STONE or is_ore(block)) and not view.near_fluid(cell)

    for dx, dz in SIDES:
        x, z = px + dx, pz + dz
        stand, window = (x, py - 2, z), (x, py, z)
        # Solid rock above keeps the window one block high, too low for any
        # adult mob. Gravity blocks must never rest on the player's column.
        if not (all(rock(c) for c in (stand, (x, py - 1, z), window, (x, py + 1, z)))
                and is_support(view.block((x, py - 3, z))) and not view.near_fluid((x, py - 3, z))):
            continue
        openings = (window,)
        if dx and dz:
            sides = [c for c in ((x, py, pz), (px, py, z))
                     if not view.near_fluid(c) and (view.block(c) in GRAVITY or rock(c) or c not in view.voxels)]
            if not sides:
                continue
            openings += (min(sides, key=lambda c: (c in view.voxels, view.block(c) in GRAVITY)),)
        # Enter level, from the side facing away. A stair into the cell would
        # need the window as headroom and open it before the player is in place.
        for ax, az in ((dx, 0), (0, dz)):
            approach = (x + ax, py - 2, z + az)
            if approach != stand and all(view.inside(c) for c in (approach, *openings)):
                found.append(Strike(stand, approach, openings))
    return found


class PitMiner(TunnelMiner):
    """The iron miner's dig, hop and retreat rules with a pit as the target."""

    def __init__(self, client, pit, **kwargs):
        super().__init__(client, **kwargs)
        self.pit = pit
        x, y, z = pit
        self.wall = {(x + i, y + j, z + k) for i in (-1, 0, 1) for j in range(-3, 5) for k in (-1, 0, 1)}

    def hostiles(self, player_state=None):
        """The trapped group cannot reach a two-high tunnel. Count everything else."""
        real = self._call

        def call(route, payload=None):
            data = real(route, payload)
            if route == "get_entities" and isinstance(data.get("entities"), list):
                try:
                    kept = [e for e in data["entities"] if not in_pit(e, self.pit)]
                except (KeyError, TypeError, ValueError) as exc:
                    raise MineAbort("entity telemetry invalid") from exc
                data = {**data, "entities": kept}
            return data

        self._call = call
        try:
            return super().hostiles(player_state)
        finally:
            del self._call

    def _aims(self, here):
        x, y, z = self.pit
        aims = [(x + 4 * dx, y - 2, z + 4 * dz) for dx, dz in SIDES]
        return sorted(aims, key=lambda c: math.dist(c, here))

    @tunnel_work.supervised
    def approach(self):
        """Tunnel to a strike cell, or raise ``MineAbort`` with the reason."""
        aims = self._aims(self.cell())
        while True:
            self.check()
            if self.stats.moves >= MAX_MOVES:
                raise MineAbort("pit tunnel too long")
            if self.free_slots() < MIN_FREE_SLOTS:
                self.make_room()
                if self.free_slots() < MIN_FREE_SLOTS:
                    raise MineAbort("inventory full")
            view = self.view()
            here = view.center
            if self._count("minecraft:torch") <= 0 and here[1] < self.surface_y - 12:
                raise MineAbort("out of torches")
            # Keep the rock around the pit whole until the strike cell is chosen.
            floors = self._protected_floors(here) | self.wall
            options = strikes(view, self.pit)
            path = None
            for strike in options:
                if here != strike.approach:
                    path = plan(view, here, {strike.approach}, self.own, self.surface_y, protected_floors=floors)
                    if not path:
                        continue
                    self.execute(path)
                    view, here = self.view(), strike.approach
                # Look again from beside the cell, with the whole pit in view.
                if strike not in strikes(view, self.pit):
                    path = None
                    break
                move = evaluate_move(view, here, strike.stand, self.own, self.surface_y)
                if move is None or set(move.dig) & self._protected_floors(here):
                    path = None
                    break
                self.advance(move)
                return strike
            while aims and not path:
                if here != aims[0]:
                    for steps, prefer_z in ((PLAN_MOVES, False), (PLAN_MOVES, True), (3, False), (3, True)):
                        path = plan(view, here, {coarse_waypoint(here, aims[0], steps, prefer_z=prefer_z)},
                                    self.own, self.surface_y, protected_floors=floors)
                        if path:
                            break
                if not path:
                    aims.pop(0)
            if not path:
                raise MineAbort("no sealed route to the pit")
            self.execute(path[:PLAN_MOVES])

    def open(self, strike):
        """Clear the openings from inside the cell. Loose gravel may refill one."""
        for cell in strike.openings:
            for _ in range(MAX_FALLS):
                self.check()
                block = self.block(cell)
                if block in OPEN_BLOCKS:
                    break
                if not (block in GRAVITY or block in STONE or is_ore(block)):
                    raise MineAbort(f"unexpected block {block}")
                with tunnel_work.dig_controls(self, strike.stand):
                    self.equip(MINING_PICKAXES)
                    tunnel_work.verify_stand(self, strike.stand)
                    self._call("dig_block", dict(zip("xyz", cell), max_ticks=160))
                deadline = time.monotonic() + 9
                while time.monotonic() < deadline and self.block(cell) == block:
                    time.sleep(0.3)
                    tunnel_work.verify_stand(self, strike.stand)
                time.sleep(0.6)  # A falling block needs a moment to land.
            else:
                raise MineAbort("pit opening keeps refilling")

    def close(self, strike):
        from . import harness_ops

        try:
            return bool(harness_ops.place_block_exact(
                self.client, *strike.openings[0], "minecraft:cobblestone", allow_break=False))
        except Exception:
            return False  # The one-high window is not needed for a safe return.


def _unsafe(player, rows, stand, pit):
    if (_cell(player) != stand or player.get("is_on_ground") is not True or player.get("is_pathing") is not False
            or player.get("path_calculating") is not False or player["dimension"] != "minecraft:overworld"):
        return "moved"
    if (not MIN_HEALTH <= player["health"] <= 20 or player.get("on_fire") is not False
            or player.get("eyes_in_water") is not False):
        return "health"
    threats = assess_threats([e for e in rows if not in_pit(e, pit)], player)
    if any(t.distance <= 3 or (t.distance <= 8 and t.entity.get("can_see_player") is True) for t in threats):
        return "hostile"
    return ""


def fight(client, pit, strike, target, hunt, *, seconds=FIGHT_SECONDS):
    """Kill what is in reach. Any doubt about the cell, health or hit ends it."""
    from .inventory import count_item

    with exclusive_combat_action(client, blocking=False, wait_seconds=5) as owned:
        if not owned:
            return "busy"
        if not combat_loadout.equip_best_weapon(client, _END):
            return "no_weapon"
        # Aim at the legs. Looking near the eyes makes a close Enderman teleport.
        _look(client, pit[0] + .5, pit[1] + .6, pit[2] + .5)
        end = time.monotonic() + seconds
        quiet = None
        struck = set()
        while time.monotonic() < end:
            player, rows = _frame(client, 16)
            ensure_alive(client, player)
            reason = _unsafe(player, rows, strike.stand, pit)
            if reason:
                return reason
            alive = {e["uuid"]: e for e in rows if e["type"] == _END and e["health"] > 0}
            for uuid in struck - alive.keys():
                struck.discard(uuid)
                hunt.record("confirmed_kill" if any(e["uuid"] == uuid for e in rows) else "lost_target")
            if count_item(client, _PEARL) >= target:
                return "target_met"
            reach = [e for e in alive.values() if in_pit(e, pit) and _in_reach(player, e)]
            if not reach:
                quiet = time.monotonic() if quiet is None else quiet
                if time.monotonic() - quiet >= QUIET_SECONDS:
                    return "cleared"
                time.sleep(0.5)
                continue
            quiet = None
            if not str(player.get("main_hand", "")).endswith(("_sword", "_axe")):
                return "no_weapon"
            if (player.get("attack_cooldown") or 0) < 0.95:
                time.sleep(0.1)
                continue
            mob = min(reach, key=lambda e: (e["health"], e["distance"]))
            result = _read(client, "attack_entity", entity_id=mob["id"], min_cooldown=0.95)
            combat_telemetry.record_melee_attack(client, mob, result)
            if result.get("entity_type") != _END or result.get("entity_id") != mob["id"]:
                return "unverified"
            if result.get("attacked") is True:
                if mob["uuid"] not in struck:
                    hunt.record("encounter", mob_id=mob["id"], distance=mob["distance"])
                struck.add(mob["uuid"])
            elif result.get("reason") != "cooldown":
                return "unverified"
            time.sleep(0.2)
        return "timeout"


def calm(client, *, seconds=CALM_SECONDS):
    """Hold still until no Enderman nearby is angry, so defense does not bolt."""
    with exclusive_combat_action(client, blocking=False, wait_seconds=5) as owned:
        end = time.monotonic() + seconds
        while owned and time.monotonic() < end:
            player, rows = _frame(client, 16)
            ensure_alive(client, player)
            if player["health"] < MIN_HEALTH:
                return False
            if not any(e["type"] == _END and e["health"] > 0 and e.get("is_aggressive") is True for e in rows):
                return True
            time.sleep(1)
    return False
