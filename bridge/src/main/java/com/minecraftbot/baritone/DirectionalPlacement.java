package com.minecraftbot.baritone;

import com.google.gson.JsonObject;
import java.util.Locale;
import java.util.concurrent.CompletableFuture;
import java.util.concurrent.atomic.AtomicBoolean;
import net.minecraft.client.Minecraft;
import net.minecraft.core.BlockPos;
import net.minecraft.core.Direction;
import net.minecraft.core.registries.BuiltInRegistries;
import net.minecraft.world.InteractionHand;
import net.minecraft.world.item.BlockItem;
import net.minecraft.world.item.context.BlockPlaceContext;
import net.minecraft.world.level.GameType;
import net.minecraft.world.level.block.state.BlockState;
import net.minecraft.world.phys.BlockHitResult;
import net.minecraft.world.phys.HitResult;
import net.minecraft.world.phys.Vec3;

/** Opt-in only. Hold crouch to avoid opening the support and let vanilla
 * transmit the real look direction before a single normal survival use. */
record DirectionalPlacement(BlockPos target, String item, Direction supportFace, Direction facing) {
    private static String string(JsonObject params, String key) {
        var value = params.get(key);
        if (value == null || !value.isJsonPrimitive() || !value.getAsJsonPrimitive().isString())
            throw new IllegalArgumentException("Missing or invalid " + key);
        return value.getAsString();
    }

    private static int coordinate(JsonObject params, String key) {
        var value = params.get(key);
        if (value == null || !value.isJsonPrimitive() || !value.getAsJsonPrimitive().isNumber())
            throw new IllegalArgumentException("Missing or invalid " + key);
        return value.getAsBigDecimal().intValueExact();
    }

    static DirectionalPlacement parse(JsonObject params) {
        String item = string(params, "block");
        if (!item.equals(string(params, "expected_item")) || !item.equals(string(params, "expected_placed_block")))
            throw new IllegalArgumentException("Directional placement requires identical item and block IDs");
        Direction face = Direction.valueOf(string(params, "support_face").toUpperCase(Locale.ROOT));
        Direction facing = Direction.valueOf(string(params, "facing").toUpperCase(Locale.ROOT));
        boolean horizontal = facing.getAxis() != Direction.Axis.Y;
        boolean allowed = switch (item) {
            case "minecraft:piston", "minecraft:sticky_piston", "minecraft:crafter", "minecraft:observer" ->
                horizontal;
            case "minecraft:hopper" -> (horizontal || facing == Direction.DOWN) && facing == face.getOpposite();
            case "minecraft:stone_button" -> horizontal && face == facing;
            default -> false;
        };
        if (!allowed || params.has("position")) throw new IllegalArgumentException("Invalid directional placement");
        return new DirectionalPlacement(new BlockPos(coordinate(params, "x"), coordinate(params, "y"),
            coordinate(params, "z")), item, face, facing);
    }

    boolean matches(BlockState state, JsonObject data) {
        String actual = BuiltInRegistries.BLOCK.getKey(state.getBlock()).toString();
        data.addProperty("observed_block", actual);
        JsonObject properties = new JsonObject();
        state.getValues().forEach(v -> properties.addProperty(v.property().getName(), v.valueName()));
        data.add("state", properties);
        data.remove("facing");
        if (!item.equals(actual)) return false;
        if (item.equals("minecraft:crafter")) {
            String orientation = properties.get("orientation").getAsString();
            if (!orientation.endsWith("_up")) return false;
            data.addProperty("facing", orientation.substring(0, orientation.length() - 3));
        } else {
            if (item.equals("minecraft:stone_button") && !properties.get("face").getAsString().equals("wall"))
                return false;
            data.addProperty("facing", properties.get("facing").getAsString());
        }
        return facing.getSerializedName().equals(data.get("facing").getAsString());
    }

    private BlockHitResult ray(Minecraft client, BlockPos support) {
        var hit = client.player.pick(client.player.blockInteractionRange(), 1.0f, false);
        return hit instanceof BlockHitResult block && hit.getType() == HitResult.Type.BLOCK
                && block.getBlockPos().equals(support) && block.getDirection() == supportFace ? block : null;
    }

    CompletableFuture<CommandResult> place(Minecraft client) {
        var player = client.player;
        var level = client.level;
        BlockPos support = target.relative(supportFace.getOpposite());
        var shift = new AtomicBoolean();
        java.util.function.BooleanSupplier ready = () ->
            player == client.player && level == client.level && client.gameMode != null
            && client.gameMode.getPlayerMode() == GameType.SURVIVAL && player.isAlive() && player.onGround()
            && !player.isPassenger() && client.gui.screen() == null && player.containerMenu == player.inventoryMenu
            && player.containerMenu.getCarried().isEmpty() && level.hasChunkAt(target) && level.hasChunkAt(support)
            && level.getBlockState(target).isAir() && !level.getBlockState(support).canBeReplaced()
            && item.equals(BuiltInRegistries.ITEM.getKey(player.getMainHandItem().getItem()).toString());
        var aim = ObservedMutation.run(client::execute, level::getGameTime, () -> {
            if (!ready.getAsBoolean() || client.options.toggleCrouch().get()
                    || client.options.keyShift.isDown() || player.isShiftKeyDown())
                return CommandResult.error("Directional placement requires a clear site and idle survival controls");
            shift.set(true);
            client.options.keyShift.setDown(true);
            return CommandResult.success(new JsonObject());
        }, data -> {
            if (!ready.getAsBoolean() || !client.options.keyShift.isDown())
                throw new IllegalStateException("Placement conditions changed");
            if (!player.isSecondaryUseActive()) return false;
            // Keep a shallow ray on elevated full supports. Chest lids sit below the block edge.
            double offset = level.getBlockState(support).getBlock()
                    instanceof net.minecraft.world.level.block.AbstractChestBlock<?> ? 0.36 : 0.49;
            Vec3 delta = Vec3.atCenterOf(support).add(
                supportFace.getStepX() * offset, supportFace.getStepY() * offset,
                supportFace.getStepZ() * offset).subtract(player.getEyePosition());
            player.setYRot((float) (Math.toDegrees(Math.atan2(delta.z, delta.x)) - 90));
            player.setXRot((float) -Math.toDegrees(Math.atan2(delta.y, Math.hypot(delta.x, delta.z))));
            return ray(client, support) != null;
        }, "aimed", 1500);
        return aim.thenCompose(result -> {
            if (!result.isSuccess()) return CompletableFuture.completedFuture(result);
            return ObservedMutation.run(client::execute, level::getGameTime, () -> {
                if (!ready.getAsBoolean() || !player.isSecondaryUseActive() || !client.options.keyShift.isDown()
                        || !(player.getMainHandItem().getItem() instanceof BlockItem held))
                    return CommandResult.error("Placement conditions changed");
                var hit = ray(client, support);
                if (hit == null) return CommandResult.error("No visible support face in reach");
                var context = new BlockPlaceContext(player, InteractionHand.MAIN_HAND, player.getMainHandItem(), hit);
                BlockState predicted = held.getBlock().getStateForPlacement(context);
                if (!target.equals(context.getClickedPos()) || !context.canPlace() || predicted == null
                        || !matches(predicted, new JsonObject()) || !predicted.canSurvive(level, target))
                    return CommandResult.error("Vanilla placement would not produce requested orientation");
                var action = client.gameMode.useItemOn(player, InteractionHand.MAIN_HAND, hit);
                if (!action.consumesAction()) return CommandResult.error("Minecraft declined placement");
                player.swing(InteractionHand.MAIN_HAND);
                JsonObject data = new JsonObject();
                data.addProperty("expected_block", item);
                data.addProperty("item", item);
                data.addProperty("accepted", true);
                data.addProperty("x", target.getX());
                data.addProperty("y", target.getY());
                data.addProperty("z", target.getZ());
                return CommandResult.success(data);
            }, data -> player == client.player && level == client.level && level.hasChunkAt(target)
                    && matches(level.getBlockState(target), data), "placed");
        }).whenComplete((result, error) -> client.execute(() -> {
            if (shift.getAndSet(false)) client.options.keyShift.setDown(false);
        }));
    }
}
