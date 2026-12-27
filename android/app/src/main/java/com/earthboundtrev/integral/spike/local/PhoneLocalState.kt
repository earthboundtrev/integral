package com.earthboundtrev.integral.spike.local

import org.json.JSONArray
import org.json.JSONObject
import java.time.LocalDate
import java.time.ZoneId
import java.time.format.DateTimeFormatter
import java.util.UUID

data class LocalTodo(
    val id: String,
    val text: String,
    val done: Boolean,
    val workDate: String,
    val category: String,
    val completedAt: String = "",
)

data class LocalDayEntry(
    val date: String,
    val category: String,
    val rating: Int,
    val notes: String,
    val checklist: JSONObject = JSONObject(),
    val metrics: JSONObject = JSONObject(),
)

data class LocalWorkoutSession(
    val id: String,
    val date: String,
    val notes: String = "",
    val durationMinutes: Double = 0.0,
    val bodyWeightKg: Double = 0.0,
    val createdAt: String,
)

data class LocalWorkoutSet(
    val id: String,
    val sessionId: String,
    val exerciseId: String,
    val sets: Int,
    val reps: Int,
    val holdSeconds: Int = 0,
    val weightKg: Double = 0.0,
    val formQuality: Int = 0,
    val ordinal: Int = 0,
    val createdAt: String,
)

data class LocalExercise(
    val id: String,
    val name: String,
    val sourceBook: String = "custom",
    val family: String = "",
    val masteryCriteria: JSONObject = JSONObject(),
    val metadata: JSONObject = JSONObject(),
)

private fun JSONObject.cloneJson(): JSONObject = JSONObject(toString())

data class PhoneLocalState(
    val deviceId: String,
    var lastCaptureCategory: String = "",
    var lastWorkoutExerciseId: String = "",
    var lastWorkoutExerciseName: String = "Last exercise",
    var lastWorkoutReps: Int = 8,
    val todos: MutableList<LocalTodo> = mutableListOf(),
    val dayEntries: MutableList<LocalDayEntry> = mutableListOf(),
    val workoutSessions: MutableList<LocalWorkoutSession> = mutableListOf(),
    val workoutSets: MutableList<LocalWorkoutSet> = mutableListOf(),
    val exercises: MutableList<LocalExercise> = mutableListOf(),
) {
    fun todayIso(): String = LocalDate.now(ZoneId.systemDefault()).toString()

    /** True when any phone log exists for [date] (rating, capture, finished todo, or saved workout). */
    fun hasLoggedOnLocalDate(date: String): Boolean {
        if (dayEntries.any { it.date == date }) return true
        if (workoutSessions.any { it.date == date }) return true
        if (todos.any { it.done && it.completedAt == date }) return true
        if (todos.any { !it.done && openCaptureCountsAsLogOn(it, date) }) return true
        return false
    }

    private fun openCaptureCountsAsLogOn(todo: LocalTodo, date: String): Boolean {
        if (todo.done) return false
        val work = todo.workDate.trim()
        return when {
            work.isNotEmpty() -> work == date
            else -> date == todayIso()
        }
    }

    /** Open capture todos for today and earlier (still finishable after midnight). */
    fun openCaptureTodos(): List<LocalTodo> {
        val today = todayIso()
        return todos
            .filter { !it.done && (it.workDate.isBlank() || it.workDate <= today) }
            .sortedWith(compareBy({ it.workDate.ifBlank { today } }, { it.id }))
    }

    fun frozenSnapshot(): PhoneLocalState = copy(
        todos = todos.map { it.copy() }.toMutableList(),
        dayEntries = dayEntries.map {
            it.copy(
                checklist = it.checklist.cloneJson(),
                metrics = it.metrics.cloneJson(),
            )
        }.toMutableList(),
        workoutSessions = workoutSessions.map { it.copy() }.toMutableList(),
        workoutSets = workoutSets.map { it.copy() }.toMutableList(),
        exercises = exercises.map {
            it.copy(
                masteryCriteria = it.masteryCriteria.cloneJson(),
                metadata = it.metadata.cloneJson(),
            )
        }.toMutableList(),
    )

    fun ensureDefaultExercise() {
        if (exercises.isEmpty()) {
            val id = "phone-ex-default"
            exercises.add(LocalExercise(id, "Bodyweight work"))
            lastWorkoutExerciseId = id
            lastWorkoutExerciseName = "Bodyweight work"
        } else if (lastWorkoutExerciseId.isBlank()) {
            lastWorkoutExerciseId = exercises.first().id
            lastWorkoutExerciseName = exercises.first().name
        }
    }

    companion object {
        fun emptyNew(): PhoneLocalState = PhoneLocalState(deviceId = UUID.randomUUID().toString())

        fun fromJson(raw: String): PhoneLocalState {
            val root = JSONObject(raw)
            val state = PhoneLocalState(
                deviceId = root.optString("device_id", UUID.randomUUID().toString()),
                lastCaptureCategory = root.optString("last_capture_category", ""),
                lastWorkoutExerciseId = root.optString("last_workout_exercise_id", ""),
                lastWorkoutExerciseName = root.optString("last_workout_exercise_name", "Last exercise"),
                lastWorkoutReps = root.optInt("last_workout_reps", 8),
            )
            root.optJSONArray("todos")?.let { arr ->
                for (i in 0 until arr.length()) {
                    val o = arr.getJSONObject(i)
                    state.todos.add(
                        LocalTodo(
                            id = o.getString("id"),
                            text = o.getString("text"),
                            done = o.optBoolean("done", false),
                            workDate = o.optString("work_date", state.todayIso()),
                            category = o.optString("category", ""),
                            completedAt = o.optString("completed_at", ""),
                        ),
                    )
                }
            }
            root.optJSONArray("day_entries")?.let { arr ->
                for (i in 0 until arr.length()) {
                    val o = arr.getJSONObject(i)
                    state.dayEntries.add(
                        LocalDayEntry(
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
            root.optJSONArray("workout_sessions")?.let { arr ->
                for (i in 0 until arr.length()) {
                    val o = arr.getJSONObject(i)
                    state.workoutSessions.add(
                        LocalWorkoutSession(
                            id = o.getString("id"),
                            date = o.optString("date", o.optString("started_at", "")),
                            notes = o.optString("notes", ""),
                            durationMinutes = o.optDouble("duration_minutes", 0.0),
                            bodyWeightKg = o.optDouble("body_weight_kg", 0.0),
                            createdAt = o.optString("created_at", o.optString("date", "")),
                        ),
                    )
                }
            }
            root.optJSONArray("workout_sets")?.let { arr ->
                for (i in 0 until arr.length()) {
                    val o = arr.getJSONObject(i)
                    state.workoutSets.add(
                        LocalWorkoutSet(
                            id = o.getString("id"),
                            sessionId = o.getString("session_id"),
                            exerciseId = o.getString("exercise_id"),
                            sets = o.optInt("sets", 1),
                            reps = o.optInt("reps", o.optInt("set_count", 0)),
                            holdSeconds = o.optInt("hold_seconds", 0),
                            weightKg = o.optDouble("weight_kg", 0.0),
                            formQuality = o.optInt("form_quality", 0),
                            ordinal = o.optInt("ordinal", 0),
                            createdAt = o.optString("created_at", ""),
                        ),
                    )
                }
            }
            root.optJSONArray("exercises")?.let { arr ->
                for (i in 0 until arr.length()) {
                    val o = arr.getJSONObject(i)
                    state.exercises.add(
                        LocalExercise(
                            id = o.getString("id"),
                            name = o.optString("name", ""),
                            sourceBook = o.optString("source_book", "custom"),
                            family = o.optString("family", ""),
                            masteryCriteria = o.optJSONObject("mastery_criteria") ?: JSONObject(),
                            metadata = o.optJSONObject("metadata") ?: JSONObject(),
                        ),
                    )
                }
            }
            state.ensureDefaultExercise()
            return state
        }
    }

    fun toJson(): String {
        val root = JSONObject()
        root.put("device_id", deviceId)
        root.put("last_capture_category", lastCaptureCategory)
        root.put("last_workout_exercise_id", lastWorkoutExerciseId)
        root.put("last_workout_exercise_name", lastWorkoutExerciseName)
        root.put("last_workout_reps", lastWorkoutReps)
        root.put("todos", JSONArray().apply {
            todos.forEach { t ->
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
        })
        root.put("day_entries", JSONArray().apply {
            dayEntries.forEach { e ->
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
        })
        root.put("workout_sessions", JSONArray().apply {
            workoutSessions.forEach { s ->
                put(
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
        })
        root.put("workout_sets", JSONArray().apply {
            workoutSets.forEach { s ->
                put(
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
        })
        root.put("exercises", JSONArray().apply {
            exercises.forEach { ex ->
                put(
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
        })
        return root.toString()
    }

    fun addCaptureTodo(text: String, workDate: String, category: String) {
        val cleaned = text.trim()
        if (cleaned.isEmpty()) return
        val cat = category.trim()
        if (cat.isNotBlank() && cat != PhoneCategories.TODAY_CHIP) {
            lastCaptureCategory = cat
        }
        todos.add(
            LocalTodo(
                id = "todo-${UUID.randomUUID()}",
                text = cleaned,
                done = false,
                workDate = workDate,
                category = if (cat == PhoneCategories.TODAY_CHIP) "" else cat,
            ),
        )
    }

    fun finishTodo(id: String): Boolean {
        val idx = todos.indexOfFirst { it.id == id }
        if (idx < 0) return false
        val t = todos[idx]
        if (t.done) return false
        todos[idx] = t.copy(done = true, completedAt = todayIso())
        return true
    }

    fun assignCategoryAndFinish(id: String, category: String): Boolean {
        val idx = todos.indexOfFirst { it.id == id }
        if (idx < 0) return false
        val cat = category.trim()
        if (cat.isNotBlank()) lastCaptureCategory = cat
        val t = todos[idx]
        if (t.done) return false
        todos[idx] = t.copy(category = cat, done = true, completedAt = todayIso())
        return true
    }

    fun dayEntryFor(date: String, category: String): LocalDayEntry? =
        dayEntries.find { it.date == date && it.category == category }

    fun saveDayRating(date: String, category: String, rating: Int, notes: String) {
        val existing = dayEntryFor(date, category)
        if (existing != null) {
            dayEntries.remove(existing)
        }
        val checklist = existing?.checklist?.cloneJson() ?: JSONObject()
        val metrics = existing?.metrics?.cloneJson() ?: JSONObject()
        dayEntries.add(
            LocalDayEntry(
                date,
                category,
                rating.coerceIn(1, 10),
                notes.trim(),
                checklist,
                metrics,
            ),
        )
    }

    fun saveWorkout(reps: Int): String? {
        ensureDefaultExercise()
        val exerciseId = lastWorkoutExerciseId.ifBlank { exercises.first().id }
        val now = DateTimeFormatter.ISO_INSTANT.format(java.time.Instant.now())
        val today = todayIso()
        val sessionId = "ws-${UUID.randomUUID()}"
        workoutSessions.add(
            LocalWorkoutSession(
                id = sessionId,
                date = today,
                createdAt = now,
            ),
        )
        workoutSets.add(
            LocalWorkoutSet(
                id = "wset-${UUID.randomUUID()}",
                sessionId = sessionId,
                exerciseId = exerciseId,
                sets = 1,
                reps = reps.coerceAtLeast(0),
                createdAt = now,
            ),
        )
        lastWorkoutReps = reps
        return null
    }

    fun repeatLastSession(): String? {
        val lastSet = workoutSets.maxByOrNull { it.createdAt }
        val lastSession = lastSet?.let { set ->
            workoutSessions.find { it.id == set.sessionId }
        } ?: workoutSessions.maxByOrNull { it.createdAt }
        if (lastSet == null && lastSession == null) {
            return "Log a workout first, or tap + to set reps."
        }
        lastSet?.let {
            lastWorkoutReps = it.reps
            lastWorkoutExerciseId = it.exerciseId
            val named = exercises.find { ex -> ex.id == it.exerciseId }
            lastWorkoutExerciseName = named?.name
                ?: it.exerciseId.ifBlank { lastWorkoutExerciseName }
        }
        return null
    }
}