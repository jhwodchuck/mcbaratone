package com.minecraftbot.baritone;

import baritone.api.IBaritone;
import com.google.gson.JsonArray;
import com.google.gson.JsonElement;
import com.google.gson.JsonObject;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;

import java.net.Socket;
import java.util.ArrayList;
import java.util.HashMap;
import java.util.HashSet;
import java.util.List;
import java.util.Map;
import java.util.concurrent.CompletableFuture;
import java.util.concurrent.TimeUnit;
import net.minecraft.client.Minecraft;
import net.minecraft.core.registries.BuiltInRegistries;
import net.minecraft.world.inventory.AbstractContainerMenu;
import net.minecraft.world.inventory.ContainerInput;
import net.minecraft.world.inventory.CraftingMenu;
import net.minecraft.world.inventory.InventoryMenu;
import net.minecraft.world.item.ItemStack;
import net.minecraft.world.item.crafting.display.SlotDisplayContext;

/**
 * Bridge primitive that executes a full recipe click choreography in-process.
 *
 * Accepts [(ingredient_selector, grid_slot), ...] plus expected output from
 * the Python side and performs all slot clicks with per-click in-process screen
 * re-reads.  Collapses ~30 TCP round-trips per craft into a single command.
 *
 * Executes caller-supplied placements and recipes from the shared catalog
 * using the same placement and output verification.
 *
 * Parameters:
 *   placements: [{selector: "minecraft:iron_ingot", grid_slot: 1}, ...]
 *   expected_output: "minecraft:shield"
 *   expected_count: 1  (optional, default 1)
 *   crafts: 1           (optional, default 1)
 */
public class PlaceRecipeCommandHandler extends AsyncCommandHandler {

    private static final Logger LOGGER = LoggerFactory.getLogger(PlaceRecipeCommandHandler.class);

    // Accessed exclusively on the client thread, which also runs the slot clicks.
    private static CompletableFuture<CommandResult> activeRecipe;

    /**
     * Maximum crafts per request.
     *
     * One craft can spend roughly four seconds waiting for server-confirmed
     * output and collection. Keeping this at three guarantees the handler's
     * own worst-case polling budget stays below the default 15-second Python
     * transport deadline. Callers must split larger jobs into bounded chunks.
     */
    static final int MAX_CRAFTS_PER_REQUEST = 3;

    /** Delay between craft iterations (ms). */
    private static final int CRAFT_ITER_DELAY_MS = 80;

    /** Maximum polls when waiting for the output slot to populate. */
    private static final int OUTPUT_POLL_MAX = 40;

    /**
     * Minimum output polls before collecting a locally visible result.
     * Multiplayer clients can predict the recipe output before the server has
     * acknowledged the ingredient clicks.  Shift-clicking that prediction too
     * early is rejected by the server and the ingredients later roll back.
     */
    private static final int OUTPUT_SETTLE_POLL_MIN = 5;

    /** Delay between output polls (ms). */
    private static final int OUTPUT_POLL_DELAY_MS = 50;

    /** Maximum polls while verifying QUICK_MOVE actually reached inventory. */
    private static final int COLLECTION_POLL_MAX = 40;

    // ---------------------------------------------------------------
    // Parsed placement instruction
    // ---------------------------------------------------------------

    private static class Placement {
        final String selector;
        final int gridSlot;

        Placement(String selector, int gridSlot) {
            this.selector = selector;
            this.gridSlot = gridSlot;
        }
    }

    /** Mutable state for one non-blocking recipe command. */
    private static class RecipeExecution {
        final Minecraft client;
        final AbstractContainerMenu handler;
        final int syncId;
        final int gridStart;
        final int gridEnd;
        final int invStart;
        final int invEnd;
        final List<Placement> placements;
        final String expectedOutput;
        int expectedCount;
        final int requested;
        final int maxCrafts;
        final CompletableFuture<CommandResult> future;
        final CraftingRecipes.Recipe knownRecipe;
        final String itemField;
        int craftsCompleted;
        int itemsCompleted;
        int outputPolls;
        int collectionPolls;
        int collectionMatches;
        boolean mutated;
        int inventoryBefore;
        ExactRecipePlacement bookPlacement;

        RecipeExecution(Minecraft client, AbstractContainerMenu handler,
                        int gridEnd, int invStart, List<Placement> placements,
                        String expectedOutput, int expectedCount, int requested, int maxCrafts,
                        CompletableFuture<CommandResult> future,
                        CraftingRecipes.Recipe knownRecipe, String itemField) {
            this.client = client;
            this.handler = handler;
            this.syncId = handler.containerId;
            this.gridStart = 1;
            this.gridEnd = gridEnd;
            this.invStart = invStart;
            this.invEnd = Math.min(handler.slots.size(), invStart + 36);
            this.placements = placements;
            this.expectedOutput = expectedOutput;
            this.expectedCount = expectedCount;
            this.requested = requested;
            this.maxCrafts = maxCrafts;
            this.future = future;
            this.knownRecipe = knownRecipe;
            this.itemField = itemField;
        }
    }

    // ---------------------------------------------------------------
    // CommandHandler interface
    // ---------------------------------------------------------------

    @Override
    public String getCommandName() {
        return "place_recipe";
    }

    @Override
    public CompletableFuture<CommandResult> execute(
            JsonObject params, Minecraft client,
            IBaritone baritone, Socket clientSocket) {

        // ---- Parse parameters ----

        if (!params.has("placements") || !params.get("placements").isJsonArray()) {
            return CompletableFuture.completedFuture(
                    CommandResult.error("Missing or invalid 'placements' array"));
        }

        JsonArray placementsJson = params.getAsJsonArray("placements");
        if (placementsJson.size() > 9) {
            return CompletableFuture.completedFuture(CommandResult.error("At most nine placements are allowed"));
        }
        if (placementsJson.isEmpty()) {
            return CompletableFuture.completedFuture(
                    CommandResult.error("'placements' array is empty"));
        }

        List<Placement> placements = new ArrayList<>();
        var occupied = new HashSet<Integer>();
        for (JsonElement elem : placementsJson) {
            if (!elem.isJsonObject()) {
                return CompletableFuture.completedFuture(
                        CommandResult.error("Each placement must be a JSON object"));
            }
            JsonObject p = elem.getAsJsonObject();
            if (!p.has("selector") || !p.has("grid_slot")) {
                return CompletableFuture.completedFuture(
                        CommandResult.error("Each placement requires 'selector' and 'grid_slot'"));
            }
            String selector = p.get("selector").getAsString();
            int slot = SelectEnchantmentCommandHandler.integer(p, "grid_slot");
            if (selector.isBlank() || slot < 1 || slot > 9 || !occupied.add(slot)) {
                return CompletableFuture.completedFuture(CommandResult.error(
                        "Placements require a nonempty selector and a unique crafting grid slot"));
            }
            placements.add(new Placement(selector, slot));
        }

        String expectedOutput = params.has("expected_output")
                ? params.get("expected_output").getAsString() : "";
        int expectedCount = params.has("expected_count")
                ? params.get("expected_count").getAsInt() : 1;
        int crafts = params.has("crafts")
                ? params.get("crafts").getAsInt() : 1;

        if (crafts <= 0 || crafts > MAX_CRAFTS_PER_REQUEST) {
            return CompletableFuture.completedFuture(
                    CommandResult.error(
                            "'crafts' must be between 1 and "
                                    + MAX_CRAFTS_PER_REQUEST
                                    + "; split larger recipe jobs into bounded requests"));
        }

        return executeRecipe(client, placements, expectedOutput, expectedCount, crafts, crafts, null, null);
    }

    static CompletableFuture<CommandResult> craftKnownRecipe(
            Minecraft client, String item, int quantity, String itemField) {
        final int maxCrafts = MAX_CRAFTS_PER_REQUEST;
        CraftingRecipes.Recipe recipe = CraftingRecipes.get(item);
        if (recipe == null) {
            return CompletableFuture.completedFuture(refusal(
                    "Unknown recipe: " + CraftingRecipes.normalize(item)));
        }
        if (quantity <= 0) {
            return CompletableFuture.completedFuture(CommandResult.error("Crafting quantity must be positive"));
        }
        if (recipe.variants().stream().allMatch(v -> v.craftsFor(quantity) > maxCrafts)) {
            return CompletableFuture.completedFuture(refusal("Split larger recipe jobs into bounded requests"));
        }
        return executeRecipe(client, List.of(), recipe.item(), 0, quantity, maxCrafts, recipe, itemField);
    }

    private static CommandResult refusal(String reason) {
        JsonObject data = new JsonObject();
        data.addProperty("error", reason);
        data.addProperty("crafted", false);
        data.addProperty("retry_safe", true);
        data.addProperty("crafts_completed", 0);
        return CommandResult.success(data);
    }

    private static CompletableFuture<CommandResult> executeRecipe(
            Minecraft client, List<Placement> placements, String expectedOutput, int expectedCount,
            int requested, int maxCrafts, CraftingRecipes.Recipe knownRecipe, String itemField) {
        // Yield the client thread so multiplayer slot updates can be applied.
        CompletableFuture<CommandResult> result = new CompletableFuture<>();
        client.execute(() -> {
            if (result.isDone()) {
                return;
            }
            try {
                if (client.player == null || client.gameMode == null) {
                    result.complete(CommandResult.error(
                            "Player or interaction manager not available"));
                    return;
                }

                AbstractContainerMenu handler = client.player.containerMenu;
                if (handler == null) {
                    result.complete(CommandResult.error("No screen handler open"));
                    return;
                }

                boolean isTable = handler instanceof CraftingMenu;
                boolean isPlayer = handler instanceof InventoryMenu;
                if (!isTable && !isPlayer) {
                    result.complete(CommandResult.error(
                            "Expected crafting screen, got "
                                    + handler.getClass().getSimpleName()));
                    return;
                }

                if (activeRecipe != null && !activeRecipe.isDone()) {
                    result.complete(CommandResult.error("Another recipe is already being crafted"));
                    return;
                }

                int gridEnd = isTable ? 10 : 5;
                if (placements.stream().anyMatch(placement -> placement.gridSlot >= gridEnd)) {
                    result.complete(CommandResult.error("Placement slot is outside the open crafting grid"));
                    return;
                }

                activeRecipe = result;
                RecipeExecution execution = new RecipeExecution(
                        client,
                        handler,
                        gridEnd,
                        isTable ? 10 : 9,
                        placements,
                        expectedOutput,
                        expectedCount,
                        requested,
                        maxCrafts,
                        result,
                        knownRecipe,
                        itemField);
                try {
                    startCraft(execution);
                } catch (RuntimeException e) {
                    completeFailure(execution, "Crafting interrupted: " + e.getMessage());
                }
            } catch (Exception e) {
                result.completeExceptionally(e);
            }
        });
        return result;
    }

    /** Require an empty grid, place one recipe, then yield for server output sync. */
    private static void startCraft(RecipeExecution execution) {
        if (execution.future.isDone()) return;
        if (!screenStillOpen(execution)) {
            completeFailure(execution, "Crafting screen changed while placing recipe");
            return;
        }

        execution.bookPlacement = null;
        if (!execution.handler.getCarried().isEmpty()) {
            completeFailure(execution, "Crafting requires an empty cursor");
            return;
        }
        for (int slot = 0; slot < execution.gridEnd; slot++) {
            if (!execution.handler.getSlot(slot).getItem().isEmpty()) {
                completeFailure(execution, "Crafting requires an empty grid");
                return;
            }
        }

        List<Placement> placements = execution.placements;
        if (execution.knownRecipe != null) {
            placements = selectPlacements(execution);
            if (placements == null) {
                String reason = "Missing plain ingredients or crafting table for " + execution.expectedOutput;
                if (!execution.mutated) execution.future.complete(refusal(reason));
                else completeFailure(execution, reason);
                return;
            }
        }
        boolean[] occupied = new boolean[execution.gridEnd];
        for (Placement placement : placements) {
            int slot = placement.gridSlot;
            if (slot < execution.gridStart || slot >= execution.gridEnd || occupied[slot]) {
                completeFailure(execution, "Invalid or repeated crafting grid slot");
                return;
            }
            occupied[slot] = true;
        }

        if (placeFromBook(execution, placements)) {
            waitForOutput(execution);
            return;
        }

        for (Placement placement : placements) {
            int sourceSlot = findSource(
                    execution.handler,
                    placement.selector,
                    execution.invStart,
                    execution.invEnd);
            if (sourceSlot == -1) {
                completeFailure(execution, "Missing ingredient '" + placement.selector
                        + "' for grid slot " + placement.gridSlot);
                return;
            }

            execution.mutated = true;
            execution.client.gameMode.handleContainerInput(
                    execution.syncId, sourceSlot, 0, ContainerInput.PICKUP,
                    execution.client.player);
            execution.client.gameMode.handleContainerInput(
                    execution.syncId, placement.gridSlot, 1, ContainerInput.PICKUP,
                    execution.client.player);
            if (!execution.handler.getCarried().isEmpty()) {
                execution.client.gameMode.handleContainerInput(
                        execution.syncId, sourceSlot, 0, ContainerInput.PICKUP,
                        execution.client.player);
            }
        }

        waitForOutput(execution);
    }

    private static boolean placeFromBook(RecipeExecution execution, List<Placement> placements) {
        var client = execution.client;
        if (client.level == null || client.getConnection() == null || execution.expectedOutput.isBlank()
                || execution.expectedCount < 1) return false;

        Map<Integer, String> requested = new HashMap<>();
        Map<String, Integer> needed = new HashMap<>();
        for (var placement : placements) {
            // Tag selectors must use the explicit allocation so the server cannot choose a substitute.
            if (!placement.selector.contains(":") || placement.selector.startsWith("#")) return false;
            requested.put(placement.gridSlot, placement.selector);
            needed.merge(placement.selector, 1, Integer::sum);
        }
        if (!nativeIngredientsAvailable(execution, needed)) return false;

        int menuWidth = execution.gridEnd == 10 ? 3 : 2;
        var context = SlotDisplayContext.fromLevel(client.level);
        for (var group : client.player.getRecipeBook().getCollections()) {
            for (var entry : group.getRecipes()) {
                var display = RecipeCommandHandler.describe(entry, context, execution.expectedOutput);
                if (display == null) continue;
                var match = ExactRecipePlacement.match(display, execution.expectedCount, requested, menuWidth);
                if (match == null) continue;
                InventoryMutationLease.hold(client);
                execution.bookPlacement = match;
                execution.mutated = true;
                client.gameMode.handlePlaceRecipe(execution.syncId, entry.id(), false);
                return true;
            }
        }
        return false;
    }

    private static boolean nativeIngredientsAvailable(RecipeExecution execution, Map<String, Integer> needed) {
        var inventory = execution.client.player.getInventory();
        Map<String, Integer> remaining = new HashMap<>(needed);
        for (int slot = 0; slot < inventory.getContainerSize(); slot++) {
            var stack = inventory.getItem(slot);
            if (stack.isEmpty()) continue;
            String item = BuiltInRegistries.ITEM.getKey(stack.getItem()).toString();
            if (!needed.containsKey(item)) continue;
            // Native placement chooses its own source slots. Keep customized inputs out of that choice.
            if (!plainIngredient(stack)) return false;
            if (slot < 36) remaining.merge(item, -stack.getCount(), Integer::sum);
        }
        return remaining.values().stream().allMatch(count -> count <= 0);
    }

    private static boolean observedBookPlacement(RecipeExecution execution) {
        if (execution.bookPlacement == null) return true;
        if (!execution.handler.getCarried().isEmpty()) return false;
        Map<Integer, String> actual = new HashMap<>();
        for (int slot = execution.gridStart; slot < execution.gridEnd; slot++) {
            var stack = execution.handler.getSlot(slot).getItem();
            if (stack.isEmpty()) continue;
            if (stack.getCount() != 1 || !plainIngredient(stack)) return false;
            actual.put(slot, BuiltInRegistries.ITEM.getKey(stack.getItem()).toString());
        }
        return execution.bookPlacement.matches(actual);
    }

    private static void waitForOutput(RecipeExecution execution) {
        execution.outputPolls = 0;
        scheduleOnMainThread(execution, () -> pollOutput(execution),
                OUTPUT_POLL_DELAY_MS);
    }

    private static List<Placement> selectPlacements(RecipeExecution execution) {
        Map<String, Integer> inventory = inventoryCounts(
                execution.handler, execution.invStart, execution.invEnd);
        int menuWidth = execution.gridEnd == 10 ? 3 : 2;
        int minimumYield = Math.ceilDiv(execution.requested - execution.itemsCompleted,
                execution.maxCrafts - execution.craftsCompleted);
        var selection = execution.knownRecipe.select(inventory, menuWidth == 3, minimumYield);
        if (selection == null) {
            return null;
        }
        int recipeWidth = selection.variant().requiresTable() ? 3 : 2;
        String[] allocated = selection.ingredients();
        List<Placement> placements = new ArrayList<>();
        for (int index = 0; index < allocated.length; index++) {
            if (allocated[index] != null) {
                placements.add(new Placement(allocated[index],
                        CraftingRecipes.menuSlot(index, recipeWidth, menuWidth)));
            }
        }
        execution.expectedCount = selection.variant().output();
        return placements;
    }

    private static Map<String, Integer> inventoryCounts(AbstractContainerMenu menu, int start, int end) {
        Map<String, Integer> inventory = new HashMap<>();
        for (int slot = start; slot < end; slot++) {
            ItemStack stack = menu.getSlot(slot).getItem();
            if (plainIngredient(stack)) {
                inventory.merge(BuiltInRegistries.ITEM.getKey(stack.getItem()).toString(),
                        stack.getCount(), Integer::sum);
            }
        }
        return inventory;
    }

    static Map<String, Integer> craftingInventory(Minecraft client) {
        // Only main inventory and hotbar are available as crafting inputs.
        var inventory = client.player.getInventory();
        Map<String, Integer> counts = new HashMap<>();
        for (int slot = 0; slot < 36; slot++) {
            ItemStack stack = inventory.getItem(slot);
            if (plainIngredient(stack)) {
                counts.merge(BuiltInRegistries.ITEM.getKey(stack.getItem()).toString(),
                        stack.getCount(), Integer::sum);
            }
        }
        return counts;
    }

    /** Poll once, yielding the main thread again when the server has not replied. */
    private static void pollOutput(RecipeExecution execution) {
        if (execution.future.isDone()) return;
        if (!screenStillOpen(execution)) {
            completeFailure(execution, "Crafting screen changed while waiting for recipe output");
            return;
        }

        ItemStack outputStack = execution.handler.getSlot(0).getItem();
        String actualOutputId = outputStack.isEmpty()
                ? "minecraft:air"
                : BuiltInRegistries.ITEM.getKey(outputStack.getItem()).toString();
        int actualOutputCount = outputStack.isEmpty() ? 0 : outputStack.getCount();
        boolean outputReady = !outputStack.isEmpty()
                && (execution.expectedOutput.isEmpty()
                    || (actualOutputId.equals(execution.expectedOutput)
                        && (execution.knownRecipe == null && execution.bookPlacement == null
                            ? actualOutputCount >= execution.expectedCount
                            : actualOutputCount == execution.expectedCount)));

        if (outputReady && observedBookPlacement(execution) && execution.outputPolls >= OUTPUT_SETTLE_POLL_MIN) {
            execution.inventoryBefore = countInventoryItem(execution.client, execution.expectedOutput);
            execution.mutated = true;
            execution.client.gameMode.handleContainerInput(
                    execution.syncId, 0, 0, ContainerInput.QUICK_MOVE,
                    execution.client.player);
            execution.collectionPolls = 0;
            execution.collectionMatches = 0;
            scheduleOnMainThread(execution, () -> verifyCollection(execution),
                    CRAFT_ITER_DELAY_MS);
            return;
        }

        execution.outputPolls++;
        if (execution.outputPolls < OUTPUT_POLL_MAX) {
            scheduleOnMainThread(execution, () -> pollOutput(execution),
                    OUTPUT_POLL_DELAY_MS);
            return;
        }

        if (execution.knownRecipe != null || execution.bookPlacement != null) {
            completeFailure(execution, "Crafting did not produce the expected output or ingredients");
            return;
        }

        JsonObject errData = new JsonObject();
        errData.addProperty("error", "no_output");
        errData.addProperty("retry_safe", false);
        errData.addProperty("expected_output", execution.expectedOutput);
        errData.addProperty("expected_count", execution.expectedCount);
        errData.addProperty("actual_output", actualOutputId);
        errData.addProperty("actual_count", actualOutputCount);
        errData.addProperty("crafts_completed", execution.craftsCompleted);
        LOGGER.warn(
                "place_recipe: output verification failed at craft {}/{}: expected {}x{}, got {}x{}",
                execution.craftsCompleted + 1,
                execution.requested,
                execution.expectedOutput,
                execution.expectedCount,
                actualOutputId,
                actualOutputCount);
        execution.future.complete(CommandResult.success(errData));
    }

    /** Verify the crafted result left slot zero and entered PlayerInventory. */
    private static void verifyCollection(RecipeExecution execution) {
        if (execution.future.isDone()) return;
        if (!screenStillOpen(execution)) {
            completeFailure(execution, "Crafting screen changed while collecting recipe output");
            return;
        }

        ItemStack outputStack = execution.handler.getSlot(0).getItem();
        int expectedInventoryCount = execution.inventoryBefore
                + execution.expectedCount;
        int actualInventoryCount = countInventoryItem(
                execution.client, execution.expectedOutput);
        boolean outputCleared = outputStack.isEmpty();
        boolean inventoryAdvanced = execution.expectedOutput.isEmpty()
                ? outputCleared
                : actualInventoryCount >= expectedInventoryCount;

        execution.collectionMatches = outputCleared && inventoryAdvanced
                ? execution.collectionMatches + 1 : 0;
        if (execution.collectionMatches >= 2) {
            execution.craftsCompleted++;
            execution.itemsCompleted += execution.expectedCount;
            int completed = execution.knownRecipe == null ? execution.craftsCompleted : execution.itemsCompleted;
            if (completed >= execution.requested) {
                completeSuccess(execution);
            } else if (execution.craftsCompleted >= execution.maxCrafts) {
                completeFailure(execution, "Crafting reached its batch limit");
            } else {
                scheduleOnMainThread(execution, () -> startCraft(execution),
                        CRAFT_ITER_DELAY_MS);
            }
            return;
        }

        execution.collectionPolls++;
        if (execution.collectionPolls < COLLECTION_POLL_MAX) {
            scheduleOnMainThread(execution, () -> verifyCollection(execution),
                    OUTPUT_POLL_DELAY_MS);
            return;
        }

        if (execution.knownRecipe != null) {
            completeFailure(execution, "Crafting output could not be verified in inventory");
            return;
        }

        JsonObject data = new JsonObject();
        data.addProperty("crafted", false);
        data.addProperty("error", "output_not_collected");
        data.addProperty("expected_output", execution.expectedOutput);
        data.addProperty("expected_inventory_count", expectedInventoryCount);
        data.addProperty("actual_inventory_count", actualInventoryCount);
        data.addProperty("output_slot_empty", outputCleared);
        data.addProperty("retry_safe", false);
        data.addProperty("crafts_completed", execution.craftsCompleted);
        LOGGER.warn(
                "place_recipe: output could not enter inventory: expected {} count {}, got {}; output empty={}",
                execution.expectedOutput,
                expectedInventoryCount,
                actualInventoryCount,
                outputCleared);
        execution.future.complete(CommandResult.success(data));
    }

    private static void completeFailure(RecipeExecution execution, String error) {
        if (execution.knownRecipe == null) {
            if (execution.mutated) {
                JsonObject failure = new JsonObject();
                failure.addProperty("error", error);
                failure.addProperty("crafted", false);
                failure.addProperty("retry_safe", false);
                failure.addProperty("crafts_completed", execution.craftsCompleted);
                execution.future.complete(CommandResult.success(failure));
            } else {
                execution.future.complete(CommandResult.error(error));
            }
            return;
        }

        JsonObject data = knownRecipeResult(execution);
        data.addProperty("error", error);
        data.addProperty("retry_safe", false);
        execution.future.complete(CommandResult.success(data));
    }

    private static JsonObject knownRecipeResult(RecipeExecution execution) {
        JsonObject data = new JsonObject();
        data.addProperty("crafted", execution.itemsCompleted > 0);
        data.addProperty(execution.itemField, execution.expectedOutput);
        data.addProperty("count", execution.itemsCompleted);
        data.addProperty("crafts_completed", execution.craftsCompleted);
        if (execution.itemsCompleted >= execution.requested && execution.itemField.equals("recipe")) {
            data.addProperty("status", "ok");
        }
        return data;
    }

    private static void completeSuccess(RecipeExecution execution) {
        if (execution.knownRecipe != null) {
            execution.future.complete(CommandResult.success(knownRecipeResult(execution)));
            return;
        }
        JsonObject data = new JsonObject();
        data.addProperty("crafted", true);
        data.addProperty("crafts_completed", execution.craftsCompleted);
        data.addProperty(
                "item",
                execution.expectedOutput.isEmpty()
                        ? "unknown" : execution.expectedOutput);
        data.addProperty(
                "count",
                execution.craftsCompleted * execution.expectedCount);
        execution.future.complete(CommandResult.success(data));
    }

    private static int countInventoryItem(Minecraft client, String itemId) {
        if (client.player == null || itemId == null || itemId.isEmpty()) {
            return 0;
        }
        int count = 0;
        for (int i = 0; i < client.player.getInventory().getContainerSize(); i++) {
            ItemStack stack = client.player.getInventory().getItem(i);
            if (stack.isEmpty()) continue;
            String stackId = BuiltInRegistries.ITEM.getKey(stack.getItem()).toString();
            if (itemId.equals(stackId)) {
                count += stack.getCount();
            }
        }
        return count;
    }

    private static boolean screenStillOpen(RecipeExecution execution) {
        return execution.client.player != null
                && execution.client.gameMode != null
                && execution.client.player.containerMenu == execution.handler
                && execution.handler.containerId == execution.syncId;
    }

    /** Run a later step on the Minecraft main thread without blocking it. */
    private static void scheduleOnMainThread(
            RecipeExecution execution, Runnable task, int delayMs) {
        CompletableFuture.delayedExecutor(delayMs, TimeUnit.MILLISECONDS)
                .execute(() -> execution.client.execute(() -> {
                    if (execution.future.isDone()) return;
                    try {
                        task.run();
                    } catch (Exception e) {
                        completeFailure(execution, "Crafting interrupted: " + e.getMessage());
                    }
                }));
    }

    // ---------------------------------------------------------------
    // Selector matching
    // ---------------------------------------------------------------

    /**
     * Match an item ID against a selector string.
     * Supports tag-like selectors (#planks, #logs) and exact IDs.
     */
    static boolean matchesSelector(String selector, String itemId) {
        if (selector == null || itemId == null) {
            return false;
        }
        switch (selector) {
            case "any_log":
                return itemId.endsWith("_log") || itemId.endsWith("_wood");
            case "any_planks":
                return itemId.endsWith("_planks");
            case "any_coal":
                return itemId.equals("minecraft:coal") || itemId.equals("minecraft:charcoal");
            default:
                break;
        }
        if (selector.startsWith("#")) {
            switch (selector) {
                case "#planks":
                    return itemId.endsWith("_planks");
                case "#logs":
                    return itemId.endsWith("_log") || itemId.endsWith("_wood");
                case "#wool":
                    return itemId.endsWith("_wool");
                case "#stone":
                    return itemId.equals("minecraft:cobblestone")
                            || itemId.equals("minecraft:cobbled_deepslate")
                            || itemId.equals("minecraft:blackstone");
                default:
                    // Unknown tag — fall through to exact match
                    return itemId.equals(selector);
            }
        }
        return itemId.equals(selector);
    }

    // ---------------------------------------------------------------
    // Source slot finder
    // ---------------------------------------------------------------

    /** Respect customized ingredients, including unstackable tools and equipment. */
    static boolean plainIngredient(ItemStack stack) {
        return !stack.isEmpty() && stack.typeHolder() != null && stack.getCount() > 0
                && stack.getCount() <= stack.getMaxStackSize()
                && ItemStack.isSameItemSameComponents(stack, new ItemStack(stack.typeHolder()));
    }

    /**
     * Find the first inventory slot in [startSlot, endSlot) matching the selector.
     * Returns -1 if not found.
     */
    private static int findSource(AbstractContainerMenu handler, String selector,
                                   int startSlot, int endSlot) {
        for (int i = startSlot; i < endSlot; i++) {
            ItemStack stack = handler.getSlot(i).getItem();
            if (!plainIngredient(stack)) continue;

            String itemId = BuiltInRegistries.ITEM.getKey(stack.getItem()).toString();
            if (matchesSelector(selector, itemId)) {
                return i;
            }
        }
        return -1;
    }

}
