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
