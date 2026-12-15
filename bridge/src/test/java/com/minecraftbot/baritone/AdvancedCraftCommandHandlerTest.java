package com.minecraftbot.baritone;

import com.google.gson.JsonObject;
import org.junit.jupiter.api.Test;
import static org.junit.jupiter.api.Assertions.*;

class AdvancedCraftCommandHandlerTest {
    @Test void commandName() {
        assertEquals("craft_advanced", new AdvancedCraftCommandHandler().getCommandName());
    }

    @Test void acceptsOnlyBoundedDirectRequests() {
        var planks = CraftingRecipes.get("oak_planks");
        assertNull(AdvancedCraftCommandHandler.validate("oak_planks", 12, planks));
        assertTrue(AdvancedCraftCommandHandler.validate("oak_planks", 13, planks).contains("batch limit"));
        assertTrue(AdvancedCraftCommandHandler.validate("oak_planks", 0, planks).contains("positive quantity"));
        assertTrue(AdvancedCraftCommandHandler.validate("missing", 1, null).contains("Unknown recipe"));
    }

    @Test void preservesPartialCraftEvidence() {
        var data = new JsonObject();
        data.addProperty("crafted", true);
        data.addProperty("count", 4);
        data.addProperty("retry_safe", false);
        data.addProperty("error", "Missing ingredients");
        CommandResult partial = AdvancedCraftCommandHandler.summarize(CommandResult.success(data), 5);

        assertFalse(partial.isSuccess());
        assertEquals("Missing ingredients", partial.getErrorMessage());
        assertEquals(4, partial.getData().get("count").getAsInt());
        assertEquals(0, partial.getData().get("steps_completed").getAsInt());
        assertFalse(partial.getData().get("retry_safe").getAsBoolean());
    }

    @Test void countsVerifiedDirectCraftAsOneStep() {
        var data = new JsonObject();
        data.addProperty("crafted", true);
        data.addProperty("count", 8);
        CommandResult complete = AdvancedCraftCommandHandler.summarize(CommandResult.success(data), 5);

        assertTrue(complete.isSuccess());
        assertEquals(1, complete.getData().get("steps_completed").getAsInt());
        assertEquals(1, complete.getData().get("total_steps").getAsInt());
        assertEquals(8, complete.getData().get("count").getAsInt());
    }

    @Test void acceptsAnEfficientVariantAndSelectsItWhenNeeded() {
        var basic = new CraftingRecipes.Variant(1, java.util.List.of(
                java.util.List.of("minecraft:oak_log"), java.util.List.of(),
                java.util.List.of(), java.util.List.of()));
        var efficient = new CraftingRecipes.Variant(4, basic.grid());
        var recipe = new CraftingRecipes.Recipe("minecraft:oak_planks", java.util.List.of(basic, efficient));

        assertNull(AdvancedCraftCommandHandler.validate("oak_planks", 12, recipe));
        var stock = java.util.Map.of("minecraft:oak_log", 3);
        assertEquals(efficient, recipe.select(stock, false, 4).variant());
    }
}
