package com.minecraftbot.baritone;

import static org.junit.jupiter.api.Assertions.*;
import com.google.gson.JsonParser;
import org.junit.jupiter.api.Test;

class UtilityRoutingTest {
    @Test void utilityHandlersUseDeduplicatedRoutes() {
        assertEquals("workstation_action", new WorkstationActionCommandHandler().getCommandName());
        assertEquals("edit_sign", new EditSignCommandHandler().getCommandName());
        assertTrue(MutationLedger.ROUTES.containsAll(java.util.List.of("workstation_action", "edit_sign")));
    }

    @Test void tradeSnapshotRejectsChangedMenuOrPrice() {
        var params = JsonParser.parseString("{\"sync_id\":8,\"expected_offer\":{\"cost_a\":{\"count\":3}}}").getAsJsonObject();
        var offer = params.getAsJsonObject("expected_offer").deepCopy();
        assertTrue(SelectTradeCommandHandler.acceptsOffer(params, 8, offer));
        assertFalse(SelectTradeCommandHandler.acceptsOffer(params, 9, offer));
        offer.getAsJsonObject("cost_a").addProperty("count", 4);
        assertFalse(SelectTradeCommandHandler.acceptsOffer(params, 8, offer));
        params.remove("sync_id");
        assertFalse(SelectTradeCommandHandler.acceptsOffer(params, 8, params.getAsJsonObject("expected_offer")));
    }

    @Test void signDraftRequiresExactlyFourPlainStrings() {
        var data = JsonParser.parseString("""
            {"good":["north","","",""],"short":[""],"number":[1,"","",""],
             "control":["one\\ntwo","","",""],"codes":["\u00a7cRed","","",""]}
            """).getAsJsonObject();
        assertArrayEquals(new String[]{"north","","",""}, EditSignCommandHandler.lines(data, "good"));
        for (var key : new String[]{"short", "number", "missing", "control", "codes"})
            assertNull(EditSignCommandHandler.lines(data, key));
    }
}
