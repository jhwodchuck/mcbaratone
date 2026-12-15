package com.minecraftbot.baritone;

import java.util.ArrayList;
import java.util.HashMap;
import java.util.HashSet;
import org.junit.jupiter.api.Test;
import static org.junit.jupiter.api.Assertions.*;

class AdvancedCraftCommandHandlerTest {
    @Test void commandName() {
        assertEquals("craft_advanced", new AdvancedCraftCommandHandler().getCommandName());
    }

    @Test void plansIntermediateItemsBeforeTarget() {
        var stock = new HashMap<String, Integer>();
        stock.put("minecraft:oak_log", 2);
        var steps = new ArrayList<AdvancedCraftCommandHandler.Step>();
        AdvancedCraftCommandHandler.plan("minecraft:wooden_pickaxe", 1, stock, steps, new HashSet<>());
        assertEquals("minecraft:wooden_pickaxe", steps.getLast().item());
        assertTrue(steps.stream().anyMatch(s -> s.item().equals("minecraft:oak_planks")));
        assertTrue(steps.stream().anyMatch(s -> s.item().equals("minecraft:stick")));
        assertTrue(stock.values().stream().allMatch(n -> n >= 0));
    }

    @Test void plansUsingAvailableBirchPlanks() {
        var stock = new HashMap<String, Integer>();
        stock.put("minecraft:birch_planks", 9);
        var steps = new ArrayList<AdvancedCraftCommandHandler.Step>();
        AdvancedCraftCommandHandler.plan("minecraft:composter", 1, stock, steps, new HashSet<>());
        assertEquals("minecraft:composter", steps.getLast().item());
        assertTrue(steps.stream().anyMatch(s -> s.item().equals("minecraft:birch_slab")));
        assertTrue(stock.values().stream().allMatch(n -> n >= 0));
    }

    @Test void missingIngredientsLeaveStockUnchanged() {
        var stock = new HashMap<String, Integer>();
        stock.put("minecraft:oak_log", 1);
        var steps = new ArrayList<AdvancedCraftCommandHandler.Step>();
        assertThrows(IllegalArgumentException.class, () ->
                AdvancedCraftCommandHandler.plan("minecraft:diamond_pickaxe", 1, stock, steps, new HashSet<>()));
        assertEquals(1, stock.get("minecraft:oak_log"));
        assertTrue(steps.isEmpty());
    }
}
