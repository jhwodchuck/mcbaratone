package com.minecraftbot.baritone;

import com.google.gson.JsonObject;
import org.junit.jupiter.api.Test;
import static org.junit.jupiter.api.Assertions.*;

class MinecartRiderTest {
    @Test void requiresCompleteIdentityAndKnownAction() {
        var params = new JsonObject();
        params.addProperty("action", "status");
        for (String id : new String[]{"", "bad", "1-1-1-1-1"}) {
            params.addProperty("minecart_uuid", id);
            assertThrows(IllegalArgumentException.class, () -> MinecartRiderCommandHandler.Request.parse(params));
        }
        params.addProperty("minecart_uuid", "12345678-1234-1234-1234-123456789abc");
        assertEquals("status", MinecartRiderCommandHandler.Request.parse(params).action());
        params.addProperty("action", "drive");
        assertThrows(IllegalArgumentException.class, () -> MinecartRiderCommandHandler.Request.parse(params));
        assertTrue(MutationLedger.ROUTES.contains(new MinecartRiderCommandHandler().getCommandName()));
    }

    @Test void anotherRiderOrVehicleDoesNotProveSuccess() {
        assertFalse(MinecartRiderCommandHandler.matches("mount", false, true, true));
        assertFalse(MinecartRiderCommandHandler.matches("mount", false, true, false));
        assertFalse(MinecartRiderCommandHandler.matches("dismount", false, false, true));
        assertTrue(MinecartRiderCommandHandler.matches("mount", true, true, true));
        assertTrue(MinecartRiderCommandHandler.matches("dismount", false, false, false));
    }
}
