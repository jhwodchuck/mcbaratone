package com.minecraftbot.baritone;

import baritone.api.IBaritone;
import com.google.gson.JsonObject;
import java.net.Socket;
import java.util.Set;
import java.util.UUID;
import java.util.concurrent.CompletableFuture;
import java.util.concurrent.atomic.AtomicBoolean;
import net.minecraft.client.Minecraft;
import net.minecraft.world.InteractionHand;
import net.minecraft.world.entity.vehicle.minecart.Minecart;
import net.minecraft.world.phys.EntityHitResult;

/** Rider control for an existing empty ordinary cart. The rails supply all motion. */
public final class MinecartRiderCommandHandler extends AbstractBaseCommandHandler {
    @Override public String getCommandName() { return "minecart_rider"; }

    record Request(String action, UUID uuid) {
        static Request parse(JsonObject p) {
            if (p == null || !p.has("action") || !p.has("minecart_uuid")
                    || !p.get("action").isJsonPrimitive() || !p.get("minecart_uuid").isJsonPrimitive())
                throw new IllegalArgumentException("Require action and minecart_uuid");
            String action = p.get("action").getAsString();
            String id = p.get("minecart_uuid").getAsString();
            if (!Set.of("status", "mount", "dismount").contains(action))
                throw new IllegalArgumentException("Unknown cart action");
            UUID uuid = UUID.fromString(id);
            if (!uuid.toString().equalsIgnoreCase(id)) throw new IllegalArgumentException("Require complete UUID");
            return new Request(action, uuid);
        }
    }

    private static Minecart cart(Minecraft client, Request request) {
        if (client.level == null || client.player == null || client.player.isDeadOrDying()
                || !(client.level.getEntity(request.uuid()) instanceof Minecart vehicle)
                || !vehicle.isAlive() || !vehicle.getUUID().equals(request.uuid()))
            throw new IllegalStateException("Requested rider or cart unavailable");
        return vehicle;
    }

    static boolean matches(String action, boolean riding, boolean occupied, boolean playerRiding) {
        return switch (action) {
            case "mount" -> riding && occupied && playerRiding;
            case "dismount" -> !riding && !playerRiding;
            default -> false;
        };
    }

    private static void snapshot(Minecraft client, Minecart cart, JsonObject data) {
        data.addProperty("minecart_uuid", cart.getStringUUID());
        data.addProperty("riding", client.player.getVehicle() == cart && cart.hasPassenger(client.player));
        data.addProperty("occupied", !cart.getPassengers().isEmpty());
        data.addProperty("player_riding", client.player.isPassenger());
        data.addProperty("observed_tick", client.level.getGameTime());
        var pos = new JsonObject();
        pos.addProperty("x", cart.getX());
        pos.addProperty("y", cart.getY());
        pos.addProperty("z", cart.getZ());
        data.add("position", pos);
    }

    @Override public CompletableFuture<CommandResult> handle(
            JsonObject params, Minecraft client, IBaritone baritone, Socket socket) {
        final Request request;
        try { request = Request.parse(params); }
        catch (IllegalArgumentException ex) {
            return CompletableFuture.completedFuture(CommandResult.error(ex.getMessage()));
        }
        if (request.action().equals("status")) {
            return executeOnMainThread(client, () -> {
                var data = new JsonObject();
                try { snapshot(client, cart(client, request), data); }
                catch (IllegalStateException ex) { return CommandResult.error(ex.getMessage()); }
                return CommandResult.success(data);
            });
        }
        var level = client.level;
        var player = client.player;
        var shift = new AtomicBoolean();
        Runnable release = () -> {
            if (shift.getAndSet(false)) client.options.keyShift.setDown(false);
        };
        var operation = ObservedMutation.run(client::execute, () -> level.getGameTime(), () -> {
            if (client.level != level || player != client.player || player == null || client.gameMode == null
                    || client.gui.screen() != null || client.options.keyShift.isDown() || player.isShiftKeyDown())
                return CommandResult.error("Player, menu or controls unavailable");
            var vehicle = cart(client, request);
            if (request.action().equals("mount")) {
                if (player.isPassenger() || !vehicle.getPassengers().isEmpty()
                        || !player.getMainHandItem().isEmpty()
                        || !player.isWithinEntityInteractionRange(vehicle, 0) || !player.hasLineOfSight(vehicle))
                    return CommandResult.error("Cannot mount this cart with the current hand, seat or reach");
                var hit = new EntityHitResult(vehicle, vehicle.getBoundingBox().getCenter());
                if (!client.gameMode.interact(player, vehicle, hit, InteractionHand.MAIN_HAND).consumesAction())
                    return CommandResult.error("Cart interaction declined");
            } else {
                if (player.getVehicle() != vehicle || !vehicle.hasPassenger(player)
                        || client.options.toggleCrouch().get())
                    return CommandResult.error("Dismount needs the requested cart and hold-to-crouch controls");
                shift.set(true);
                client.options.keyShift.setDown(true);
            }
            return CommandResult.success(new JsonObject());
        }, data -> {
            if (client.level != level || player != client.player) throw new IllegalStateException("World changed");
            snapshot(client, cart(client, request), data);
            boolean matched = matches(request.action(), data.get("riding").getAsBoolean(),
                data.get("occupied").getAsBoolean(), data.get("player_riding").getAsBoolean());
            if (matched) release.run();
            return matched;
        }, "rider_changed");
        return operation.whenComplete((result, error) -> client.execute(release));
    }
}
