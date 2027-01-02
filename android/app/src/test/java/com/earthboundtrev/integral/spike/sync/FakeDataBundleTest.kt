package com.earthboundtrev.integral.spike.sync

import org.json.JSONArray
import org.json.JSONObject
import org.junit.Assert.assertEquals
import org.junit.Test
import java.io.ByteArrayOutputStream
import java.util.zip.ZipEntry
import java.util.zip.ZipOutputStream

/** Fake sync bundle shapes for spike listing (tests only). */
class FakeDataBundleTest {
    @Test
    fun parse_demoBundle_listsRecords() {
        val root = JSONObject()
        root.put("bundle_format_version", 1)
        root.put("bundle_kind", "integral_sync_v1")
        root.put("exporter_device_id", "test-device-00000000-0000-0000-0000-000000000001")
        root.put("exported_at", "2026-06-10T12:00:00Z")
        root.put(
            "day_entries",
            JSONArray().put(
                JSONObject().apply {
                    put("date", "2026-06-10")
                    put("category", "Body & Presence")
                    put("rating", 5)
                    put("checklist", JSONObject())
                    put("metrics", JSONObject())
                    put("notes", "fake spike note")
                },
            ),
        )
        root.put(
            "todos",
            JSONArray().put(
                JSONObject().apply {
                    put("id", "todo-1")
                    put("title", "Fake todo")
                    put("completed", false)
                },
            ),
        )
        root.put(
            "workout_sessions",
            JSONArray().put(
                JSONObject().apply {
                    put("id", "ws-1")
                    put("started_at", "2026-06-10T08:00:00Z")
                    put("program_id", "CC")
                },
            ),
        )
        root.put("workout_sets", JSONArray())
        root.put("exercises", JSONArray())

        val zip = ByteArrayOutputStream()
        ZipOutputStream(zip).use { zos ->
            zos.putNextEntry(ZipEntry("sync_bundle.json"))
            zos.write(root.toString().toByteArray(Charsets.UTF_8))
            zos.closeEntry()
        }
        val bundle = SyncBundleParser.parseSyncInnerZip(zip.toByteArray())
        assertEquals(1, bundle.dayEntries.size)
        assertEquals(1, bundle.todos.size)
        assertEquals(1, bundle.workoutSessions.size)
    }
}