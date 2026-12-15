"""Resource Manager - Inventory monitoring and requirement tracking."""

from collections import Counter
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Tuple

from ..common.crafting_engine import RECIPES
from ..common.crafting_plan import plan
from ..common.tasks import TaskResult
from .state_manager import Phase


def _recipe_requirements(recipe: Dict) -> Dict:
    """Convert a shared crafting grid into per-craft ingredient quantities."""
    slots = [slot for slot in recipe["grid"] if slot]
    counts = Counter("#coals" if set(slot.split("|")) == {"minecraft:coal", "minecraft:charcoal"}
                     else slot for slot in slots)
    requirements = {"ingredients": list(counts.items()), "yield": recipe["output"]}
    if variants := recipe.get("variants"):
        requirements["variants"] = [_recipe_requirements(variant) for variant in variants]
    return requirements


@dataclass
class CraftingTask:
    """A queued crafting task."""
    item_id: str
    quantity: int
    priority: int = 0


class ResourceRequirementValidator:
    """
    Validates resource requirements against inventory with proper alternative checking.

    Provides correct implementation for requirement validation that handles:
    - Inventory filtering for missing items
    - Proper alternative resource checking (group totals, not individual items)
    - Crafting requirement validation
    """

    def __init__(self, recipes: Dict[str, Dict], equivalencies: Dict[str, List[str]]):
        """
        Initialize validator with recipes and equivalency groups.

        Args:
            recipes: Dict of item_id -> recipe data
            equivalencies: Dict of group_id -> list of equivalent item_ids
        """
        self.recipes = recipes
        self.equivalencies = equivalencies

    def _choices(self, selector):
        choices = []
        for item in selector.split("|"):
            choices.extend(self.equivalencies.get(item, ()) if item.startswith("#") else (item,))
        return tuple(dict.fromkeys(choices))

    def get_item_count(self, item_id: str, inventory: Dict[str, int]) -> int:
        """Count all carried items accepted by a requirement."""
        return sum(inventory.get(item, 0) for item in self._choices(item_id))

    def _grid_recipes(self):
        def grid_recipe(recipe):
            if "grid" in recipe:
                return recipe
            grid = []
            for selector, count in recipe.get("ingredients", ()):
                choices = "|".join(self._choices(selector))
                if not choices or type(count) is not int or not 1 <= count <= 9 - len(grid):
                    return None
                grid.extend([choices] * count)
            if not grid:
                return None
            return {"grid": grid + [None] * (9 - len(grid)), "output": recipe.get("yield", 1),
                    "variants": [converted for variant in recipe.get("variants", ())
                                 if (converted := grid_recipe(variant))]}

        return {item: converted for item, recipe in self.recipes.items()
                if (converted := grid_recipe(recipe))}

    def _can_plan(self, requirements, inventory, recipes):
        targets = Counter()
        for item, quantity in requirements.items():
            if quantity > 0:
                choices = self._choices(item)
                if not choices:
                    return False
                targets["|".join(choices)] += quantity
        try:
            plan(inventory, targets, recipes=recipes, diagnose_missing=False)
        except ValueError:
            return False
        return True

    def has_requirement(self, item_id: str, required_quantity: int, inventory: Dict[str, int], _visiting=None) -> bool:
        """Check a single absolute requirement against carried items and crafts."""
        return self.has_requirements({item_id: required_quantity}, inventory)

    def has_requirements(self, requirements: Dict[str, int], inventory: Dict[str, int]) -> bool:
        """Check a whole bill using one inventory allocation."""
        return self._can_plan(requirements, inventory, self._grid_recipes())

    def get_missing_requirements(self, requirements: Dict[str, int], inventory: Dict[str, int]) -> Dict[str, int]:
        """Report target shortfalls, preserving earlier requirements' allocations."""
        recipes = self._grid_recipes()
        if self._can_plan(requirements, inventory, recipes):
            return {}
        accepted = {}
        missing = {}
        for item, required in requirements.items():
            accepted[item] = required
            if self._can_plan(accepted, inventory, recipes):
                continue
            low, high = 0, required
            while high - low > 1:
                middle = (high + low) // 2
                accepted[item] = middle
                if self._can_plan(accepted, inventory, recipes):
                    low = middle
                else:
                    high = middle
            accepted[item] = low
            missing[item] = required - low
        return missing


class ResourceManager:
    """
    Manages inventory tracking and resource requirements.
    
    Provides:
    - Inventory aggregation from bridge
    - Per-phase requirement checking
    - Crafting queue management
    - Resource counting utilities
    """
    
    # Limit automatic requirement planning to historically supported items.
    DEFAULT_RECIPE_ITEMS = frozenset({
        "minecraft:acacia_planks",
        "minecraft:arrow",
        "minecraft:bed",
        "minecraft:birch_planks",
        "minecraft:black_bed",
        "minecraft:black_dye",
        "minecraft:black_wool",
        "minecraft:blaze_powder",
        "minecraft:blue_bed",
        "minecraft:blue_dye",
        "minecraft:blue_wool",
        "minecraft:bone_meal",
        "minecraft:bow",
        "minecraft:bread",
        "minecraft:bucket",
        "minecraft:chest",
        "minecraft:copper_axe",
        "minecraft:copper_boots",
        "minecraft:copper_chestplate",
        "minecraft:copper_helmet",
        "minecraft:copper_hoe",
        "minecraft:copper_leggings",
        "minecraft:copper_pickaxe",
        "minecraft:copper_shovel",
        "minecraft:copper_sword",
        "minecraft:crafting_table",
        "minecraft:dark_oak_planks",
        "minecraft:diamond_axe",
        "minecraft:diamond_boots",
        "minecraft:diamond_chestplate",
        "minecraft:diamond_helmet",
        "minecraft:diamond_hoe",
        "minecraft:diamond_leggings",
        "minecraft:diamond_pickaxe",
        "minecraft:diamond_shovel",
        "minecraft:diamond_sword",
        "minecraft:ender_eye",
        "minecraft:flint_and_steel",
        "minecraft:furnace",
        "minecraft:golden_apple",
        "minecraft:iron_axe",
        "minecraft:iron_boots",
        "minecraft:iron_chestplate",
        "minecraft:iron_helmet",
        "minecraft:iron_hoe",
        "minecraft:iron_leggings",
        "minecraft:iron_pickaxe",
        "minecraft:iron_shovel",
        "minecraft:iron_sword",
        "minecraft:jungle_planks",
        "minecraft:oak_planks",
        "minecraft:red_bed",
        "minecraft:red_dye",
        "minecraft:red_wool",
        "minecraft:shield",
        "minecraft:spruce_planks",
        "minecraft:stick",
        "minecraft:stone_axe",
        "minecraft:stone_hoe",
        "minecraft:stone_pickaxe",
        "minecraft:stone_shovel",
        "minecraft:stone_sword",
        "minecraft:sugar",
        "minecraft:torch",
        "minecraft:white_bed",
        "minecraft:white_dye",
        "minecraft:wooden_axe",
        "minecraft:wooden_hoe",
        "minecraft:wooden_pickaxe",
        "minecraft:wooden_shovel",
        "minecraft:wooden_sword",
        "minecraft:yellow_bed",
        "minecraft:yellow_dye",
        "minecraft:yellow_wool",
    })

    DEFAULT_RECIPES: Dict[str, Dict[str, Any]] = {
        item: _recipe_requirements(RECIPES[item])
        for item in DEFAULT_RECIPE_ITEMS
        if item in RECIPES
    }
    DEFAULT_RECIPES.update({
        item: _recipe_requirements(recipe)
        for item, recipe in RECIPES.items()
        if item.endswith("_slab") or item == "minecraft:composter"
    })

    # Phase requirements (item_id -> minimum count)
    PHASE_REQUIREMENTS: Dict[Phase, Dict[str, int]] = {
        Phase.BRIDGE_CHECK: {},
        Phase.SPAWN_BOOTSTRAP: {},
        Phase.INITIAL_GATHERING: {},
        Phase.BASE_CONSTRUCTION: {},
        Phase.BOOT_SEQUENCE: {
            "minecraft:oak_log": 20,
            "minecraft:stone_pickaxe": 1,
            "minecraft:white_bed": 1,
            "minecraft:furnace": 1,
            "minecraft:crafting_table": 1,
            "minecraft:chest": 2,
        },
        Phase.FOOD_AND_IRON: {
            "minecraft:iron_ingot": 64,
            "minecraft:iron_pickaxe": 1,
            "minecraft:iron_sword": 1,
            "minecraft:iron_helmet": 1,
            "minecraft:iron_chestplate": 1,
            "minecraft:iron_leggings": 1,
            "minecraft:iron_boots": 1,
        },
        Phase.ENCHANTING_PIPELINE: {
            "minecraft:diamond": 5,
            "minecraft:leather": 45,
            "minecraft:sugar_cane": 45,
            "minecraft:enchanting_table": 1,
            "minecraft:bookshelf": 15,
        },
        Phase.NETHER_AND_BLAZE: {
            "minecraft:blaze_rod": 6,
            "minecraft:obsidian": 10,  # ten-block frame; corners unchecked
            "minecraft:flint_and_steel": 1,
        },
        Phase.VILLAGER_INFRA: {
            "minecraft:bread": 6,
        },
        Phase.XP_ENGINE: {
            "minecraft:iron_sword": 1,
        },
        # These objectives are world-state/component verified.  An iron count
        # cannot prove a farm and a generic enchanted-book count cannot prove
        # Mending (or any other specific enchantment), so inventory must never
        # short-circuit their handlers or PhaseVerifier checks.
        Phase.IRON_FARM: {},
        Phase.TOOL_PERFECTION: {},
        Phase.WORLD_UNLOCK: {
            "minecraft:shulker_box": 5,
            "minecraft:ender_eye": 12,
        },
        Phase.MEGABASE_INIT: {
            "minecraft:beacon": 1,
        },
        Phase.COMPLETE: {},
    }
    
    def __init__(self, client):
        """
        Initialize resource manager.

        Args:
            client: Baritone client instance
        """
        self.client = client
        self.cached_inventory: Dict[str, int] = {}
        self.crafting_queue: List[CraftingTask] = []
        self.recipes = self.DEFAULT_RECIPES.copy()
        # Create validator for requirement checking
        self.validator = ResourceRequirementValidator(self.recipes, self.EQUIVALENCIES)

        # Resource locking
        self.reserved_resources: Dict[str, int] = {}
        self.active_requests: List[Dict] = []  # List of {item: str, amount: int, priority: int}

        # Efficiency Tracking
        self.stats = {
            "gathered": {},
            "start_time": {},
            "rates": {}
        }

        # Advanced Resource Allocation - Phase 3 Extensions
        self.advanced_allocator = None
        self._enable_advanced_allocation = False

    # Material Equivalencies
    EQUIVALENCIES = {
        "#logs": [
            "minecraft:oak_log", "minecraft:birch_log", "minecraft:spruce_log",
            "minecraft:jungle_log", "minecraft:acacia_log", "minecraft:dark_oak_log",
            "minecraft:crimson_stem", "minecraft:warped_stem"
        ],
        "#planks": [
            "minecraft:oak_planks", "minecraft:birch_planks", "minecraft:spruce_planks",
            "minecraft:jungle_planks", "minecraft:acacia_planks", "minecraft:dark_oak_planks",
            "minecraft:crimson_planks", "minecraft:warped_planks"
        ],
        "#stone_tool_material": ["minecraft:cobblestone", "minecraft:blackstone"],
        "#coals": ["minecraft:coal", "minecraft:charcoal"],
        "#wool": [
            "minecraft:white_wool", "minecraft:red_wool", "minecraft:yellow_wool",
            "minecraft:blue_wool", "minecraft:black_wool"
        ],
    }

    def initialize_recipes(self) -> None:
        """Merge identified live outputs, preferring the canonical recipe."""
        try:
            data = self.client.transport.dispatch("get_recipes", {"limit": 2000}, timeout=5.0)
            for row in data.get("recipes", []):
                if "crafting" not in row.get("type", ""):
                    continue
                # The bridge's id is the resolved result item ID.
                output = row.get("output_item") or row.get("id")
                if not isinstance(output, str) or ":" not in output:
                    continue
                if output in RECIPES:
                    self.recipes[output] = _recipe_requirements(RECIPES[output])
                    continue
                slots = row.get("ingredients", [])
                if not slots or any(not isinstance(slot, list) for slot in slots):
                    continue
                selectors = ["|".join(sorted(set(slot))) for slot in slots if slot
                             and all(isinstance(item, str) for item in slot)]
                if selectors and len(selectors) == sum(bool(slot) for slot in slots):
                    recipe = {"ingredients": list(Counter(selectors).items()),
                              "yield": max(1, int(row.get("yield", 1)))}
                    if output not in self.recipes:
                        self.recipes[output] = recipe
                    else:
                        primary = self.recipes[output]
                        if recipe != {key: primary[key] for key in ("ingredients", "yield")}:
                            variants = primary.setdefault("variants", [])
                            if recipe not in variants:
                                variants.append(recipe)
        except Exception as exc:
            print(f"Could not fetch crafting recipes: {exc}")


    def request_resources(self, item_id: str, quantity: int, priority: int = 10) -> None:
        """
        Register a dynamic resource request.
        
        Args:
            item_id: Item needed
            quantity: Amount needed
            priority: Importance (higher = more urgent)
        """
        self.active_requests.append({
            "item": item_id,
            "quantity": quantity,
            "priority": priority
        })
        self.active_requests.sort(key=lambda x: -x["priority"])

    def reserve_resource(self, item_id: str, quantity: int) -> bool:
        """
        Attempt to reserve a resource for exclusive use.
        
        Returns:
            True if sufficient unreserved resources exist.
        """
        current_total = self.get_item_count(item_id)
        current_reserved = self.reserved_resources.get(item_id, 0)
        
        available = current_total - current_reserved
        if available >= quantity:
            self.reserved_resources[item_id] = current_reserved + quantity
            return True
        return False

    def release_resource(self, item_id: str, quantity: int) -> None:
        """Release reserved resources."""
        if item_id in self.reserved_resources:
            self.reserved_resources[item_id] = max(0, self.reserved_resources[item_id] - quantity)
    
    def refresh_inventory(self) -> Dict[str, int]:
        """Refresh item totals and measure free pack slots before aggregation."""
        from ..inventory_evidence import observed_free_slots

        # Never reuse slot capacity after falling back to cached item counts.
        self.observed_free_slots = None
        import time
        start_time = time.time()
        try:
            # Inventory requests should be immediate: if the bridge does not respond
            # promptly, return the last cached inventory rather than retrying.
            data = self.client.transport.dispatch("get_inventory", {}, timeout=0.2)
            elapsed = time.time() - start_time
            print(f"DEBUG: refresh_inventory took {elapsed:.2f}s")
        except Exception as e:
            elapsed = time.time() - start_time
            print(f"Failed to refresh inventory after {elapsed:.2f}s: {e}")
            return self.cached_inventory

        counts: Dict[str, int] = {}
        self.observed_free_slots = observed_free_slots(data)
        for section in ["inventory", "armor", "offhand"]:
            for item in data.get(section, []):
                item_id = item.get("id", "")
                count = item.get("count", 0)
                if item_id and count > 0:
                    counts[item_id] = counts.get(item_id, 0) + count
        self.cached_inventory = counts
        if observer := getattr(self, "inventory_observer", None):
            observer(counts)
        self._update_efficiency_stats(counts)
        return counts
        
    def _update_efficiency_stats(self, current_inventory: Dict[str, int]):
        """Update efficiency tracking metrics."""
        import time
        now = time.time()
        
        for item, count in current_inventory.items():
            if item not in self.stats["start_time"]:
                self.stats["start_time"][item] = now
            
            # Simple rate tracking (items per minute since tracking started)
            start = self.stats["start_time"][item]
            duration = (now - start) / 60.0
            if duration > 0.1:
                self.stats["rates"][item] = count / duration
    
    def get_item_count(self, item_id: str, include_reserved: bool = True) -> int:
        """
        Get count of specific item or item group (starting with #).

        Args:
            item_id: Minecraft item ID or Group ID (e.g., "#logs")

        Returns:
            Count of item in inventory
        """
        if item_id.startswith("#"):
            # Sum all items in the group
            group = self.EQUIVALENCIES.get(item_id, [])
            total = 0
            for specific_item in group:
                count = self.cached_inventory.get(specific_item, 0)
                total += count
            return total

        return self.cached_inventory.get(item_id, 0)
    
    def get_inventory_snapshot(self) -> Dict[str, int]:
        """
        Get a snapshot of current inventory for CoordinationHub integration.
        
        Returns:
            Copy of cached_inventory dict.
        """
        return dict(self.cached_inventory)

    def can_satisfy_requirement(self, item_id: str, required_quantity: int) -> bool:
        """
        Check if a requirement can be satisfied either directly from inventory
        or through crafting from available materials.

        Args:
            item_id: Item required
            required_quantity: Minimum quantity needed

        Returns:
            True if requirement can be satisfied
        """
        # Ensure inventory is fresh before checking
        self.refresh_inventory()
        return self.validator.has_requirement(item_id, required_quantity, self.cached_inventory)

    def has_items(self, requirements: Dict[str, int]) -> bool:
        """
        Check if inventory has all required items.

        Args:
            requirements: Dict of item_id -> minimum count

        Returns:
            True if all requirements met
        """
        self.refresh_inventory()
        return self.validator.has_requirements(requirements, self.cached_inventory)
    
    def check_phase_requirements(self, phase: Phase) -> Dict[str, int]:
        """
        Check what's missing for a phase.

        Args:
            phase: Phase to check requirements for

        Returns:
            Dict of missing item_id -> shortfall count
        """
        self.refresh_inventory()  # Always verify inventory before assuming requirements are met
        requirements = self.PHASE_REQUIREMENTS.get(phase, {})
        return self.validator.get_missing_requirements(requirements, self.cached_inventory)
    
    def get_phase_requirements(self, phase: Phase) -> Dict[str, int]:
        """Return a copy of the requirements for a phase."""
        return dict(self.PHASE_REQUIREMENTS.get(phase, {}))

    def phase_ready_result(self, phase: Phase, message: str) -> Optional[TaskResult]:
        """
        If the phase already satisfies its requirements, return a TaskResult describing the skip.
        Otherwise, return None so the handler can continue work.
        """
        requirements = self.PHASE_REQUIREMENTS.get(phase, {})
        if not requirements:
            return None

        self.refresh_inventory()
        if self.is_phase_ready(phase):
            return TaskResult.ok(
                message,
                inventory=self.get_summary()["inventory"],
                skipped=True,
            )
        return None
    
    def is_phase_ready(self, phase: Phase) -> bool:
        """Check if all requirements for a phase are met."""
        return len(self.check_phase_requirements(phase)) == 0
    
    def queue_crafting(self, item_id: str, quantity: int, priority: int = 0) -> None:
        """
        Add item to crafting queue.
        
        Args:
            item_id: Item to craft
            quantity: Number to craft
            priority: Higher priority = craft first
        """
        task = CraftingTask(item_id, quantity, priority)
        self.crafting_queue.append(task)
        self.crafting_queue.sort(key=lambda t: -t.priority)
    
    def get_next_crafting_task(self) -> Optional[CraftingTask]:
        """Get next item to craft from queue."""
        if self.crafting_queue:
            return self.crafting_queue.pop(0)
        return None
    
    def clear_crafting_queue(self) -> None:
        """Clear all queued crafting tasks."""
        self.crafting_queue.clear()
    
    def get_summary(self) -> Dict[str, Any]:
        """Get summary of current resources."""
        return {
            "total_items": sum(self.cached_inventory.values()),
            "unique_items": len(self.cached_inventory),
            "queued_crafts": len(self.crafting_queue),
            "inventory": dict(self.cached_inventory),
        }
    
    def find_item_slot(self, item_id: str) -> Optional[int]:
        """
        Find slot containing specified item.
        
        Returns:
            Slot index or None if not found
        """
        try:
            data = self.client.transport.dispatch("get_inventory", {}, timeout=0.2)
            
            for item in data.get("inventory", []):
                if item.get("id") == item_id and item.get("count", 0) > 0:
                    return item.get("slot")
            
            return None
            
        except Exception:
            return None

    def ensure_phase_supplies(self, client, phase: Phase) -> TaskResult:
        """Validate phase requirements and trigger mission macros if needed."""
        from ..common.resources import ensure_supplies  # Import here to avoid circular dependency
        requirements = self.PHASE_REQUIREMENTS.get(phase, {})
        if not requirements:
            return TaskResult.ok("No requirements for this phase")
        return ensure_supplies(client, requirements)

    # Advanced Resource Allocation - Phase 3 Extensions

    def enable_advanced_allocation(self, enable: bool = True):
        """
        Enable or disable advanced resource allocation features.

        Args:
            enable: Whether to enable advanced allocation
        """
        if enable and self.advanced_allocator is None:
            from .resource_allocator import ResourceAllocator
            self.advanced_allocator = ResourceAllocator(self)
        self._enable_advanced_allocation = enable

    def request_advanced_allocation(
        self,
        resource_id: str,
        quantity: int,
        mission_id: str,
        priority: int = 0,
        duration_estimate: Optional[int] = None,
        flexible_quantity: bool = False,
        alternatives: Optional[List[str]] = None
    ) -> Tuple[bool, Optional[dict], List[dict]]:
        """
        Request resource allocation using advanced allocation system.

        Args:
            resource_id: Resource to allocate
            quantity: Quantity needed
            mission_id: Requesting mission ID
            priority: Allocation priority
            duration_estimate: Estimated usage duration in seconds
            flexible_quantity: Can allocate less than requested
            alternatives: Alternative resources if primary unavailable

        Returns:
            Tuple of (success, grant_info, conflicts)
        """
        if not self._enable_advanced_allocation or self.advanced_allocator is None:
            # Fallback to basic allocation
            return self._basic_allocation_fallback(resource_id, quantity, mission_id)

        from ..models.models import AllocationRequest, AllocationMode

        request = AllocationRequest(
            mission_id=mission_id,
            resource_id=resource_id,
            quantity=quantity,
            priority=priority,
            duration_estimate=duration_estimate,
            flexible_quantity=flexible_quantity,
            alternatives=alternatives or []
        )

        success, grant, conflicts = self.advanced_allocator.request_allocation(request)

        # Convert to dict format for backward compatibility
        grant_info = None
        if grant:
            grant_info = {
                'allocation_id': grant.allocation_id,
                'granted_quantity': grant.granted_quantity,
                'expires_at': grant.expires_at.isoformat() if grant.expires_at else None
            }

        conflict_info = []
        for conflict in conflicts:
            conflict_info.append({
                'conflict_id': conflict.conflict_id,
                'resource_id': conflict.resource_id,
                'required_quantity': conflict.requested_quantity,
                'available_quantity': conflict.available_quantity,
                'blocking_missions': conflict.blocking_missions,
                'resolution_candidates': [c.value for c in conflict.resolution_candidates]
            })

        return success, grant_info, conflict_info

    def create_resource_reservation(
        self,
        resource_id: str,
        quantity: int,
        mission_id: str,
        priority: int = 0
    ) -> Optional[dict]:
        """
        Create a resource reservation for future use.

        Args:
            resource_id: Resource to reserve
            quantity: Quantity to reserve
            mission_id: Reserving mission ID
            priority: Reservation priority

        Returns:
            Reservation info dict if successful, None otherwise
        """
        if not self._enable_advanced_allocation or self.advanced_allocator is None:
            return None

        from ..models.models import AllocationRequest

        request = AllocationRequest(
            mission_id=mission_id,
            resource_id=resource_id,
            quantity=quantity,
            priority=priority
        )

        reservation = self.advanced_allocator.create_reservation(request)
        if reservation:
            return {
                'reservation_id': reservation.reservation_id,
                'expires_at': reservation.expires_at.isoformat(),
                'quantity': reservation.quantity
            }
        return None

    def release_advanced_allocation(self, allocation_id: str) -> bool:
        """
        Release an advanced allocation.

        Args:
            allocation_id: Allocation to release

        Returns:
            True if allocation was released
        """
        if self._enable_advanced_allocation and self.advanced_allocator:
            return self.advanced_allocator.release_allocation(allocation_id)
        return False

    def get_resource_forecast(
        self,
        resource_id: str,
        horizon_minutes: int = 60
    ) -> Optional[dict]:
        """
        Get resource usage forecast.

        Args:
            resource_id: Resource to forecast
            horizon_minutes: Forecast horizon

        Returns:
            Forecast info dict if available
        """
        if not self._enable_advanced_allocation or self.advanced_allocator is None:
            return None

        forecast = self.advanced_allocator.get_resource_forecast(resource_id, horizon_minutes)
        if forecast:
            return {
                'predicted_demand': forecast.predicted_demand,
                'predicted_supply': forecast.predicted_supply,
                'confidence_level': forecast.confidence_level,
                'influencing_factors': forecast.influencing_factors,
                'timestamp': forecast.timestamp.isoformat()
            }
        return None

    def update_allocation_usage(self, allocation_id: str, usage_delta: int):
        """
        Update usage tracking for an allocation.

        Args:
            allocation_id: Allocation to update
            usage_delta: Change in usage (positive for consumption)
        """
        if self._enable_advanced_allocation and self.advanced_allocator:
            self.advanced_allocator.update_allocation_usage(allocation_id, usage_delta)

    def get_allocation_analytics(self) -> Dict[str, Any]:
        """
        Get comprehensive allocation analytics.

        Returns:
            Analytics data including usage patterns and forecasts
        """
        analytics = {
            'advanced_allocation_enabled': self._enable_advanced_allocation,
            'forecasts': {},
            'usage_patterns': {},
            'active_allocations': 0,
            'reservations': 0
        }

        if self._enable_advanced_allocation and self.advanced_allocator:
            state = self.advanced_allocator.get_allocation_state()
            analytics.update({
                'active_allocations': len(state.active_allocations),
                'reservations': len(state.reservations),
                'usage_patterns': {
                    res_id: {
                        'peak_usage': anal.peak_usage,
                        'average_usage': anal.average_usage,
                        'access_frequency': anal.access_frequency
                    }
                    for res_id, anal in state.analytics.items()
                },
                'forecasts': {
                    res_id: [
                        {
                            'predicted_demand': f.predicted_demand,
                            'confidence': f.confidence_level,
                            'factors': f.influencing_factors
                        }
                        for f in forecasts[-1:]  # Most recent forecast
                    ]
                    for res_id, forecasts in state.forecasts.items()
                    if forecasts
                }
            })

        return analytics

    def _basic_allocation_fallback(
        self,
        resource_id: str,
        quantity: int,
        mission_id: str
    ) -> Tuple[bool, Optional[dict], List[dict]]:
        """
        Fallback allocation using basic resource manager methods.

        Args:
            resource_id: Resource to allocate
            quantity: Quantity needed
            mission_id: Requesting mission

        Returns:
            Basic allocation result
        """
        available = self.get_item_count(resource_id)
        if available >= quantity:
            # Reserve the resource using existing methods
            success = self.reserve_resource(resource_id, quantity)
            if success:
                grant_info = {
                    'allocation_id': f"basic_{mission_id}_{resource_id}",
                    'granted_quantity': quantity,
                    'expires_at': None
                }
                return True, grant_info, []
            else:
                return False, None, [{
                    'conflict_id': 'basic_conflict',
                    'resource_id': resource_id,
                    'required_quantity': quantity,
                    'available_quantity': available,
                    'blocking_missions': ['unknown'],
                    'resolution_candidates': ['mission_delay']
                }]
        else:
            return False, None, [{
                'conflict_id': 'insufficient_resources',
                'resource_id': resource_id,
                'required_quantity': quantity,
                'available_quantity': available,
                'blocking_missions': [],
                'resolution_candidates': ['mission_delay', 'resource_gathering']
            }]
