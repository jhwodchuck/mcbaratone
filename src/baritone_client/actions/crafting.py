"""
Crafting action implementation.
"""

from baritone_client.actions.base import BaseAction
from baritone_client.actions.inventory import InventoryAction
from baritone_client.actions.movement import MovementAction
from baritone_client.common import harness_ops, inventory
from baritone_client.common.furnace_recovery import SMELTING_INPUTS
from baritone_client.common.utility_blocks import inspect_block
from baritone_client.core.interfaces import ActionContext, ActionResult


class CraftingAction(BaseAction):
    """Handles crafting and smelting operations."""

    def __init__(self):
        self.inventory = InventoryAction()
        self.movement = MovementAction()

    def execute(self, context: ActionContext) -> ActionResult:
        return ActionResult.fail("CraftingAction requires a specific method call")

    def craft(self, context: ActionContext, item_id: str, count: int = 1) -> bool:
        """Craft additional items through the shared verified inventory path."""
        return inventory.craft(context.client, item_id, count)

    def place_block(self, context: ActionContext, x: int, y: int, z: int, item_id: str) -> bool:
        """Place a block at specified coordinates."""
        if not self.inventory.select_item(context, item_id):
            return False
            
        try:
            response = self.run_command(context, "place_block", {
                "x": x, "y": y, "z": z,
                "block": item_id
            })
            return response.get("status") == "ok"
        except Exception:
            return False

    def _open_crafting_table(self, context: ActionContext, x: int, y: int, z: int) -> bool:
        """Open only a verified table at the requested position."""
        return harness_ops.ensure_crafting_table_open(context.client, table_pos=(x, y, z))

    def ensure_crafting_table(self, context: ActionContext) -> bool:
        """Share production discovery, placement and player-grid bootstrap."""
        return inventory._open_manual_crafting_table(context.client)

    def craft_with_table(self, context: ActionContext, item_id: str, count: int = 1) -> bool:
        """Craft an item requiring a table."""
        if not self.ensure_crafting_table(context):
            return False
            
        return self.craft(context, item_id, count)

    def smelt(self, context: ActionContext, item_id: str, count: int = 1, *,
              output_id: str | None = None, fuel_id: str = "minecraft:coal") -> bool:
        """Collect additional smelted output from a nearby furnace."""
        if type(count) is not int or count < 1 or not isinstance(item_id, str):
            return False
        item_id = item_id if ":" in item_id else "minecraft:" + item_id
        if output_id is None:
            output_id = next((result for result, raw in SMELTING_INPUTS.items() if item_id in {
                raw,
                raw.replace(":raw_", ":") + "_ore",
                raw.replace(":raw_", ":deepslate_") + "_ore",
            }), None)
        if not output_id:
            return False
        furnace_pos = self.movement.find_nearby_block(context, ["minecraft:furnace"], radius=4)
        if furnace_pos is None:
            return False
        block = inspect_block(context.client, *furnace_pos)
        if block is None or block.get("id") != "minecraft:furnace":
            return False
        return harness_ops.smelt_in_furnace(context.client, furnace_pos, item_id, fuel_id,
                                            output_id, output_count=count)
