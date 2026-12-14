package com.minecraftbot.baritone;

import static org.junit.jupiter.api.Assertions.*;
import static org.mockito.Mockito.*;
import com.google.gson.JsonObject;
import net.minecraft.world.SimpleContainer;
import net.minecraft.world.entity.player.Player;
import net.minecraft.world.entity.player.Inventory;
import net.minecraft.world.entity.EntityEquipment;
import net.minecraft.world.inventory.*;
import net.minecraft.world.item.ItemStack;
import net.minecraft.world.item.Items;
import org.junit.jupiter.api.BeforeAll;
import org.junit.jupiter.api.Test;

class UtilityMenuActionTest {
    @Test void integerParametersRejectStringsFractionsAndNegatives() {
        JsonObject params = new JsonObject();
        params.addProperty("index", 2);
        assertEquals(2, SelectEnchantmentCommandHandler.integer(params, "index"));
        params.addProperty("index", "2");
        assertEquals(-1, SelectEnchantmentCommandHandler.integer(params, "index"));
        params.addProperty("index", 2.5);
        assertEquals(-1, SelectEnchantmentCommandHandler.integer(params, "index"));
        params.addProperty("index", -1);
        assertEquals(-1, SelectEnchantmentCommandHandler.integer(params, "index"));
    }

    @BeforeAll static void bootstrap() {
        net.minecraft.SharedConstants.tryDetectVersion();
        net.minecraft.server.Bootstrap.bootStrap();
    }

    private static Inventory inventory(Player player) { return new Inventory(player, new EntityEquipment()); }

    private static JsonObject snapshot(AbstractContainerMenu menu, Player player) {
        JsonObject data = new JsonObject();
        WorkstationEvidence.add(data, menu, player);
        return data;
    }

    private static JsonObject token(AbstractContainerMenu menu) {
        JsonObject params = new JsonObject();
        params.addProperty("workstation_token", WorkstationEvidence.token(menu));
        return params;
    }

    @Test void crafterEvidenceTracksSlotDisableStateAndRejectsStaleToken() {
        Player player = mock(Player.class);
        var menu = new CrafterMenu(12, inventory(player));
        JsonObject before = snapshot(menu, player);
        assertEquals(9, before.getAsJsonArray("disabled_slots").size());
        assertFalse(before.getAsJsonArray("disabled_slots").get(0).getAsBoolean());
        JsonObject old = token(menu);
        assertTrue(WorkstationEvidence.matches(menu, old));
        menu.setSlotState(0, false);
        assertFalse(before.getAsJsonArray("disabled_slots").get(0).getAsBoolean());
        assertTrue(snapshot(menu, player).getAsJsonArray("disabled_slots").get(0).getAsBoolean());
        assertFalse(WorkstationEvidence.matches(menu, old));
        assertTrue(WorkstationEvidence.matches(menu, token(menu)));
    }

    @Test void storageMenuGetsGuardTokenAndStackChangesInvalidateIt() {
        Player player = mock(Player.class);
        var menu = ChestMenu.threeRows(3, inventory(player));
        JsonObject evidence = snapshot(menu, player);
        assertEquals("storage", evidence.get("workstation").getAsString());
        JsonObject old = token(menu);
        assertTrue(WorkstationEvidence.matches(menu, old));
        menu.getSlot(0).set(ItemStackJsonSerializerTest.stack(Items.DIAMOND, 0));
        assertFalse(WorkstationEvidence.matches(menu, old));
    }

    @Test void lecternEvidenceIncludesPageAndEmptyBookGuard() {
        Player player = mock(Player.class);
        var container = new SimpleContainer(1);
        var data = new SimpleContainerData(1);
        var menu = new LecternMenu(4, container, data);
        JsonObject empty = snapshot(menu, player);
        assertFalse(empty.get("book_present").getAsBoolean());
        assertEquals(0, empty.get("page_count").getAsInt());
        assertFalse(menu.clickMenuButton(player, LecternMenu.BUTTON_TAKE_BOOK));
    }

    @Test void beaconEvidenceReportsNoPaymentAndBeaconTokenRejectsChangedPayment() {
        Player player = mock(Player.class);
        var container = new SimpleContainer(1);
        var data = new SimpleContainerData(3);
        var menu = new BeaconMenu(8, inventory(player), data, ContainerLevelAccess.NULL);
        JsonObject before = snapshot(menu, player);
        assertFalse(before.get("has_payment").getAsBoolean());
        JsonObject old = token(menu);
        assertTrue(WorkstationEvidence.matches(menu, old));
        menu.getSlot(0).set(ItemStackJsonSerializerTest.stack(Items.EMERALD, 0));
        assertFalse(WorkstationEvidence.matches(menu, old));
    }
}
