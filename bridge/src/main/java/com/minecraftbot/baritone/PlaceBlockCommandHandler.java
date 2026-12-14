package com.minecraftbot.baritone;

import baritone.api.IBaritone;
import com.google.gson.JsonObject;
import java.net.Socket;
import java.util.Locale;
import java.util.concurrent.CompletableFuture;
import net.minecraft.client.Minecraft;
import net.minecraft.core.BlockPos;
import net.minecraft.core.Direction;
import net.minecraft.world.InteractionHand;
import net.minecraft.world.InteractionResult;
import net.minecraft.core.registries.BuiltInRegistries;
import net.minecraft.world.item.BlockItem;
import net.minecraft.world.level.block.state.BlockState;
import net.minecraft.world.phys.BlockHitResult;
import net.minecraft.world.phys.Vec3;

/**
 * Simple block placement handler that avoids any packet-level manipulation.
 * This is a minimal implementation that just uses the client's interactBlock API.
 */
public class PlaceBlockCommandHandler extends AsyncCommandHandler {

    /**
     * Prefer ordinary top/side placement faces and use an overhead support
     * only as a last resort. Direction.values() puts UP before the horizontal
     * faces, which made floor holes beneath a wall click the inaccessible
     * underside of that wall even when four reachable side faces existed.
     */
    static final Direction[] PLACEMENT_SUPPORT_ORDER = {
        Direction.DOWN,
        Direction.NORTH,
        Direction.SOUTH,
        Direction.WEST,
        Direction.EAST,
        Direction.UP
    };

    // Some items change block ID when placed on a wall or exposed to water.
    static boolean placementVariant(String item, String expected) {
        if (item.equals(expected)) return true;
        if (!item.startsWith("minecraft:")) return false;
        if (item.equals("minecraft:sponge")) return expected.equals("minecraft:wet_sponge");
        if (item.equals("minecraft:redstone_torch")) return expected.equals("minecraft:redstone_wall_torch");
        String suffix = item.endsWith("_hanging_sign") ? "_hanging_sign" : "_sign";
        return item.endsWith(suffix)
            && expected.equals(item.substring(0, item.length() - suffix.length()) + "_wall" + suffix);
    }

    @Override
    public CompletableFuture<CommandResult> execute(
            JsonObject params, Minecraft client, IBaritone baritone, Socket clientSocket) {
        if (client.player == null || client.level == null || client.gameMode == null) {
            return CompletableFuture.completedFuture(
                CommandResult.error("Player, world, or interaction manager not available"));
        }

        try {
            if (params.has("facing")) {
                return DirectionalPlacement.parse(params).place(client);
            }
            JsonObject coordinates = params.has("position") && params.get("position").isJsonObject()
                ? params.getAsJsonObject("position") : params;
            if (!coordinates.has("x") || !coordinates.has("y") || !coordinates.has("z")) {
                return CompletableFuture.completedFuture(CommandResult.error(
                    "Missing placement coordinates; provide x/y/z or position: {x, y, z}"));
            }
            int x = coordinates.get("x").getAsInt();
            int y = coordinates.get("y").getAsInt();
            int z = coordinates.get("z").getAsInt();
            
            BlockPos targetPos = new BlockPos(x, y, z);
            
            final String[] expected = {null};
            return ObservedMutation.run(client::execute, () -> client.level.getGameTime(), () -> {
                if (!(client.player.getMainHandItem().getItem() instanceof BlockItem held)) {
                    return CommandResult.error("Main hand must contain a block item");
                }
                expected[0] = BuiltInRegistries.BLOCK.getKey(held.getBlock()).toString();
                if (params.has("block") && !expected[0].equals(params.get("block").getAsString())) {
                    return CommandResult.error("Requested block does not match main hand");
                }
                String heldItem = BuiltInRegistries.ITEM.getKey(client.player.getMainHandItem().getItem()).toString();
                if (params.has("expected_item") && !heldItem.equals(params.get("expected_item").getAsString())) {
                    return CommandResult.error("Main hand does not match expected_item");
                }
                if (params.has("expected_placed_block")) {
                    String variant = params.get("expected_placed_block").getAsString();
                    if (!placementVariant(expected[0], variant))
                        return CommandResult.error("Requested placed variant does not match held block");
                    expected[0] = variant;
                }
                BlockState currentTargetState = client.level.getBlockState(targetPos);
                if (!currentTargetState.canBeReplaced()) {
                    return CommandResult.error("Target position is already occupied: " + targetPos);
                }

                // Find a solid neighbor to place against, or honor an explicit support face.
                Direction placeFace = Direction.UP;
                BlockPos placeAgainst = targetPos.below();
                boolean foundNeighbor = false;
                if (params.has("support_face")) {
                    try { placeFace = Direction.valueOf(params.get("support_face").getAsString().toUpperCase(Locale.ROOT)); }
                    catch (IllegalArgumentException ex) { return CommandResult.error("Invalid support_face"); }
                    placeAgainst = targetPos.relative(placeFace.getOpposite());
                    foundNeighbor = !client.level.getBlockState(placeAgainst).canBeReplaced();
                    if (!foundNeighbor) return CommandResult.error("Requested support face is unavailable");
                }
                for (Direction dir : PLACEMENT_SUPPORT_ORDER) {
                    if (foundNeighbor) break;
                    BlockPos adjacent = targetPos.relative(dir);
                    BlockState adjacentState = client.level.getBlockState(adjacent);
                    if (adjacentState.canBeReplaced()) continue;

                    placeAgainst = adjacent;
                    placeFace = dir.getOpposite();
                    foundNeighbor = true;
                    break;
                }
                
                if (!foundNeighbor && client.level.getBlockState(targetPos.below()).canBeReplaced()) {
                    return CommandResult.error("No solid block found to place against at " + targetPos);
                }
                
                // Calculate hit position (center of the face we're clicking)
                double centerX = placeAgainst.getX() + 0.5;
                double centerY = placeAgainst.getY() + 0.5;
                double centerZ = placeAgainst.getZ() + 0.5;
                
                double dirX = placeFace.getStepX();
                double dirY = placeFace.getStepY();
                double dirZ = placeFace.getStepZ();
                
                Vec3 hitPos = new Vec3(centerX + dirX * 0.5, centerY + dirY * 0.5, centerZ + dirZ * 0.5);
                
                if (client.player.getEyePosition().distanceTo(hitPos) > client.player.blockInteractionRange()) {
                    return CommandResult.error("Placement face outside interaction reach");
                }
                if (params.has("support_face")) {
                    Vec3 rayEnd = hitPos.add(
                        -placeFace.getStepX() * 1.0e-4,
                        -placeFace.getStepY() * 1.0e-4,
                        -placeFace.getStepZ() * 1.0e-4);
                    var rayHit = client.level.clip(new net.minecraft.world.level.ClipContext(
                        client.player.getEyePosition(), rayEnd, net.minecraft.world.level.ClipContext.Block.OUTLINE,
                        net.minecraft.world.level.ClipContext.Fluid.NONE, client.player));
                    if (rayHit.getType() != net.minecraft.world.phys.HitResult.Type.BLOCK
                            || !rayHit.getBlockPos().equals(placeAgainst) || rayHit.getDirection() != placeFace) {
                        return CommandResult.error("Placement face is not visible on a real block ray");
                    }
                    hitPos = rayHit.getLocation();
                }
                // Verify item is in hand
                if (client.player.getMainHandItem().isEmpty()) {
                     return CommandResult.error("Main hand is empty!");
                }
                
                // Create hit result and interact - NO rotation, NO sneaking packets
                // Just let the game handle it naturally
                BlockHitResult hitResult = new BlockHitResult(hitPos, placeFace, placeAgainst, false);
                
                InteractionResult actionResult = client.gameMode.useItemOn(client.player, InteractionHand.MAIN_HAND, hitResult);
                client.player.swing(InteractionHand.MAIN_HAND);
                
                JsonObject data = new JsonObject();
                data.addProperty("placed", false);
                data.addProperty("expected_block", expected[0]);
                data.addProperty("status", actionResult.toString());
                data.addProperty("accepted", actionResult.consumesAction());
                data.addProperty("x", x);
                data.addProperty("y", y);
                data.addProperty("z", z);
                data.addProperty("item", heldItem);
                
                if (actionResult.consumesAction()) {
                    return CommandResult.success(data);
                } else {
                    return new CommandResult(false, data,
                        "Placement rejected by Minecraft: " + actionResult
                            + "; item=" + client.player.getMainHandItem().getHoverName().getString()
                            + "; target=" + targetPos);
                }
            }, data -> {
                String actual = BuiltInRegistries.BLOCK.getKey(client.level.getBlockState(targetPos).getBlock()).toString();
                data.addProperty("observed_block", actual);
                return actual.equals(expected[0]);
            }, "placed");
        } catch (Exception e) {
            return CompletableFuture.completedFuture(CommandResult.error("Place failed: " + e.getMessage()));
        }
    }

    @Override
    public String getCommandName() {
        return "place_block";
    }
}
