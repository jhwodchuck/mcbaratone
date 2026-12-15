package com.minecraftbot.baritone;

import com.google.gson.JsonObject;
import java.util.HashMap;
import java.util.Map;

/** Compare an unlocked display with the caller's concrete ingredient allocation. */
record ExactRecipePlacement(boolean shaped, Map<Integer, String> grid, int menuWidth) {
    static ExactRecipePlacement match(JsonObject display, int yield, Map<Integer, String> requested, int menuWidth) {
        if (display.get("yield").getAsInt() != yield || requested.isEmpty()) return null;
        var inputs = display.getAsJsonArray("ingredients");
        boolean shaped = display.has("width");
        int width = shaped ? display.get("width").getAsInt() : menuWidth;
        int height = shaped ? display.get("height").getAsInt() : menuWidth;
        if (width < 1 || width > menuWidth || height < 1 || height > menuWidth
                || inputs.size() > width * height || (shaped && inputs.size() != width * height)) return null;

        Map<Integer, String> grid = new HashMap<>();
        for (int index = 0; index < inputs.size(); index++) {
            var choices = inputs.get(index).getAsJsonArray();
            if (choices.isEmpty() && shaped) continue;
            if (choices.size() != 1) return null;
            grid.put(CraftingRecipes.menuSlot(index, width, menuWidth), choices.get(0).getAsString());
        }

        var placement = new ExactRecipePlacement(shaped, grid, menuWidth);
        return placement.matches(requested) ? placement : null;
    }

    boolean matches(Map<Integer, String> actual) {
        if (grid.size() != actual.size()) return false;
        return shaped
                ? relativeGrid(grid).equals(relativeGrid(actual))
                : multiplicities(grid).equals(multiplicities(actual));
    }

    private Map<Integer, String> relativeGrid(Map<Integer, String> slots) {
        int left = menuWidth;
        int top = menuWidth;
        for (int slot : slots.keySet()) {
            left = Math.min(left, (slot - 1) % menuWidth);
            top = Math.min(top, (slot - 1) / menuWidth);
        }
        Map<Integer, String> shifted = new HashMap<>();
        int offset = top * menuWidth + left;
        slots.forEach((slot, item) -> shifted.put(slot - offset, item));
        return shifted;
    }

    private static Map<String, Integer> multiplicities(Map<Integer, String> slots) {
        Map<String, Integer> counts = new HashMap<>();
        slots.values().forEach(item -> counts.merge(item, 1, Integer::sum));
        return counts;
    }
}
