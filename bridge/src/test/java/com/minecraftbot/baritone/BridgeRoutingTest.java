package com.minecraftbot.baritone;

import static org.junit.jupiter.api.Assertions.*;

import com.google.gson.JsonObject;
import java.net.Socket;
import java.nio.file.Files;
import java.nio.file.Path;
import java.security.MessageDigest;
import java.util.HexFormat;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.io.TempDir;

class BridgeRoutingTest {
    @Test
    void missionAliasRequiresOwnerBeforeRecordingCheckpoint() {
        var params = new JsonObject();
        params.addProperty("action", "checkpoint");
        var data = new JsonObject();
        assertTrue(new MissionController(null).tryHandle("mission", params, data, null, null, null));
        assertEquals("missing_owner", data.get("error_code").getAsString());
    }

    @Test
    void sharedRoutesCannotAccidentallyStartAnotherOperation() {
        JsonObject request = new JsonObject();
        JsonObject params = new JsonObject();
        params.addProperty("command", "upload_cancel");
        request.add("params", params);
        assertEquals("upload_list", CommandDispatcher.routeParams("upload_list", request).get("command").getAsString());
        assertEquals("upload_cancel", params.get("command").getAsString());
        assertEquals("status", CommandDispatcher.routeParams("sel", request).get("action").getAsString());
        params.addProperty("action", "expand");
        assertEquals("expand", CommandDispatcher.routeParams("sel", request).get("action").getAsString());
    }

    @Test
    void explicitCommitChecksSizeOwnerAndHashBeforePublishing(@TempDir Path dir) throws Exception {
        var manager = new UploadManager(dir.toFile());
        var handler = new SchematicUploadHandler(manager);
        try (Socket owner = new Socket(); Socket other = new Socket()) {
            JsonObject params = new JsonObject();
            params.addProperty("name", "test.schem");
            params.addProperty("size", 3);
            params.addProperty("command", "schematic_init");
            assertTrue(handler.handle(params, null, null, owner).join().isSuccess());
            params.addProperty("command", "schematic_commit");
            assertFalse(handler.handle(params, null, null, owner).join().isSuccess());
            params.addProperty("command", "schematic_chunk");
            params.addProperty("data", "YWJj");
            assertFalse(handler.handle(params, null, null, other).join().isSuccess());
            assertTrue(handler.handle(params, null, null, owner).join().isSuccess());
            assertFalse(handler.handle(params, null, null, owner).join().isSuccess());
            Path target = dir.resolve("test.schem");
            assertFalse(Files.exists(target));
            params.addProperty("command", "schematic_commit");
            params.addProperty("sha256", HexFormat.of().formatHex(MessageDigest.getInstance("SHA-256").digest("abc".getBytes())));
            assertTrue(handler.handle(params, null, null, owner).join().isSuccess());
            assertEquals("abc", Files.readString(target));
            assertFalse(manager.beginTransfer("test.schem", 3, owner, UploadManager.UploadPriority.NORMAL));
            assertTrue(manager.beginTransfer("bad.schem", 3, owner, UploadManager.UploadPriority.NORMAL));
            assertTrue(manager.processChunk("bad.schem", "abc".getBytes()));
            assertFalse(manager.completeUpload("bad.schem", "invalid"));
            assertFalse(Files.exists(dir.resolve("bad.schem")));
            assertEquals("abc", Files.readString(target));
        } finally {
            manager.shutdown();
        }
    }
}
