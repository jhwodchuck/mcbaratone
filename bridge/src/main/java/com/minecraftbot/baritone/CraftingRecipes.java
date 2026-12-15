package com.minecraftbot.baritone;

import com.google.gson.JsonObject;
import com.google.gson.JsonParser;
import java.io.InputStreamReader;
import java.nio.charset.StandardCharsets;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.Collections;
import java.util.HashMap;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.Objects;

final class CraftingRecipes {
    private static final String RESOURCE_NAME = "/crafting_recipes.json";

    private CraftingRecipes() {}

    private static class Catalog {
        static final Map<String, Recipe> RECIPES = load();
    }

    record Recipe(String item, List<Variant> variants) {
        Selection select(Map<String, Integer> inventory, boolean tableAvailable) {
            return select(inventory, tableAvailable, 1);
        }

        Selection select(Map<String, Integer> inventory, boolean tableAvailable, int minimumYield) {
            for (Variant variant : variants) {
                if (variant.output() < minimumYield || (variant.requiresTable() && !tableAvailable)) {
                    continue;
                }
                String[] assigned = variant.allocate(inventory);
                if (assigned != null) {
                    return new Selection(variant, assigned);
                }
            }
            return null;
        }
    }

    record Selection(Variant variant, String[] ingredients) {}

    record Variant(int output, List<List<String>> grid) {
        boolean requiresTable() {
            return grid.size() == 9;
        }

        int craftsFor(int quantity) {
            return Math.ceilDiv(quantity, output);
        }

        /** Assign each ingredient slot a distinct inventory unit. */
        String[] allocate(Map<String, Integer> inventory) {
            Map<String, List<Integer>> unitsByItem = new HashMap<>();
            List<String> units = new ArrayList<>();
            for (List<String> selectors : grid) {
                for (String item : selectors) {
                    if (!unitsByItem.containsKey(item)) {
                        List<Integer> ids = new ArrayList<>();
                        int count = Math.min(grid.size(), inventory.getOrDefault(item, 0));
                        for (int copy = 0; copy < count; copy++) {
                            ids.add(units.size());
                            units.add(item);
                        }
                        unitsByItem.put(item, ids);
                    }
                }
            }

            List<List<Integer>> candidates = new ArrayList<>();
            for (List<String> selectors : grid) {
                List<Integer> matches = new ArrayList<>();
                for (String item : selectors) {
                    matches.addAll(unitsByItem.get(item));
                }
                candidates.add(matches);
            }

            int[] owners = new int[units.size()];
            Arrays.fill(owners, -1);
            for (int slot = 0; slot < grid.size(); slot++) {
                if (!grid.get(slot).isEmpty()
                        && !assign(slot, candidates, owners, new boolean[units.size()])) {
                    return null;
                }
            }

            String[] assigned = new String[grid.size()];
            for (int unit = 0; unit < owners.length; unit++) {
                if (owners[unit] >= 0) {
                    assigned[owners[unit]] = units.get(unit);
                }
            }
            return assigned;
        }

        private boolean assign(int slot, List<List<Integer>> candidates, int[] owners, boolean[] visited) {
            for (int unit : candidates.get(slot)) {
                if (owners[unit] == -1) {
                    owners[unit] = slot;
                    return true;
                }
            }
            // Reassign an earlier slot when it has an alternative this slot cannot use.
            for (int unit : candidates.get(slot)) {
                if (visited[unit]) {
                    continue;
                }
                visited[unit] = true;
                if (assign(owners[unit], candidates, owners, visited)) {
                    owners[unit] = slot;
                    return true;
                }
            }
            return false;
        }
    }

    static String normalize(String item) {
        return item.contains(":") || item.isEmpty() ? item : "minecraft:" + item;
    }

    static Recipe get(String item) {
        return all().get(normalize(item));
    }

    static Map<String, Recipe> all() {
        return Catalog.RECIPES;
    }

    static int menuSlot(int gridIndex, int recipeWidth, int menuWidth) {
        return 1 + (gridIndex / recipeWidth) * menuWidth + gridIndex % recipeWidth;
    }

    private static Map<String, Recipe> load() {
        var stream = Objects.requireNonNull(CraftingRecipes.class.getResourceAsStream(RESOURCE_NAME),
                "Missing bundled recipe catalog " + RESOURCE_NAME);
        try (var reader = new InputStreamReader(stream, StandardCharsets.UTF_8)) {
            JsonObject root = JsonParser.parseReader(reader).getAsJsonObject();
            Map<String, Recipe> recipes = new LinkedHashMap<>();
            root.entrySet().forEach(entry -> {
                String item = entry.getKey();
                JsonObject definition = entry.getValue().getAsJsonObject();
                List<Variant> variants = new ArrayList<>();
                variants.add(parseVariant(item, definition));
                if (definition.has("variants")) {
                    definition.getAsJsonArray("variants")
                            .forEach(variant -> variants.add(parseVariant(item, variant.getAsJsonObject())));
                }
                recipes.put(item, new Recipe(item, List.copyOf(variants)));
            });
            return Collections.unmodifiableMap(recipes);
        } catch (java.io.IOException error) {
            throw new IllegalStateException("Could not read " + RESOURCE_NAME, error);
        }
    }
    private static Variant parseVariant(String item, JsonObject definition) {
        int output = definition.get("output").getAsInt();
        List<List<String>> grid = new ArrayList<>();
        definition.getAsJsonArray("grid").forEach(slot -> grid.add(slot.isJsonNull()
                ? List.of() : List.of(slot.getAsString().split("\\|", -1))));
        if (output <= 0 || (grid.size() != 4 && grid.size() != 9)
                || grid.stream().allMatch(List::isEmpty)) {
            throw new IllegalArgumentException("Invalid crafting recipe for " + item);
        }
        return new Variant(output, List.copyOf(grid));
    }

}
