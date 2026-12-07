package com.earthboundtrev.integral.spike.sync

import com.earthboundtrev.integral.spike.local.LocalDayEntry
import com.earthboundtrev.integral.spike.local.LocalExercise
import com.earthboundtrev.integral.spike.local.LocalTodo
import com.earthboundtrev.integral.spike.local.LocalWorkoutSession
import com.earthboundtrev.integral.spike.local.LocalWorkoutSet
import com.earthboundtrev.integral.spike.local.PhoneLocalState
import org.json.JSONObject

data class MergeSummary(
    val dayEntriesAdded: Int,
    val todosAdded: Int,
    val workoutsAdded: Int,
    val dayConflicts: Int,
    val needsDesktopReview: Boolean,
)

/**
 * Phone import is non-destructive: fill gaps only. Conflicting day ratings/notes
 * are kept local until desktop merge (ADR-010 / kept-both on computer).
 */
object PhoneBundleMerge {
    fun applyIncoming(state: PhoneLocalState, bundle: SyncBundle): MergeSummary {
        var dayAdded = 0
        var dayConflicts = 0
        var todoAdded = 0
        var workoutAdded = 0

        bundle.dayEntries.forEach { incoming ->
            val existing = state.dayEntryFor(incoming.date, incoming.category)
            if (existing == null) {
                state.dayEntries.add(
                    LocalDayEntry(
                        date = incoming.date,
                        category = incoming.category,
                        rating = incoming.rating,
                        notes = incoming.notes,
                        checklist = incoming.checklist.cloneJson(),
                        metrics = incoming.metrics.cloneJson(),
                    ),
                )
                dayAdded++
            } else if (dayEntryDiffers(existing, incoming)) {
                dayConflicts++
            }
        }

        val todoIds = state.todos.map { it.id }.toSet()
        bundle.todos.forEach { t ->
            if (t.id !in todoIds) {
                state.todos.add(
                    LocalTodo(
                        id = t.id,
                        text = t.title,
                        done = t.completed,
                        workDate = t.workDate.ifBlank { state.todayIso() },
                        category = t.category,
                        completedAt = t.completedAt,
                    ),
                )
                todoAdded++
            }
        }

        val sessionIds = state.workoutSessions.map { it.id }.toSet()
        bundle.workoutSessions.forEach { s ->
            if (s.id !in sessionIds) {
                state.workoutSessions.add(
                    LocalWorkoutSession(
                        id = s.id,
                        date = s.startedAt.take(10).ifBlank { s.startedAt },
                        notes = s.notes,
                        durationMinutes = s.durationMinutes,
                        bodyWeightKg = s.bodyWeightKg,
                        createdAt = s.createdAt.ifBlank { s.startedAt },
                    ),
                )
                workoutAdded++
            }
        }

        val setIds = state.workoutSets.map { it.id }.toSet()
        bundle.workoutSets.forEach { g ->
            val id = g.id.ifBlank { "${g.sessionId}:${g.exerciseId}" }
            if (id !in setIds && g.sessionId.isNotBlank()) {
                state.workoutSets.add(
                    LocalWorkoutSet(
                        id = id,
                        sessionId = g.sessionId,
                        exerciseId = g.exerciseId,
                        sets = g.sets,
                        reps = g.reps,
                        holdSeconds = g.holdSeconds,
                        weightKg = g.weightKg,
                        formQuality = g.formQuality,
                        ordinal = g.ordinal,
                        createdAt = g.createdAt.ifBlank { bundle.exportedAt },
                    ),
                )
                workoutAdded++
            }
        }

        val exIds = state.exercises.map { it.id }.toSet()
        bundle.exercises.forEach { ex ->
            if (ex.id !in exIds) {
                state.exercises.add(
                    LocalExercise(
                        id = ex.id,
                        name = ex.name,
                        sourceBook = ex.sourceBook,
                        family = ex.family,
                        masteryCriteria = ex.masteryCriteria.cloneJson(),
                        metadata = ex.metadata.cloneJson(),
                    ),
                )
            }
        }
        state.ensureDefaultExercise()

        val needsDesktop = dayConflicts > 0 ||
            (bundle.exporterDeviceId != state.deviceId &&
                (dayAdded > 0 || todoAdded > 0 || workoutAdded > 0))
        return MergeSummary(dayAdded, todoAdded, workoutAdded, dayConflicts, needsDesktop)
    }

    private fun dayEntryDiffers(existing: LocalDayEntry, incoming: DayEntry): Boolean {
        if (existing.rating != incoming.rating) return true
        if (existing.notes.trim() != incoming.notes.trim()) return true
        if (existing.checklist.toString() != incoming.checklist.toString()) return true
        if (existing.metrics.toString() != incoming.metrics.toString()) return true
        return false
    }

    private fun JSONObject.cloneJson(): JSONObject = JSONObject(toString())
}