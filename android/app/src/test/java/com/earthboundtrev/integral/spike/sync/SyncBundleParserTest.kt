package com.earthboundtrev.integral.spike.sync

import org.json.JSONArray
import org.json.JSONObject
import org.junit.Assert.assertEquals
import org.junit.Test

class SyncBundleParserTest {
    @Test
    fun parseSessions_nullCreatedAtDoesNotBecomeLiteralNullString() {
        val session = JSONObject()
            .put("id", "ws-null-ca")
            .put("started_at", "2026-01-02")
            .put("created_at", JSONObject.NULL)
        val root = minimalBundleJson(workoutSessions = JSONArray().put(session))
        val bundle = SyncBundleParser.parseBundleJson(root)
        assertEquals("", bundle.workoutSessions.single().createdAt)
    }

    @Test
    fun parseSetGroups_nullCreatedAtUsesEmptyForRepeatLastOrdering() {
        val set = JSONObject()
            .put("id", "set-a")
            .put("session_id", "ws1")
            .put("exercise_id", "ex1")
            .put("sets", 1)
            .put("reps", 5)
            .put("created_at", JSONObject.NULL)
        val session = JSONObject()
            .put("id", "ws1")
            .put("started_at", "2026-01-01")
            .put("created_at", "2026-01-01T10:00:00Z")
        val root = minimalBundleJson(
            workoutSessions = JSONArray().put(session),
            workoutSets = JSONArray().put(set),
        )
        val bundle = SyncBundleParser.parseBundleJson(root)
        assertEquals("", bundle.workoutSets.single().createdAt)
        assertEquals("2026-01-01T10:00:00Z", bundle.workoutSessions.single().createdAt)
    }

    private fun minimalBundleJson(
        workoutSessions: JSONArray = JSONArray(),
        workoutSets: JSONArray = JSONArray(),
    ): JSONObject = JSONObject()
        .put("bundle_format_version", 1)
        .put("bundle_kind", "integral_sync_v1")
        .put("exporter_device_id", "device-test")
        .put("exported_at", "2026-01-02T12:00:00Z")
        .put("day_entries", JSONArray())
        .put("todos", JSONArray())
        .put("workout_sessions", workoutSessions)
        .put("workout_sets", workoutSets)
        .put("exercises", JSONArray())
}