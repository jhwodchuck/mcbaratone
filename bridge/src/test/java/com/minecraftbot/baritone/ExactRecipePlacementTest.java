package com.minecraftbot.baritone;

import com.google.gson.JsonParser;
import java.util.Map;
import org.junit.jupiter.api.Test;
import static org.junit.jupiter.api.Assertions.*;

class ExactRecipePlacementTest {
    @Test void acceptsTranslatedShapeAndRejectsDifferentGeometry() {
        var sticks = JsonParser.parseString("""
                {"width": 1, "height": 2, "yield": 4,
                 "ingredients": [["minecraft:oak_planks"], ["minecraft:oak_planks"]]}
                """).getAsJsonObject();
        String plank = "minecraft:oak_planks";
        var match = ExactRecipePlacement.match(sticks, 4, Map.of(5, plank, 8, plank), 3);
        assertNotNull(match);
        assertTrue(match.matches(Map.of(1, plank, 4, plank)));
        assertFalse(match.matches(Map.of(1, plank, 2, plank)));
        assertFalse(match.matches(Map.of(1, plank, 4, "minecraft:birch_planks")));
        assertFalse(match.matches(Map.of(1, plank, 4, plank, 9, plank)));
    }

    @Test void rejectsVariantSubstitutionAndDifferentOutputCount() {
        var planks = JsonParser.parseString("""
                {"yield": 4, "ingredients": [["minecraft:oak_log", "minecraft:oak_wood"]]}
                """).getAsJsonObject();
        var request = Map.of(1, "minecraft:oak_log");
        assertNull(ExactRecipePlacement.match(planks, 4, request, 2));
        planks.getAsJsonArray("ingredients").get(0).getAsJsonArray().remove(1);
        assertNull(ExactRecipePlacement.match(planks, 2, request, 2));
        assertNotNull(ExactRecipePlacement.match(planks, 4, request, 2));
    }

    @Test void comparesExactShapelessIngredientQuantities() {
        var recipe = JsonParser.parseString("""
                {"yield": 1, "ingredients": [["minecraft:string"], ["minecraft:string"], ["minecraft:paper"]]}
                """).getAsJsonObject();
        String string = "minecraft:string";
        String paper = "minecraft:paper";
        var match = ExactRecipePlacement.match(recipe, 1, Map.of(1, paper, 2, string, 4, string), 2);
        assertNotNull(match);
        assertTrue(match.matches(Map.of(1, string, 2, paper, 3, string)));
        assertFalse(match.matches(Map.of(1, string, 2, paper, 3, paper)));
    }
}
