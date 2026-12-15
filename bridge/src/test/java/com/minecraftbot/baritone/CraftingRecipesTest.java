package com.minecraftbot.baritone;

import com.google.gson.JsonObject;
import java.util.List;
import java.util.Map;
import org.junit.jupiter.api.Test;
import static org.junit.jupiter.api.Assertions.assertArrayEquals;
import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertFalse;
import static org.junit.jupiter.api.Assertions.assertNotNull;
import static org.junit.jupiter.api.Assertions.assertNull;
import static org.junit.jupiter.api.Assertions.assertTrue;

class CraftingRecipesTest {

    @Test
    void bundledRecipesKeepTheCorrectOutputAndIngredients() {
        var planks = CraftingRecipes.get("birch_planks");
        assertNotNull(planks.select(Map.of("minecraft:stripped_birch_log", 1), false));
        assertNull(planks.select(Map.of("minecraft:oak_log", 1), true));

        var slabs = CraftingRecipes.get("birch_slab");
        var inventory = Map.of("minecraft:birch_planks", 3);
        assertNull(slabs.select(inventory, false));
        var variant = slabs.select(inventory, true).variant();
        assertEquals(6, variant.output());
        assertEquals(2, variant.craftsFor(7));
    }

    @Test
    void variantsCarryTheirOwnCounts() {
        var sticks = CraftingRecipes.get("stick");
        assertEquals(4, sticks.select(Map.of("minecraft:oak_planks", 2), false).variant().output());
        assertEquals(1, sticks.select(Map.of("minecraft:bamboo", 2), false).variant().output());
        assertNull(sticks.select(Map.of("minecraft:oak_planks", 1, "minecraft:bamboo", 1), false));
    }

    @Test
    void allocationCanReassignAUnitButCannotCountItTwice() {
        var variant = new CraftingRecipes.Variant(1, List.of(
                List.of("minecraft:oak_planks", "minecraft:birch_planks"),
                List.of("minecraft:oak_planks"),
                List.of(),
                List.of()));
        assertArrayEquals(new String[] {"minecraft:birch_planks", "minecraft:oak_planks", null, null},
                variant.allocate(Map.of("minecraft:oak_planks", 1, "minecraft:birch_planks", 1)));
        assertNull(variant.allocate(Map.of("minecraft:oak_planks", 1)));
    }

    @Test
    void inventoryRecipesRetainTheirShapeOnATable() {
        assertEquals(1, CraftingRecipes.menuSlot(0, 2, 3));
        assertEquals(2, CraftingRecipes.menuSlot(1, 2, 3));
        assertEquals(4, CraftingRecipes.menuSlot(2, 2, 3));
        assertEquals(5, CraftingRecipes.menuSlot(3, 2, 3));
    }

    @Test
    void optimizationAccountsForCharcoalAndWholeOutputBatches() {
        var torch = CraftingRecipes.get("torch");
        assertEquals(new AutoCraftCommandHandler.CraftingCost(8, 4),
                AutoCraftCommandHandler.directCost(torch, 5,
                        Map.of("minecraft:charcoal", 2, "minecraft:stick", 2)));
        assertNull(AutoCraftCommandHandler.directCost(torch, 5,
                Map.of("minecraft:charcoal", 1, "minecraft:stick", 2)));
    }

    @Test
    void optimizationLeavesIntermediateRecipesToPython() {
        var result = AutoCraftCommandHandler.estimateDirectCraft(
                "minecraft:wooden_pickaxe", 1, Map.of("minecraft:oak_log", 2));
        assertTrue(result.isSuccess());
        assertFalse(result.getData().get("optimized").getAsBoolean());
        assertTrue(result.getData().get("needs_python_plan").getAsBoolean());
    }

    @Test
    void queueValidatesAndNormalizesCatalogItems() {
        var handler = new AutoCraftCommandHandler();
        JsonObject params = new JsonObject();
        params.addProperty("action", "queue");
        params.addProperty("item", "nonexistent_item");
        assertFalse(handler.execute(params, null, null, null).join().isSuccess());

        params.addProperty("item", "birch_slab");
        var accepted = handler.execute(params, null, null, null).join();
        assertTrue(accepted.isSuccess());
        assertEquals("minecraft:birch_slab", accepted.getData().get("item").getAsString());
        assertEquals(1, accepted.getData().get("queue_size").getAsInt());
    }
}
