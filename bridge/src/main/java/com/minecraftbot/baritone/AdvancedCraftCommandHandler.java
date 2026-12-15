package com.minecraftbot.baritone;

import baritone.api.IBaritone;
import com.google.gson.JsonObject;
import java.net.Socket;
import java.util.*;
import java.util.concurrent.CompletableFuture;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.atomic.AtomicReference;
import net.minecraft.client.Minecraft;
import net.minecraft.core.BlockPos;
import net.minecraft.core.Direction;
import net.minecraft.world.InteractionHand;
import net.minecraft.world.level.block.Blocks;
import net.minecraft.world.phys.BlockHitResult;
import net.minecraft.world.phys.Vec3;

/** Plans intermediate crafts using the shared catalog and verifies each step. */
public class AdvancedCraftCommandHandler extends AsyncCommandHandler {
    private static final int WORKBENCH_SEARCH_RADIUS = 5;
    private static final int WORKBENCH_OPEN_POLLS = 30;
    private static final long WORKBENCH_OPEN_POLL_MS = 50L;
    private static final int MAX_STEPS = 64;

    record Step(String item, int quantity, boolean requiresTable, int cost) {}

    @Override public boolean requiresPlayer() { return true; }
    @Override public String getCommandName() { return "craft_advanced"; }

    @Override
    public CompletableFuture<CommandResult> execute(JsonObject params, Minecraft client,
                                                     IBaritone baritone, Socket socket) {
        String item = params.has("item") ? params.get("item").getAsString() : "";
        int quantity = params.has("quantity") ? params.get("quantity").getAsInt() : 1;
        boolean useWorkbench = params.has("use_workbench") && params.get("use_workbench").getAsBoolean();
        if (item.isEmpty() || quantity <= 0) {
            return CompletableFuture.completedFuture(CommandResult.error("Item and positive quantity required"));
        }
        item = CraftingRecipes.normalize(item);
        if (CraftingRecipes.get(item) == null) {
            return CompletableFuture.completedFuture(CommandResult.error("Unknown recipe: " + item));
        }
        var result = new CompletableFuture<CommandResult>();
        var active = new AtomicReference<CompletableFuture<CommandResult>>();
        result.whenComplete((value, error) -> {
            if (result.isCancelled()) {
                var child = active.get();
                if (child != null) child.cancel(false);
            }
        });
        final String target = item;
        client.execute(() -> {
            if (result.isDone()) return;
            try {
                var inventory = PlaceRecipeCommandHandler.craftingInventory(client);
                var steps = new ArrayList<Step>();
                plan(target, quantity, inventory, steps, new HashSet<>());
                // Workbench opening waits for server packets on a worker thread.
                CompletableFuture.runAsync(() -> runSteps(client, steps, 0, useWorkbench, result, active));
            } catch (RuntimeException e) {
                result.complete(CommandResult.error(e.getMessage()));
            }
        });
        return result;
    }

    /** Reserve ingredients in a simulated inventory, recursively producing missing items. */
    static void plan(String item, int quantity, Map<String, Integer> inventory,
                     List<Step> steps, Set<String> visiting) {
        plan(item, quantity, inventory, steps, visiting, new int[]{2000});
    }

    private static void plan(String item, int quantity, Map<String, Integer> inventory,
                             List<Step> steps, Set<String> visiting, int[] budget) {
        if (--budget[0] < 0) throw new IllegalStateException("Craft planning limit exceeded");
        if (!visiting.add(item)) throw new IllegalArgumentException("Recipe cycle: " + item);
        try {
            var recipe = CraftingRecipes.get(item);
            if (recipe == null) throw new IllegalArgumentException("Missing ingredient: " + item);
            // Try variants independently so a failed variant cannot consume stock.
            for (var variant : recipe.variants()) {
                var stock = new HashMap<>(inventory);
                var pending = new ArrayList<Step>();
                var path = new HashSet<>(visiting);
                try {
                    int batches = variant.craftsFor(quantity);
                    if (batches > MAX_STEPS) throw new IllegalArgumentException("Craft limit exceeded");
                    for (int batch = 0; batch < batches; batch++) {
                        // Prefer carried alternatives before recursively crafting one.
                        for (var choices : variant.grid()) {
                            if (choices.isEmpty()) continue;
                            String ingredient = null;
                            for (String choice : choices) {
                                if (stock.getOrDefault(choice, 0) > 0) {
                                    ingredient = choice;
                                    break;
                                }
                            }
                            if (ingredient == null) {
                                for (String choice : choices) {
                                    var candidateStock = new HashMap<>(stock);
                                    var candidateSteps = new ArrayList<Step>();
                                    try {
                                        plan(choice, 1, candidateStock, candidateSteps, path, budget);
                                        stock = candidateStock;
                                        pending.addAll(candidateSteps);
                                        ingredient = choice;
                                        break;
                                    } catch (IllegalArgumentException ignored) {
                                        // Try the next ingredient alternative.
                                    }
                                }
                                if (ingredient == null) {
                                    throw new IllegalArgumentException("Missing ingredient for " + item);
                                }
                            }
                            stock.merge(ingredient, -1, Integer::sum);
                        }
                        stock.merge(item, variant.output(), Integer::sum);
                    }
                    int perRequest = Math.multiplyExact(variant.output(), PlaceRecipeCommandHandler.MAX_CRAFTS_PER_REQUEST);
                    int requests = Math.ceilDiv(quantity, perRequest);
                    if (steps.size() + pending.size() + requests > MAX_STEPS) {
                        throw new IllegalArgumentException("Craft limit exceeded");
                    }
                    for (int remaining = quantity; remaining > 0;) {
                        int amount = Math.min(remaining, perRequest);
                        int cells = (int) variant.grid().stream().filter(cell -> !cell.isEmpty()).count();
                        pending.add(new Step(item, amount, variant.requiresTable(), cells * variant.craftsFor(amount)));
                        remaining -= amount;
                    }
                    inventory.clear();
                    inventory.putAll(stock);
                    steps.addAll(pending);
                    return;
                } catch (IllegalArgumentException ignored) {
                    // Another variant may use available ingredients.
                }
            }
            throw new IllegalArgumentException("Missing ingredients or craft limit for " + item);
        } finally {
            visiting.remove(item);
        }
    }

    static CommandResult interruptedPlan(int completed, String error) {
        var data = new JsonObject();
        data.addProperty("success", false);
        data.addProperty("steps_completed", completed);
        data.addProperty("error", error);
        data.addProperty("retry_safe", false);
        return CommandResult.success(data);
    }

    private void runSteps(Minecraft client, List<Step> steps, int index, boolean useWorkbench,
                          CompletableFuture<CommandResult> result,
                          AtomicReference<CompletableFuture<CommandResult>> active) {
        if (result.isDone()) return;
        if (index == steps.size()) {
            var data = new JsonObject();
            data.addProperty("success", true);
            data.addProperty("steps_completed", index);
            data.addProperty("total_steps", steps.size());
            result.complete(CommandResult.success(data));
            return;
        }
        var step = steps.get(index);
        try {
            if (step.requiresTable() && !ensureWorkbenchAccess(client, useWorkbench)) {
                result.complete(interruptedPlan(index, "Cannot access workbench for " + step.item()));
                return;
            }
            if (result.isDone()) return;
            var child = PlaceRecipeCommandHandler.craftKnownRecipe(client, step.item(), step.quantity(), "item");
            active.set(child);
            if (result.isCancelled()) child.cancel(false);
            child.whenComplete((outcome, error) -> {
                if (result.isDone()) return;
                if (error != null) result.complete(interruptedPlan(index, "Craft outcome unknown"));
                else if (!outcome.isSuccess() || outcome.getData() == null
                        || !outcome.getData().has("crafted") || !outcome.getData().get("crafted").getAsBoolean()
                        || !outcome.getData().has("count") || outcome.getData().get("count").getAsInt() < step.quantity()) {
                    result.complete(interruptedPlan(index, "Incomplete verified craft for " + step.item()));
                } else {
                    CompletableFuture.runAsync(() -> runSteps(client, steps, index + 1, useWorkbench, result, active));
                }
            });
        } catch (RuntimeException e) {
            result.complete(interruptedPlan(index, e.getMessage()));
        }
    }

    private boolean isWorkbenchOpen(Minecraft client) {
        return client.player != null && client.player.containerMenu instanceof net.minecraft.world.inventory.CraftingMenu;
    }

    private boolean ensureWorkbenchAccess(Minecraft client, boolean useWorkbench) {
        if (isWorkbenchOpen(client)) {
            return true;
        }

        if (!useWorkbench) {
            return false; // Don't try to open workbench if not requested
        }

        if (client.player == null || client.level == null || client.gameMode == null) {
            return false;
        }

        BlockPos workbench = findReachableWorkbench(client);
        if (workbench == null) {
            logger.debug("No crafting table found within interaction range");
            return false;
        }

        // Server screen-open packets are applied on the Minecraft thread. This
        // synchronous legacy handler normally runs on the bridge worker thread,
        // so submit the click and wait here without blocking packet processing.
        // If invoked from the Minecraft thread, only accept an immediately-open
        // screen; waiting there would deadlock the client.
        try {
            if (client.isSameThread()) {
                interactWithWorkbench(client, workbench);
                return isWorkbenchOpen(client);
            }

            boolean accepted = client.submit(
                () -> interactWithWorkbench(client, workbench)
            ).get(2, TimeUnit.SECONDS);
            if (!accepted) {
                return false;
            }

            for (int poll = 0; poll < WORKBENCH_OPEN_POLLS; poll++) {
                if (isWorkbenchOpen(client)) {
                    return true;
                }
                Thread.sleep(WORKBENCH_OPEN_POLL_MS);
            }
            logger.warn("Crafting table interaction was accepted but its screen did not open");
            return false;
        } catch (InterruptedException e) {
            Thread.currentThread().interrupt();
            return false;
        } catch (Exception e) {
            logger.warn("Failed to open crafting table at {}", workbench, e);
            return false;
        }
    }

    private BlockPos findReachableWorkbench(Minecraft client) {
        BlockPos origin = client.player.blockPosition();
        Vec3 eyePosition = client.player.getEyePosition();
        BlockPos nearest = null;
        double nearestDistance = Double.MAX_VALUE;

        for (BlockPos candidate : BlockPos.withinManhattan(
                origin, WORKBENCH_SEARCH_RADIUS, WORKBENCH_SEARCH_RADIUS,
                WORKBENCH_SEARCH_RADIUS)) {
            if (!client.level.getBlockState(candidate).is(Blocks.CRAFTING_TABLE)) {
                continue;
            }
            double distance = eyePosition.distanceToSqr(Vec3.atCenterOf(candidate));
            if (distance <= WORKBENCH_SEARCH_RADIUS * WORKBENCH_SEARCH_RADIUS
                    && distance < nearestDistance) {
                nearest = candidate.immutable();
                nearestDistance = distance;
            }
        }
        return nearest;
    }

    private boolean interactWithWorkbench(Minecraft client, BlockPos workbench) {
        BlockHitResult hitResult = new BlockHitResult(
            Vec3.atCenterOf(workbench), Direction.UP, workbench, false);
        boolean accepted = client.gameMode.useItemOn(
            client.player, InteractionHand.MAIN_HAND, hitResult).consumesAction();
        if (accepted) {
            client.player.swing(InteractionHand.MAIN_HAND);
        }
        return accepted;
    }

}
