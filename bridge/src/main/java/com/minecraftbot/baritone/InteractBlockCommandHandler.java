package com.minecraftbot.baritone;

import baritone.api.IBaritone;
import com.google.gson.JsonObject;
import java.net.Socket;
import java.util.Locale;
import java.util.concurrent.CompletableFuture;
import net.minecraft.client.Minecraft;
import net.minecraft.core.BlockPos;
import net.minecraft.core.Direction;
import net.minecraft.core.registries.BuiltInRegistries;
import net.minecraft.world.InteractionHand;
import net.minecraft.world.level.ClipContext;
import net.minecraft.world.phys.BlockHitResult;
import net.minecraft.world.phys.HitResult;
import net.minecraft.world.phys.Vec3;

/**
 * Command handler for interact_block: Simulates a right-click on a block.
 */
public class InteractBlockCommandHandler extends AbstractBaseCommandHandler {

    @Override
    public CompletableFuture<CommandResult> handle(JsonObject params, Minecraft client, IBaritone baritone, Socket clientSocket) {
        try {
            return executeOnMainThread(client, () -> {
                if (client.player == null || client.level == null || client.gameMode == null) {
                    return CommandResult.error("Player not available");
                }
                if (params.has("expected_dimension")
                        && !matchesGuard(params.get("expected_dimension").getAsString(), client.level.dimension().identifier().toString())) {
                    return CommandResult.error("World dimension does not match expected_dimension");
                }

                int x = params.get("x").getAsInt();
                int y = params.get("y").getAsInt();
                int z = params.get("z").getAsInt();
                String handStr = params.has("hand") ? params.get("hand").getAsString().toUpperCase(Locale.ROOT) : "MAIN_HAND";

                InteractionHand hand = "OFF_HAND".equals(handStr) ? InteractionHand.OFF_HAND : InteractionHand.MAIN_HAND;
                BlockPos pos = new BlockPos(x, y, z);

                String expectedItem = params.has("expected_item") ? params.get("expected_item").getAsString() : null;
                if (expectedItem != null) {
                    String heldItem = BuiltInRegistries.ITEM.getKey(client.player.getItemInHand(hand).getItem()).toString();
                    if (!matchesGuard(expectedItem, heldItem)) return CommandResult.error("Held item does not match expected_item");
                }
                if (params.has("expected_block")) {
                    String actual = BuiltInRegistries.BLOCK.getKey(client.level.getBlockState(pos).getBlock()).toString();
                    if (!params.get("expected_block").getAsString().equals(actual)) return CommandResult.error("Target block does not match expected_block");
                }
                if (params.has("expected_state")) {
                    if (!params.get("expected_state").isJsonObject()) return CommandResult.error("expected_state must be an object");
                    var state = client.level.getBlockState(pos);
                    for (var entry : params.getAsJsonObject("expected_state").entrySet()) {
                        boolean matches = state.getValues().anyMatch(value ->
                            value.property().getName().equals(entry.getKey())
                                && value.valueName().equals(entry.getValue().getAsString()));
                        if (!matches) return CommandResult.error("Target state does not match expected_state: " + entry.getKey());
                    }
                }

                // Raycast from the player's eye position toward the target block center
                Vec3 start = new Vec3(client.player.getX(), client.player.getEyeY(), client.player.getZ());
                boolean explicitHit = params.has("face") || params.has("hit_x") || params.has("hit_y") || params.has("hit_z");
                if (explicitHit && !(params.has("face") && params.has("hit_x") && params.has("hit_y") && params.has("hit_z")))
                    return CommandResult.error("face and hit_x/hit_y/hit_z must be provided together");
                Direction expectedFace = null;
                Vec3 end;
                if (explicitHit) {
                    try { expectedFace = parseFace(params.get("face").getAsString()); }
                    catch (IllegalArgumentException ex) { return CommandResult.error("Invalid face"); }
                    for (String key : new String[]{"hit_x", "hit_y", "hit_z"})
                        if (!params.get(key).isJsonPrimitive() || !params.getAsJsonPrimitive(key).isNumber())
                            return CommandResult.error("Require numeric hit coordinates");
                    double hx = params.get("hit_x").getAsDouble(), hy = params.get("hit_y").getAsDouble(), hz = params.get("hit_z").getAsDouble();
                    if (!validNormalizedHit(hx, hy, hz)) return CommandResult.error("Hit coordinates must be normalized to [0,1]");
                    end = explicitHitEndpoint(x, y, z, hx, hy, hz, expectedFace);
                } else end = new Vec3(x + 0.5, y + 0.5, z + 0.5);
                ClipContext context = new ClipContext(
                    start,
                    end,
                    ClipContext.Block.OUTLINE,
                    ClipContext.Fluid.NONE,
                    client.player
                );
                BlockHitResult hitResult = client.level.clip(context);
                if (!explicitHit && params.has("expected_block")
                        && (hitResult.getType() == HitResult.Type.MISS || !hitResult.getBlockPos().equals(pos))) {
                    // Thin buttons and hollow cauldrons need a point on the actual outline.
                    // Only consider visible rays to the requested block. Do not click while probing.
                    for (var box : client.level.getBlockState(pos).getShape(client.level, pos).toAabbs()) {
                        Vec3 aim = box.getCenter().add(x, y, z);
                        var candidate = client.level.clip(new ClipContext(start, aim,
                            ClipContext.Block.OUTLINE, ClipContext.Fluid.NONE, client.player));
                        if (candidate.getType() == HitResult.Type.BLOCK && candidate.getBlockPos().equals(pos)) {
                            hitResult = candidate;
                            break;
                        }
                    }
                }
                if (hitResult.getType() == HitResult.Type.MISS || !hitResult.getBlockPos().equals(pos)) {
                    return CommandResult.error("Target is not visible on a real block ray; fluid use requires use_item");
                }
                if (expectedFace != null && hitResult.getDirection() != expectedFace) return CommandResult.error("Real block ray hit a different face");

                if (start.distanceTo(hitResult.getLocation()) > client.player.blockInteractionRange()) {
                    return CommandResult.error("Interaction outside reach");
                }
                var actionResult = client.gameMode.useItemOn(client.player, hand, hitResult);
                client.player.swing(hand);

                JsonObject data = new JsonObject();
                data.addProperty("interacted", actionResult.consumesAction());
                data.addProperty("accepted", actionResult.consumesAction());
                data.addProperty("action_status", actionResult.consumesAction() ? "accepted" : "rejected");
                data.addProperty("postcondition_verified", false);
                data.addProperty("x", x);
                data.addProperty("y", y);
                data.addProperty("z", z);
                data.addProperty("result", actionResult.toString());
                data.addProperty("face", hitResult.getDirection().getName());
                data.addProperty("local_hit_x", hitResult.getLocation().x - x);
                data.addProperty("local_hit_y", hitResult.getLocation().y - y);
                data.addProperty("local_hit_z", hitResult.getLocation().z - z);
                data.addProperty("hit_x", hitResult.getBlockPos().getX());
                data.addProperty("hit_y", hitResult.getBlockPos().getY());
                data.addProperty("hit_z", hitResult.getBlockPos().getZ());
                return new CommandResult(actionResult.consumesAction(), data, actionResult.consumesAction() ? null : "Interaction rejected");
            });
        } catch (Exception e) {
            return CompletableFuture.completedFuture(CommandResult.error("Interact failed: " + e.getMessage()));
        }
    }

    static boolean validNormalizedHit(double x, double y, double z) {
        return Double.isFinite(x) && Double.isFinite(y) && Double.isFinite(z)
            && x >= 0 && x <= 1 && y >= 0 && y <= 1 && z >= 0 && z <= 1;
    }

    static Direction parseFace(String face) {
        return Direction.valueOf(face.toUpperCase(Locale.ROOT));
    }

    static boolean matchesGuard(String expected, String actual) {
        return expected.equals(actual);
    }

    static Vec3 explicitHitEndpoint(int x, int y, int z, double hitX, double hitY, double hitZ, Direction face) {
        double hx = clampHit(hitX), hy = clampHit(hitY), hz = clampHit(hitZ);
        if (face.getAxis() == Direction.Axis.X) hx = face.getStepX() > 0 ? 1 : 0;
        if (face.getAxis() == Direction.Axis.Y) hy = face.getStepY() > 0 ? 1 : 0;
        if (face.getAxis() == Direction.Axis.Z) hz = face.getStepZ() > 0 ? 1 : 0;
        return new Vec3(x + hx, y + hy, z + hz).add(
            -face.getStepX() * 1.0e-4, -face.getStepY() * 1.0e-4, -face.getStepZ() * 1.0e-4);
    }

    private static double clampHit(double value) {
        return Math.max(1.0e-4, Math.min(1.0 - 1.0e-4, value));
    }

    @Override
    public String getCommandName() {
        return "interact_block";
    }
}

