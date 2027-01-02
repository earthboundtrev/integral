package com.earthboundtrev.integral.spike.sync

import org.json.JSONArray
import org.json.JSONObject

data class SyncBundle(
    val bundleFormatVersion: Int,
    val bundleKind: String,
    val exporterDeviceId: String,
    val exportedAt: String,
    val dayEntries: List<DayEntry>,
    val todos: List<TodoItem>,
    val workoutSessions: List<WorkoutSession>,
    val workoutSets: List<WorkoutSetGroup>,
    val exercises: List<Exercise>,
)

data class DayEntry(
    val date: String,
    val category: String,
    val rating: Int,
    val notes: String,
    val checklist: JSONObject = JSONObject(),
    val metrics: JSONObject = JSONObject(),
)

data class TodoItem(
    val id: String,
    val title: String,
    val completed: Boolean,
    val workDate: String = "",
    val category: String = "",
    val completedAt: String = "",
)

data class WorkoutSession(
    val id: String,
    val startedAt: String,
    val label: String,
    val notes: String = "",
    val durationMinutes: Double = 0.0,
    val bodyWeightKg: Double = 0.0,
    val createdAt: String = "",
)

data class WorkoutSetGroup(
    val id: String,
    val sessionId: String,
    val exerciseId: String,
    val sets: Int,
    val reps: Int,
    val holdSeconds: Int = 0,
    val weightKg: Double = 0.0,
    val formQuality: Int = 0,
    val ordinal: Int = 0,
    val createdAt: String = "",
)

data class Exercise(
    val id: String,
    val name: String,
    val sourceBook: String = "custom",
    val family: String = "",
    val masteryCriteria: JSONObject = JSONObject(),
    val metadata: JSONObject = JSONObject(),
)

object SyncBundleParser {
    private const val BUNDLE_KIND = "integral_sync_v1"

    class InvalidBundleException(message: String) : Exception(message)

    /** Android [JSONObject.optString] returns the literal `"null"` for JSON null values. */
    private fun jsonStringField(o: JSONObject, key: String, fallback: String = ""): String {
        if (o.isNull(key)) return fallback
        val raw = o.optString(key, fallback)
        return if (raw == "null") fallback else raw
    }

    fun parseSyncInnerZip(zipBytes: ByteArray): SyncBundle {
        val entryBytes = SyncZipReader.readSingleMember(zipBytes, "sync_bundle.json")
        val root = try {
            JSONObject(String(entryBytes, Charsets.UTF_8))
        } catch (_: Exception) {
            throw InvalidBundleException("This file isn't a valid Integral sync file.")
        }
        return parseBundleJson(root)
    }

    fun parseBundleJson(root: JSONObject): SyncBundle {
        validateBundle(root)
        return SyncBundle(
            bundleFormatVersion = root.getInt("bundle_format_version"),
            bundleKind = root.getString("bundle_kind"),
            exporterDeviceId = root.getString("exporter_device_id"),
            exportedAt = root.getString("exported_at"),
            dayEntries = parseDayEntries(root.optJSONArray("day_entries")),
            todos = parseTodos(root.optJSONArray("todos")),
            workoutSessions = parseSessions(root.optJSONArray("workout_sessions")),
            workoutSets = parseSetGroups(root.optJSONArray("workout_sets")),
            exercises = parseExercises(root.optJSONArray("exercises")),
        )
    }

    private fun validateBundle(root: JSONObject) {
        if (root.optInt("bundle_format_version") != 1) {
            throw InvalidBundleException("Unsupported sync bundle version.")
        }
        if (root.optString("bundle_kind") != BUNDLE_KIND) {
            throw InvalidBundleException("This file isn't a valid Integral sync file.")
        }
        if (!root.has("exporter_device_id") || root.optString("exporter_device_id").isBlank()) {
            throw InvalidBundleException("This file isn't a valid Integral sync file.")
        }
    }

    private fun parseDayEntries(arr: JSONArray?): List<DayEntry> {
        if (arr == null) return emptyList()
        return buildList {
            for (i in 0 until arr.length()) {
                val o = arr.getJSONObject(i)
                add(
                    DayEntry(
                        date = o.getString("date"),
                        category = o.getString("category"),
                        rating = o.optInt("rating", 0),
                        notes = o.optString("notes", ""),
                        checklist = o.optJSONObject("checklist") ?: JSONObject(),
                        metrics = o.optJSONObject("metrics") ?: JSONObject(),
                    ),
                )
            }
        }
    }

    private fun parseTodos(arr: JSONArray?): List<TodoItem> {
        if (arr == null) return emptyList()
        return buildList {
            for (i in 0 until arr.length()) {
                val o = arr.getJSONObject(i)
                add(
                    TodoItem(
                        id = o.optString("id", "todo-$i"),
                        title = o.optString("text", o.optString("title", "")),
                        completed = o.optBoolean("done", o.optBoolean("completed", false)),
                        workDate = o.optString("work_date", ""),
                        category = o.optString("category", ""),
                        completedAt = o.optString("completed_at", ""),
                    ),
                )
            }
        }
    }

    private fun parseSessions(arr: JSONArray?): List<WorkoutSession> {
        if (arr == null) return emptyList()
        return buildList {
            for (i in 0 until arr.length()) {
                val o = arr.getJSONObject(i)
                add(
                    WorkoutSession(
                        id = o.optString("id", "session-$i"),
                        startedAt = o.optString("started_at", o.optString("date", "")),
                        label = o.optString("program_id", o.optString("label", "Workout")),
                        notes = o.optString("notes", ""),
                        durationMinutes = o.optDouble("duration_minutes", 0.0),
                        bodyWeightKg = o.optDouble("body_weight_kg", 0.0),
                        createdAt = jsonStringField(o, "created_at", jsonStringField(o, "date")),
                    ),
                )
            }
        }
    }

    private fun parseSetGroups(arr: JSONArray?): List<WorkoutSetGroup> {
        if (arr == null) return emptyList()
        return buildList {
            for (i in 0 until arr.length()) {
                val o = arr.getJSONObject(i)
                val legacySets = o.optJSONArray("sets")
                val setsCount = when {
                    legacySets != null -> legacySets.length()
                    o.has("sets") -> o.optInt("sets", 1)
                    else -> o.optInt("set_count", 1)
                }
                val reps = o.optInt("reps", 0)
                add(
                    WorkoutSetGroup(
                        id = o.optString("id", "wset-$i"),
                        sessionId = o.optString("session_id", ""),
                        exerciseId = o.optString("exercise_id", ""),
                        sets = setsCount.coerceAtLeast(1),
                        reps = reps,
                        holdSeconds = o.optInt("hold_seconds", 0),
                        weightKg = o.optDouble("weight_kg", 0.0),
                        formQuality = o.optInt("form_quality", 0),
                        ordinal = o.optInt("ordinal", 0),
                        createdAt = jsonStringField(o, "created_at"),
                    ),
                )
            }
        }
    }

    private fun parseExercises(arr: JSONArray?): List<Exercise> {
        if (arr == null) return emptyList()
        return buildList {
            for (i in 0 until arr.length()) {
                val o = arr.getJSONObject(i)
                add(
                    Exercise(
                        id = o.optString("id", "ex-$i"),
                        name = o.optString("name", ""),
                        sourceBook = o.optString("source_book", "custom"),
                        family = o.optString("family", ""),
                        masteryCriteria = o.optJSONObject("mastery_criteria") ?: JSONObject(),
                        metadata = o.optJSONObject("metadata") ?: JSONObject(),
                    ),
                )
            }
        }
    }
}