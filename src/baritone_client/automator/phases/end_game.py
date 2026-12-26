"""
Phase 9: End Game Logic
"""

from math import dist, hypot, isfinite

from ..blaze_resupply import clear_resupply, pending, request_resupply, service_resupply
from ..gameplay_plan import GATEWAY_PEARLS, EyeNeeds, eye_needs
from .. import pit_hunt, village_trading, warped_expedition
from ..expedition_observation import expedition_identity, observed_data, verified_active_portal
from ..phase_executor import PhaseHandler
from ..resource_manager import ResourceManager
from ..state_manager import Phase, StateManager
from ...common import TaskResult, SequentialTask, ActionTask
from ...common.combat import ensure_alive
from ...common.resources import ensure_supplies
from ...common.tasks import PacingHoldRequired
from ...common.inventory import (
    count_item,
    withdraw_required_from_catalog,
)
from ...common.navigation import goto
from ...common.enderman_hunt import hunt_endermen
from . import combat_readiness
from ...common.end import (
    acquire_elytra,
    acquire_shulker_boxes,
    activate_end_portal,
    enter_end_portal,
    fight_ender_dragon,
    find_end_city,
    find_end_portal,
    return_from_end,
    traverse_end_gateway,
    triangulate_stronghold,
)

_CENTRAL_END_RADIUS = 256
_OUTER_END_MIN_RADIUS = 768


class WorldUnlockHandler(PhaseHandler):
    """Phase 9: End dimension access - Hour 8-9."""
    
    def get_name(self) -> str:
        return "End Unlock (Hour 8-9)"
    
    def execute(self, client, resources: ResourceManager, state: StateManager) -> TaskResult:
        snapshot = observed_data(client.transport.dispatch("get_state", {}))
        if snapshot is None:
            return TaskResult.fail("Player dimension unavailable for End Unlock")
        ensure_alive(client, snapshot)
        if pit_hunt.resume(client, state) is not None:
            raise PacingHoldRequired("returning from the Enderman pit tunnel")
        warped_expedition.resume(client, state)
        village_trading.resume(client, state)
        active_portal = verified_active_portal(client, state, snapshot)
        if active_portal:
            clear_resupply(state)
        elif pending(state):
            resupply = service_resupply(client, state)
            if resupply is not None:
                return resupply
            snapshot = observed_data(client.transport.dispatch("get_state", {}))
            if snapshot is None:
                return TaskResult.fail("Player dimension unavailable after blaze resupply")
            ensure_alive(client, snapshot)
            active_portal = verified_active_portal(client, state, snapshot)
        dimension = str(snapshot.get("dimension", "")).lower()
        tasks = []
        outer_resume = False
        if dimension in ("overworld", "minecraft:overworld"):
            if active_portal:
                tasks.append(ActionTask(
                    "Provision gateway pearls",
                    lambda c: self._craft_eyes(c, state, resources, active_portal=True),
                ))
            else:
                tasks.extend([
                    ActionTask(
                        "Craft Eyes of Ender",
                        lambda c: self._craft_eyes(c, state, resources, queue_resupply=True),
                    ),
                    ActionTask("Locate stronghold", lambda c: self._locate_stronghold(c, state, resources)),
                    ActionTask("Find and activate End portal", lambda c: self._activate_portal(c, state, resources)),
                ])
            tasks.append(ActionTask(
                "Enter The End", lambda c: self._enter_end(c, state, resources, active_portal=active_portal),
            ))
        elif dimension in ("the_end", "minecraft:the_end"):
            position = self._position(snapshot)
            if position is None:
                return TaskResult.fail("End position unavailable for resume")
            if hypot(position[0], position[2]) >= _CENTRAL_END_RADIUS:
                # An unknown location cannot authorize central combat or gateway use.
                if not self._verify_outer_resume(client, state, snapshot):
                    return TaskResult.fail("Outer End resume lacks verified world, gateway or landmark")
                outer_resume = True
            self._record_end_entry(state, resources)
        else:
            return TaskResult.fail("End Unlock requires an observed Overworld or End dimension")
        if not outer_resume:
            tasks.append(ActionTask(
                "Kill Ender Dragon (one-cycle)", lambda c: self._kill_dragon(c, state, resources),
            ))
        tasks.extend([
            ActionTask(
                "Loot End City", lambda c: self._loot_end_city(c, state, resources, already_outer=outer_resume),
            ),
            ActionTask("Acquire 5+ shulker boxes", lambda c: self._acquire_shulkers(c, state, resources)),
            ActionTask("Grab Elytra", lambda c: self._grab_elytra(c, state, resources)),
            ActionTask("Return to Overworld", lambda c: self._return_overworld(c, state, resources)),
        ])
        
        executor = SequentialTask("End Unlock", tasks)
        return executor.run(client)

    @staticmethod
    def _checkpoint(state: StateManager, resources: ResourceManager) -> None:
        resources.refresh_inventory()
        state.save_checkpoint(resources.get_summary()["inventory"])

    @staticmethod
    def _continue_under_cover(client, state):
        """Stay at an occupied roof between hunts. Rotate only in clear daylight."""
        from ...common import pearl_shelter
        from ...common.path_lighting import _read

        data = getattr(state, "custom_data", {})
        roof = data.get("pearl_shelter")
        if not isinstance(roof, dict) or roof.get("complete") is not True:
            return False
        center = pearl_shelter.saved_center(state)
        if not center or not pearl_shelter.covered(client, center):
            return False
        scout = data.get("pearl_scout", {})
        dry = scout.get("dry", 0) if isinstance(scout, dict) else None
        if type(dry) is not int or dry < 0:
            raise PacingHoldRequired("pearl shelter rotation state unverified")
        if dry < 2:
            return True
        if not pearl_shelter.build_window(_read(client, "get_state"), starting=True):
            raise PacingHoldRequired("pearl shelter rotation needs clear daylight")
        return False

    def _craft_eyes(
        self, client, state: StateManager, resources: ResourceManager, *,
        queue_resupply: bool = False, active_portal: bool = False,
    ) -> bool:
        """Check stored ingredients, acquire missing pearls, and craft the eyes."""
        plan, pearls = self._eye_material_needs(client, active_portal)
        pearl_target = plan.eyes_needed + GATEWAY_PEARLS
        if not plan.eyes_needed and pearls >= pearl_target:
            return active_portal or self._record_eyes_ready(state, resources, 12)
        bank_requirements = {"minecraft:ender_pearl": pearl_target}
        if plan.rods_missing:
            bank_requirements["minecraft:blaze_rod"] = plan.rods_needed
        from ...common.pearl_shelter import at_partial_site
        needs_hunt = not plan.rods_missing and pearls < pearl_target
        resume = needs_hunt and at_partial_site(client, state)
        # Only a partial build may use the reduced local pack requirement.
        # A completed roof skips the catalog walk but still needs the full kit.
        under_cover = needs_hunt and not resume and self._continue_under_cover(client, state)
        if not resume and not under_cover:
            withdraw_required_from_catalog(
                client,
                bank_requirements,
                state=state,
                max_containers=3,
                max_travel_distance=96.0,
                max_vertical_distance=32.0,
            )
        plan, pearls = self._eye_material_needs(client, active_portal)
        if plan.rods_missing:
            return self._blaze_shortfall(state, plan, queue_resupply)
        if pearls < plan.eyes_needed + GATEWAY_PEARLS:
            # Rearm BEFORE hunting, never after dying. A completed earlier
            # phase proves historical progress, not the gear the bot is
            # actually wearing after a death, and the hunt itself now refuses
            # to provoke an Enderman while naked. Without this the refusal
            # would simply stall the phase at 0 pearls forever.
            from ..pearl_armor import prepare_home_armor
            # A partial roof can overlap the home storage radius. Keep the
            # catalog skip but allow the regular daylight restock path.
            if resume and state.custom_data.get("pearl_build_shortage") is True:
                from ...common.path_lighting import _read
                from ...common.pearl_shelter import build_window

                if not build_window(_read(client, "get_state"), starting=True):
                    raise PacingHoldRequired("shelter restock needs clear daylight")
                resume = False
            if not prepare_home_armor(client, state):
                return False
            if resume and not at_partial_site(client, state):
                resume = False
            ready = (self._ensure_combat_readiness(client, state, local_only=True) if resume
                     else self._ensure_combat_readiness(client, state))
            if not ready:
                print(
                    "  Pearl hunting deferred until armor, food, and health "
                    "are restored."
                )
                return False
            plan, pearls = self._eye_material_needs(client, active_portal)
        if plan.rods_missing:
            return self._blaze_shortfall(state, plan, queue_resupply)
        pearl_target = plan.eyes_needed + GATEWAY_PEARLS
        if pearls < pearl_target:
            if under_cover and not self._continue_under_cover(client, state):
                return False
            print(f"  Acquiring Ender pearls for Eyes and gateway travel ({pearls}/{pearl_target}).")
            village_result = False
            if resume:
                hunt_endermen(client, target_count=pearl_target, timeout=1200, state=state, local_only=True)
            elif under_cover or not pit_hunt.attempt(client, state, pearl_target):
                village_result = village_trading.attempt(client, state, pearl_target)
                if not village_result and (under_cover or not warped_expedition.attempt(client, state, resources, pearl_target)):
                    hunt_endermen(client, target_count=pearl_target, timeout=1200, state=state)
            plan, pearls = self._eye_material_needs(client, active_portal)
            if plan.rods_missing:
                return self._blaze_shortfall(state, plan, queue_resupply)
            pearl_target = plan.eyes_needed + GATEWAY_PEARLS
            if pearls < pearl_target:
                if village_result == village_trading.PRODUCTIVE:
                    raise PacingHoldRequired("verified village trades returned, recheck pearl needs")
                print(f"  Eye crafting blocked: Ender pearls remain {pearls}/{pearl_target}.")
                return False
        if plan.eyes_needed and not ensure_supplies(
            client,
            {"minecraft:blaze_powder": plan.eyes_needed},
            timeout=120,
        ).success:
            return False
        if plan.eyes_needed and not ensure_supplies(
            client,
            {"minecraft:ender_eye": 12},
            timeout=120,
        ).success:
            return False
        if count_item(client, "minecraft:ender_pearl") < GATEWAY_PEARLS:
            return False
        if active_portal:
            return True
        if count_item(client, "minecraft:ender_eye") < 12:
            return False
        return self._record_eyes_ready(state, resources, 12)

    @staticmethod
    def _eye_material_needs(client, active_portal: bool) -> tuple[EyeNeeds, int]:
        pearls = count_item(client, "minecraft:ender_pearl")
        if active_portal:
            return EyeNeeds(0, 0, 0, 0), pearls
        plan = eye_needs(
            count_item(client, "minecraft:ender_eye"),
            pearls,
            count_item(client, "minecraft:blaze_powder"),
            count_item(client, "minecraft:blaze_rod"),
        )
        return plan, pearls

    @staticmethod
    def _blaze_shortfall(state: StateManager, plan: EyeNeeds, queue_resupply: bool) -> bool:
        reason = f"Eye crafting requires {plan.rods_missing} more blaze rods."
        if queue_resupply:
            request_resupply(state, plan.rods_needed)
            raise PacingHoldRequired(reason)
        print(f"  {reason}")
        return False

    @staticmethod
    def _ensure_combat_readiness(client, state: StateManager, *, local_only=False) -> bool:
        """Rearm locally and let the scheduler handle iron shortfalls."""
        from ..pearl_armor_kit import ready_to_hunt

        return ready_to_hunt(client, state, local_only=local_only)

    def _record_eyes_ready(
        self,
        state: StateManager,
        resources: ResourceManager,
        count: int,
    ) -> bool:
        payload = state.get_phase_payload(Phase.WORLD_UNLOCK)
        payload["eyes_ready"] = int(count)
        state.record_phase_payload(Phase.WORLD_UNLOCK, payload)
        self._checkpoint(state, resources)
        return True

    def _locate_stronghold(
        self, client, state: StateManager, resources: ResourceManager
    ) -> bool:
        """Triangulate and durably persist the stronghold estimate."""
        existing = state.custom_data.get("stronghold_coords")
        if isinstance(existing, (list, tuple)) and len(existing) == 2:
            return True
        coords = triangulate_stronghold(client)
        if coords is None:
            return False
        x, z = (int(value) for value in coords)
        snapshot = client.transport.dispatch("get_state", {})
        position = snapshot.get("block_position", snapshot.get("position", {}))
        y = int(position.get("y", 64))
        state.custom_data["stronghold_coords"] = [x, z]
        state.add_location(
            "stronghold", x, y, z, dimension="overworld", tags=["triangulated"]
        )
        payload = state.get_phase_payload(Phase.WORLD_UNLOCK)
        payload["stronghold_coords"] = [x, z]
        state.record_phase_payload(Phase.WORLD_UNLOCK, payload)
        self._checkpoint(state, resources)
        return True

    def _activate_portal(
        self, client, state: StateManager, resources: ResourceManager
    ) -> bool:
        """Find and activate the End portal."""
        stronghold = state.custom_data.get("stronghold_coords")
        if isinstance(stronghold, (list, tuple)) and len(stronghold) == 2:
            snapshot = client.transport.dispatch("get_state", {})
            position = snapshot.get("block_position", snapshot.get("position", {}))
            if not goto(
                client,
                int(stronghold[0]),
                int(position.get("y", 64)),
                int(stronghold[1]),
                timeout=900,
                tolerance=16.0,
            ):
                return False
        # Let Baritone's structure goal refine the triangulated surface
        # estimate. Completion is still decided solely by the live frame scan.
        try:
            client.mission.macro("locate_stronghold", {})
        except Exception as exc:
            print(f"  Stronghold macro unavailable; continuing local scan: {exc}")
        portal = find_end_portal(client)
        if portal is None:
            return False
        px, py, pz = (int(value) for value in portal)
        state.custom_data["end_portal"] = [px, py, pz]
        state.add_location(
            "end_portal", px, py, pz, dimension="overworld", tags=["portal_room"]
        )
        if not activate_end_portal(client):
            return False
        self._checkpoint(state, resources)
        return True

    def _enter_end(
        self, client, state: StateManager, resources: ResourceManager, *, active_portal: bool = False,
    ) -> bool:
        if not self._ensure_end_fight_readiness(client, state):
            print("  End entry deferred until the dragon combat kit is verified.")
            return False
        if active_portal:
            snapshot = observed_data(client.transport.dispatch("get_state", {}))
            if snapshot is None:
                return False
            ensure_alive(client, snapshot)
            if (
                not verified_active_portal(client, state, snapshot)
                or count_item(client, "minecraft:ender_pearl") < GATEWAY_PEARLS
            ):
                return False
        portal = state.custom_data.get("end_portal")
        if not enter_end_portal(client, portal=portal):
            return False
        self._record_end_entry(state, resources)
        return True

    def _record_end_entry(self, state: StateManager, resources: ResourceManager) -> None:
        milestones = state.custom_data.setdefault("milestones", {})
        payload = state.get_phase_payload(Phase.WORLD_UNLOCK)
        milestones["end_entered"] = True
        payload["end_entered"] = True
        state.record_phase_payload(Phase.WORLD_UNLOCK, payload)
        self._checkpoint(state, resources)

    @staticmethod
    def _ensure_end_fight_readiness(client, state: StateManager) -> bool:
        """Provision and verify the shared dragon-fight admission kit."""
        if not combat_readiness.ensure_combat_readiness(client, state):
            return False
        from ...common.combat_ranged import ranged_loadout_ready
        from ...common.dragon_combat import (
            dragon_kit_provision_requirements,
            dragon_kit_ready,
        )

        requirements = dragon_kit_provision_requirements(client)
        if requirements is None:
            return False
        withdraw_required_from_catalog(
            client,
            requirements,
            state=state,
            max_containers=3,
            max_travel_distance=96.0,
            max_vertical_distance=32.0,
        )
        # Recompute after storage withdrawal. A catalog can satisfy the item
        # count with another near-broken stack; the second plan then requests
        # one additional, usable replacement instead of livelocking here.
        requirements = dragon_kit_provision_requirements(client)
        if requirements is None or (
            requirements
            and not ensure_supplies(client, requirements, timeout=180).success
        ):
            return False

        if not ranged_loadout_ready(client, minimum_arrows=32):
            return False
        if not dragon_kit_ready(client):
            print(
                "  End entry deferred: the exact durable armor, shield, "
                "weapon, bow, arrow, and food contract is not satisfied."
            )
            return False
        return True

    def _kill_dragon(
        self, client, state: StateManager, resources: ResourceManager
    ) -> bool:
        """Kill the Ender Dragon, attempting one-cycle strategy."""
        print("Fighting Ender Dragon...")
        if not fight_ender_dragon(client):
            return False
        snapshot = client.transport.dispatch("get_state", {})
        ensure_alive(client, snapshot)
        state.custom_data.setdefault("milestones", {})["dragon_defeated"] = True
        payload = state.get_phase_payload(Phase.WORLD_UNLOCK)
        payload["dragon_defeated"] = True
        world = self._strong_end_world(state, snapshot)
        position = self._position(snapshot)
        payload.pop("dragon_verified_world", None)
        if world and position and hypot(position[0], position[2]) < _CENTRAL_END_RADIUS:
            payload["dragon_verified_world"] = world
        state.record_phase_payload(Phase.WORLD_UNLOCK, payload)
        self._checkpoint(state, resources)
        return True

    @staticmethod
    def _strong_end_world(state: StateManager, snapshot: dict) -> str | None:
        if not isinstance(snapshot, dict) or snapshot.get("dimension") not in (
            "the_end", "minecraft:the_end",
        ):
            return None
        identity = expedition_identity(state, snapshot)
        return identity.stable_hash if identity else None

    @staticmethod
    def _coords(value) -> tuple[float, float, float] | None:
        if isinstance(value, dict):
            value = [value.get(axis) for axis in ("x", "y", "z")]
        if isinstance(value, (list, tuple)) and len(value) == 3 and all(
            type(axis) in (int, float) and isfinite(axis) for axis in value
        ):
            return tuple(value)
        return None

    @classmethod
    def _position(cls, snapshot) -> tuple[float, float, float] | None:
        if not isinstance(snapshot, dict):
            return None
        return cls._coords(snapshot.get("block_position", snapshot.get("position")))

    def _verify_outer_resume(self, client, state: StateManager, snapshot: dict) -> bool:
        """Continue outer-island work only when live landmarks corroborate both checkpoints."""
        position = self._position(snapshot)
        world = self._strong_end_world(state, snapshot)
        if not position or hypot(position[0], position[2]) < _OUTER_END_MIN_RADIUS or not world:
            return False
        payload = state.get_phase_payload(Phase.WORLD_UNLOCK)
        bound = getattr(state, "bound_world_identity", None)
        if (not bound or bound.strength != "strong" or bound.stable_hash != world
                or payload.get("dragon_defeated") is not True
                or world != payload.get("dragon_verified_world")
                or world != payload.get("outer_gateway_verified_world")):
            return False
        gateway = self._coords(state.custom_data.get("outer_end_gateway"))
        if not gateway or hypot(gateway[0], gateway[2]) < _OUTER_END_MIN_RADIUS:
            return False
        city = self._coords(state.custom_data.get("end_city"))
        if dist(position, gateway) <= 48:
            return self._live_outer_landmark(client, gateway, ["minecraft:end_gateway"], 16, 1)
        if city and dist(position, city) <= 48:
            return self._live_outer_landmark(
                client, city, ["minecraft:purpur_block", "minecraft:purpur_pillar"], 32, 20,
            )
        # Exploration can be interrupted between landmarks. Reacquire loaded
        # island terrain locally before allowing a short search. This does
        # not establish a city, a gateway position or a successful return.
        return (snapshot.get("is_on_ground") is True and dist(position, gateway) < 4096
                and self._live_outer_landmark(client, position, ["minecraft:end_stone"], 16, 20))

    def _live_outer_landmark(self, client, anchor, blocks, radius, minimum) -> bool:
        response = client.transport.dispatch(
            "find_blocks", {"blocks": blocks, "radius": 64, "limit": 256},
        )
        data = observed_data(response)
        found = data.get("found", []) if data else []
        if not isinstance(found, list):
            return False
        matching = set()
        for block in found:
            if isinstance(block, dict) and block.get("block") in blocks:
                coords = self._coords(block)
                if coords and dist(anchor, coords) <= radius:
                    matching.add(coords)
        return len(matching) >= minimum

    def _loot_end_city(
        self, client, state: StateManager, resources: ResourceManager, *, already_outer: bool = False,
    ) -> bool:
        """Find and loot an End City."""
        print("Searching for End City...")
        if not already_outer:
            departure = observed_data(client.transport.dispatch("get_state", {}))
            if not departure or departure.get("dimension") not in ("the_end", "minecraft:the_end"):
                return False
            ensure_alive(client, departure)
            position = self._position(departure)
            if not position or hypot(position[0], position[2]) >= _CENTRAL_END_RADIUS:
                return False
            if traverse_end_gateway(client) is None:
                return False
            arrival = observed_data(client.transport.dispatch("get_state", {}))
            if not arrival:
                return False
            ensure_alive(client, arrival)
            position = self._position(arrival)
            if (not position or hypot(position[0], position[2]) < _OUTER_END_MIN_RADIUS
                    or arrival.get("dimension") not in ("the_end", "minecraft:the_end")):
                return False
            arrival_coords = [int(value) for value in position]
            state.custom_data["outer_end_gateway"] = arrival_coords
            state.add_location(
                "end_gateway", *arrival_coords, dimension="the_end", tags=["outer_islands", "return"],
            )
            payload = state.get_phase_payload(Phase.WORLD_UNLOCK)
            payload.pop("outer_gateway_verified_world", None)
            arrival_world = self._strong_end_world(state, arrival)
            if arrival_world and arrival_world == payload.get("dragon_verified_world"):
                payload["outer_gateway_verified_world"] = arrival_world
            state.record_phase_payload(Phase.WORLD_UNLOCK, payload)
            self._checkpoint(state, resources)
        if already_outer:
            # Never reset the distance budget at every interrupted exploration.
            live = observed_data(client.transport.dispatch("get_state", {}))
            if not live:
                return False
            ensure_alive(client, live)
            position = self._position(live)
            gateway = self._coords(state.custom_data.get("outer_end_gateway"))
            world = self._strong_end_world(state, live)
            verified = state.get_phase_payload(Phase.WORLD_UNLOCK).get("outer_gateway_verified_world")
            if (not position or not gateway or hypot(position[0], position[2]) < _OUTER_END_MIN_RADIUS
                    or not world or world != verified):
                return False
            remaining = 4096 - hypot(position[0] - gateway[0], position[2] - gateway[2])
            if remaining <= 0:
                return False
            city = find_end_city(client, timeout=180, max_distance=min(remaining, 512))
            # A stale city return must not earn a milestone or start navigation.
            if not self._coords(city) or hypot(city[0] - gateway[0], city[2] - gateway[2]) > 4096:
                return False
            current = observed_data(client.transport.dispatch("get_state", {}))
            if not current or self._strong_end_world(state, current) != world:
                return False
            ensure_alive(client, current)
            here = self._position(current)
            if (not here or hypot(here[0], here[2]) < _OUTER_END_MIN_RADIUS
                    or not self._live_outer_landmark(
                        client, city, ["minecraft:purpur_block", "minecraft:purpur_pillar"], 32, 20,
                    )):
                return False
        else:
            city = find_end_city(client)
        if city is None:
            return False
        state.custom_data["end_city"] = list(city)
        state.add_location(
            "end_city", *city, dimension="the_end", tags=["purpur_verified"]
        )
        self._checkpoint(state, resources)
        return goto(client, *city, timeout=900, tolerance=24.0)

    def _acquire_shulkers(
        self, client, state: StateManager, resources: ResourceManager
    ) -> bool:
        """Kill shulkers and craft 5+ shulker boxes."""
        print("Acquiring shulker boxes...")
        if not acquire_shulker_boxes(client, target=5):
            return False
        self._checkpoint(state, resources)
        return True

    def _grab_elytra(
        self, client, state: StateManager, resources: ResourceManager
    ) -> bool:
        """Find and grab Elytra from End Ship."""
        print("Searching for Elytra...")
        if not acquire_elytra(client):
            return False
        self._checkpoint(state, resources)
        return True

    def _return_overworld(
        self, client, state: StateManager, resources: ResourceManager
    ) -> bool:
        """Return to Overworld via End gateway or portal."""
        print("Returning to Overworld...")
        snapshot = client.transport.dispatch("get_state", {})
        if "overworld" in str(snapshot.get("dimension", "")).lower():
            return True
        arrival = state.custom_data.get("outer_end_gateway")
        if not isinstance(arrival, (list, tuple)) or len(arrival) != 3:
            return False
        if not goto(client, *arrival, timeout=1200, tolerance=12.0):
            return False
        if traverse_end_gateway(client) is None:
            return False
        if not return_from_end(client):
            return False
        state.custom_data.setdefault("milestones", {})[
            "returned_from_end"
        ] = True
        self._checkpoint(state, resources)
        return True
