package com.earthboundtrev.integral.spike.sync

import com.earthboundtrev.integral.spike.crypto.IntgrbakContainer
import com.earthboundtrev.integral.spike.local.PhoneLocalState
import org.json.JSONArray
import org.json.JSONObject
import java.time.Instant

object SyncBundleExporter {
    fun buildBundleJson(state: PhoneLocalState): ByteArray {
        val exportedAt = Instant.now().toString()
        val root = JSONObject()
        root.put("bundle_format_version", 1)
        root.put("bundle_kind", "integral_sync_v1")
        root.put("exporter_device_id", state.deviceId)
        root.put("exporter_peer_kind", "phone")
        root.put("exported_at", exportedAt)
        root.put(
            "day_entries",
            JSONArray().apply {
                state.dayEntries.forEach { e ->
                    put(
                        JSONObject().apply {
                            put("date", e.date)
                            put("category", e.category)
                            put("rating", e.rating)
                            put("checklist", e.checklist)
                            put("metrics", e.metrics)
                            put("notes", e.notes)
                        },
                    )
                }
            },
        )
        root.put(
            "todos",
            JSONArray().apply {
                state.todos.forEach { t ->
                    put(
                        JSONObject().apply {
                            put("id", t.id)
                            put("text", t.text)
                            put("done", t.done)
                            put("work_date", t.workDate)
                            put("category", t.category)
                            put("completed_at", t.completedAt)
                        },
                    )
                }
            },
        )
        val sessionArr = JSONArray()
        state.workoutSessions.sortedBy { it.id }.forEach { s ->
            sessionArr.put(
                JSONObject().apply {
                    put("id", s.id)
                    put("date", s.date)
                    put("notes", s.notes)
                    put("duration_minutes", s.durationMinutes)
                    put("body_weight_kg", s.bodyWeightKg)
                    put("created_at", s.createdAt)
                },
            )
        }
        root.put("workout_sessions", sessionArr)
        val setArr = JSONArray()
        state.workoutSets.sortedBy { it.id }.forEach { s ->
            setArr.put(
                JSONObject().apply {
                    put("id", s.id)
                    put("session_id", s.sessionId)
                    put("exercise_id", s.exerciseId)
                    put("sets", s.sets)
                    put("reps", s.reps)
                    put("hold_seconds", s.holdSeconds)
                    put("weight_kg", s.weightKg)
                    put("form_quality", s.formQuality)
                    put("ordinal", s.ordinal)
                    put("created_at", s.createdAt)
                },
            )
        }
        root.put("workout_sets", setArr)
        val exArr = JSONArray()
        state.exercises.sortedBy { it.id }.forEach { ex ->
            exArr.put(
                JSONObject().apply {
                    put("id", ex.id)
                    put("name", ex.name)
                    put("source_book", ex.sourceBook)
                    put("family", ex.family)
                    put("mastery_criteria", ex.masteryCriteria)
                    put("metadata", ex.metadata)
                },
            )
        }
        root.put("exercises", exArr)
        SyncBundleParser.parseBundleJson(root)
        return root.toString().toByteArray(Charsets.UTF_8)
    }

    fun exportEncryptedSyncFile(state: PhoneLocalState, passphrase: String): ByteArray {
        val inner = SyncZipWriter.writeSyncBundleJson(buildBundleJson(state))
        return IntgrbakContainer.packEncryptedBackup(inner, passphrase)
    }
}