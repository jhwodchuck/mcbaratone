package com.minecraftbot.baritone;

import baritone.api.IBaritone;
import com.google.gson.JsonObject;
import java.net.Socket;
import java.util.concurrent.CompletableFuture;
import net.minecraft.client.Minecraft;
import net.minecraft.core.Holder;
import net.minecraft.core.registries.Registries;
import net.minecraft.resources.Identifier;
import net.minecraft.world.effect.MobEffect;
import net.minecraft.world.level.block.entity.BeaconBlockEntity;
import net.minecraft.world.inventory.*;

/** Guarded, single-step controls for workstation menus. Dispatch is never reported as verified. */
public final class WorkstationActionCommandHandler extends AbstractBaseCommandHandler {
    @Override public String getCommandName() { return "workstation_action"; }

    @Override public CompletableFuture<CommandResult> handle(JsonObject p, Minecraft client, IBaritone baritone, Socket socket) {
        return executeOnMainThread(client, () -> dispatch(p, client));
    }

    private CommandResult dispatch(JsonObject p, Minecraft client) {
        if (client.player == null || client.gameMode == null || client.getConnection() == null)
            return CommandResult.error("Player or connection unavailable; no action dispatched");
        int sync = SelectEnchantmentCommandHandler.integer(p, "sync_id");
        if (sync <= 0 || !p.has("workstation_token") || !p.get("workstation_token").isJsonPrimitive()
                || !p.getAsJsonPrimitive("workstation_token").isString() || !p.has("action") || !p.get("action").isJsonPrimitive())
            return CommandResult.error("Require positive sync_id, workstation_token and action");
        AbstractContainerMenu menu = client.player.containerMenu;
        if (menu == null || menu.containerId != sync || !WorkstationEvidence.matches(menu, p)
                || !menu.stillValid(client.player) || !menu.getCarried().isEmpty())
            return CommandResult.error("Stale, invalid or occupied workstation menu; no action dispatched");
        String action = p.get("action").getAsString();
        try {
            switch (action) {
                case "stonecutter_select" -> {
                    if (!(menu instanceof StonecutterMenu m)) return wrongMenu();
                    int index = SelectEnchantmentCommandHandler.integer(p, "index");
                    if (index < 0 || index >= m.getNumberOfVisibleRecipes() || !m.hasInputItem()) return invalid();
                    InventoryMutationLease.hold(client);
                    client.gameMode.handleInventoryButtonClick(sync, index);
                }
                case "loom_select" -> {
                    if (!(menu instanceof LoomMenu m)) return wrongMenu();
                    int index = SelectEnchantmentCommandHandler.integer(p, "index");
                    if (index < 0 || index >= m.getSelectablePatterns().size() || m.getDyeSlot().getItem().isEmpty()) return invalid();
                    InventoryMutationLease.hold(client);
                    client.gameMode.handleInventoryButtonClick(sync, index);
                }
                case "anvil_rename" -> {
                    if (!(menu instanceof AnvilMenu m)) return wrongMenu();
                    if (!p.has("name") || !p.get("name").isJsonPrimitive() || !p.getAsJsonPrimitive("name").isString()) return invalid();
                    String name = p.get("name").getAsString();
                    if (name.length() > AnvilMenu.MAX_NAME_LENGTH || name.chars().anyMatch(Character::isISOControl)
                            || name.indexOf('\u00a7') >= 0 || m.getSlot(0).getItem().isEmpty()) return invalid();
                    InventoryMutationLease.hold(client);
                    client.getConnection().send(new net.minecraft.network.protocol.game.ServerboundRenameItemPacket(name));
                }
                case "crafter_set_slot" -> {
                    if (!(menu instanceof CrafterMenu m)) return wrongMenu();
                    int slot = SelectEnchantmentCommandHandler.integer(p, "slot");
                    if (slot < 0 || slot > 8 || !p.has("disabled") || !p.get("disabled").isJsonPrimitive() || !p.getAsJsonPrimitive("disabled").isBoolean()) return invalid();
                    boolean disabled = p.get("disabled").getAsBoolean();
                    if (m.isSlotDisabled(slot) == disabled || !m.getSlot(slot).getItem().isEmpty()) return invalid();
                    // The native packet carries enabled, the public command carries disabled.
                    // Wait for the server menu update rather than changing the client optimistically.
                    InventoryMutationLease.hold(client);
                    client.gameMode.handleSlotStateChanged(slot, sync, !disabled);
                }
                case "lectern_set_page" -> {
                    if (!(menu instanceof LecternMenu m)) return wrongMenu();
                    int page = SelectEnchantmentCommandHandler.integer(p, "page");
                    if (m.getBook().isEmpty() || page < 0 || page >= bookPageCount(m)) return invalid();
                    int button = LecternMenu.BUTTON_PAGE_JUMP_RANGE_START + page;
                    InventoryMutationLease.hold(client);
                    client.gameMode.handleInventoryButtonClick(sync, button);
                }
                case "lectern_take_book" -> {
                    if (!(menu instanceof LecternMenu m) || m.getBook().isEmpty()) return wrongMenu();
                    InventoryMutationLease.hold(client);
                    client.gameMode.handleInventoryButtonClick(sync, LecternMenu.BUTTON_TAKE_BOOK);
                }
                case "beacon_effect" -> {
                    if (!(menu instanceof BeaconMenu m)) return wrongMenu();
                    if (!m.hasPayment() || !p.has("primary_effect") || !p.get("primary_effect").isJsonPrimitive()
                            || !p.getAsJsonPrimitive("primary_effect").isString()) return invalid();
                    Holder<MobEffect> primary = effect(client, p.get("primary_effect").getAsString());
                    Holder<MobEffect> secondary = null;
                    if (p.has("secondary_effect") && !p.get("secondary_effect").isJsonNull()) {
                        if (!p.get("secondary_effect").isJsonPrimitive() || !p.getAsJsonPrimitive("secondary_effect").isString()) return invalid();
                        secondary = effect(client, p.get("secondary_effect").getAsString());
                    }
                    if (primary == null || (p.has("secondary_effect") && !p.get("secondary_effect").isJsonNull() && secondary == null)
                            || !BeaconBlockEntity.validateEffects(primary, secondary, m.getLevels())) return invalid();
                    InventoryMutationLease.hold(client);
                    client.getConnection().send(new net.minecraft.network.protocol.game.ServerboundSetBeaconPacket(
                        java.util.Optional.of(primary), java.util.Optional.ofNullable(secondary)));
                }
                default -> { return CommandResult.error("Unsupported workstation action; no action dispatched"); }
            }
        } catch (RuntimeException e) {
            return CommandResult.error("Workstation action failed before confirmation: " + e.getMessage());
        }
        JsonObject data = new JsonObject();
        data.addProperty("action", action);
        data.addProperty("sync_id", sync);
        data.addProperty("dispatched", true);
        data.addProperty("postcondition_verified", false);
        data.addProperty("action_status", "dispatched_unverified");
        data.addProperty("note", "Refresh get_screen and reconcile the observed menu state before continuing");
        return CommandResult.success(data);
    }

    private static CommandResult wrongMenu() { return CommandResult.error("Action does not match the active menu; no action dispatched"); }
    private static CommandResult invalid() { return CommandResult.error("Invalid action parameters or menu constraints; no action dispatched"); }
    private static Holder<MobEffect> effect(Minecraft client, String id) {
        try { return client.player.registryAccess().lookupOrThrow(Registries.MOB_EFFECT).get(Identifier.parse(id)).orElse(null); }
        catch (RuntimeException e) { return null; }
    }
    private static int bookPageCount(LecternMenu menu) {
        var stack = menu.getBook();
        var written = stack.get(net.minecraft.core.component.DataComponents.WRITTEN_BOOK_CONTENT);
        var writable = stack.get(net.minecraft.core.component.DataComponents.WRITABLE_BOOK_CONTENT);
        return written != null ? written.pages().size() : writable != null ? writable.pages().size() : 0;
    }
}
